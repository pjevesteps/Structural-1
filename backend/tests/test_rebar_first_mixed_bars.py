from __future__ import annotations

from io import BytesIO, StringIO
from pathlib import Path
import sys

import docx
import ezdxf
from fastapi.testclient import TestClient
import pymupdf
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.cad.dxf_builder import build_dxf_bytes
from backend.app.main import app
from backend.app.design.auto_resolve import AutoResolveRequest, run_auto_resolve
from backend.app.design.bar_callouts import (
    bar_area_mm2,
    bar_callout_summary,
    layout_beam_bar_rows,
    layout_column_perimeter_bars,
    parse_bar_groups,
)
from backend.app.design.rc_design import (
    design_beams,
    design_columns,
    generate_column_bar_candidates,
    override_member_design,
    run_analysis_and_design,
)
from backend.app.design.smrf_joints import parse_bar_callout_area_mm2
from backend.app.design.solver import AnalysisResults, BeamForceEnvelope, ColumnComboDemand, ColumnForceEnvelope
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.models import (
    AnalysisDesignState,
    AnalyticalMember,
    AnalyticalNode,
    BarGroupSpec,
    BomCostParameters,
    Column,
    DesignParameters,
    GridLine,
    Grids,
    Level,
    MaterialProperties,
    MemberOverrideRequest,
    MemberPropertyAssignment,
    MemberSizingState,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
    ReportState,
    SectionDefinition,
    StructuralModelState,
)
from backend.app.reports.bom_engine import compute_bom_summary, parse_bar_callout, parse_bar_callout_groups
from backend.app.reports.calc_sheets import build_member_calculation_sheets
from backend.app.reports.docx_builder import build_calculation_report_docx
from backend.app.reports.pdf_builder import build_calculation_report_pdf
from backend.app.reports.report_charts import render_beam_section_thumbnail_png
from backend.app.sizing.engine import auto_size_members


def _make_single_beam_project(width_mm: float = 300.0, depth_mm: float = 550.0, length_m: float = 6.0) -> ProjectState:
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=3.2, z_m=0.0, floor_level="2F")
    nb = AnalyticalNode(node_id=2, x_m=length_m, y_m=3.2, z_m=0.0, floor_level="2F")
    bm = AnalyticalMember(
        member_id=10,
        member_type="primary_beam",
        start_node=1,
        end_node=2,
        floor_level="2F",
        length_m=length_m,
    )
    sec = SectionDefinition(
        section_id="B1",
        label=f"B1 ({width_mm:.0f}x{depth_mm:.0f})",
        category="primary_beam",
        width_mm=width_mm,
        depth_mm=depth_mm,
        cracked_ix=0.35,
        cracked_iy=0.35,
        cracked_iz=0.35,
    )
    return ProjectState(
        project_info=ProjectInfo(
            project_id="TEST-BEAM-REBAR",
            project_name="Beam Rebar Floor & Mixed Test",
            location="Baguio City, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.2)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[bm]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
            sections=[sec],
            member_assignments=[MemberPropertyAssignment(member_id=10, section_id="B1")],
        ),
    )


def _make_single_col_project(width_mm: float = 400.0, depth_mm: float = 400.0) -> ProjectState:
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=0.0, y_m=3.4, z_m=0.0, floor_level="2F")
    col = AnalyticalMember(member_id=20, member_type="column", start_node=1, end_node=2, floor_level="GF", length_m=3.4)
    sec = SectionDefinition(
        section_id="C1",
        label=f"C1 ({width_mm:.0f}x{depth_mm:.0f})",
        category="column",
        width_mm=width_mm,
        depth_mm=depth_mm,
    )
    return ProjectState(
        project_info=ProjectInfo(
            project_id="TEST-COL-REBAR",
            project_name="Column Rebar Floor & Mixed Test",
            location="Baguio City, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.4)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2], members=[col]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
            sections=[sec],
            member_assignments=[MemberPropertyAssignment(member_id=20, section_id="C1")],
        ),
    )


def _make_2story_frame(col_b: float = 400.0, col_h: float = 400.0) -> ProjectState:
    levels = [
        Level(id="GF", elevation_m=0.0),
        Level(id="2F", elevation_m=3.2),
        Level(id="RD", elevation_m=6.4),
    ]
    grids = Grids(
        x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=5.0), GridLine(label="C", coord_m=10.0)],
        y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=5.0)],
    )
    cols = []
    for fl in ("GF", "2F"):
        for gx, xl in ((0.0, "A"), (5.0, "B"), (10.0, "C")):
            for gz, zl in ((0.0, "1"), (5.0, "2")):
                cols.append(
                    Column(
                        id=f"C-{fl}-{xl}{zl}",
                        grid=f"{xl}-{zl}",
                        floor_level=fl,
                        x_m=gx,
                        y_m=gz,
                        width_mm=col_b,
                        depth_mm=col_h,
                    )
                )
    p = ProjectState(
        project_info=ProjectInfo(
            project_id="SMRF-REBAR-FIRST",
            project_name="SMRF Rebar-First AutoResolve Frame",
            location="Baguio City, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=levels,
        grids=grids,
        columns=cols,
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.load_generation = generate_loads(p)
    return p


def test_minimum_bar_floor_enforced_for_beams_and_columns():
    # Beams: even under tiny moment demand, selected diameters never drop below main_bar_dia_beam_mm
    p_bm = _make_single_beam_project(width_mm=300.0, depth_mm=500.0)
    res_b = AnalysisResults(
        seismic_displacements_mm={},
        support_reactions=[],
        beam_envelopes={
            10: BeamForceEnvelope(member_id=10, mu_neg_start_knm=15.0, mu_pos_mid_knm=12.0, mu_neg_end_knm=15.0, vu_max_kn=35.0)
        },
        column_envelopes={},
    )
    for min_dia in (12, 16, 20, 25):
        bd = design_beams(p_bm, res_b, DesignParameters(main_bar_dia_beam_mm=min_dia))[0]
        assert bd.status == "PASS"
        for sp in (bd.bars_top_start_spec, bd.bars_bot_mid_spec, bd.bars_top_end_spec):
            assert sp is not None
            assert sp.min_dia_mm >= min_dia
            assert all(g.diameter_mm >= min_dia for g in sp.groups)

    # Columns: even under mild axial/moment demand, never steps down below main_bar_dia_col_mm
    p_col = _make_single_col_project(width_mm=450.0, depth_mm=450.0)
    res_c = AnalysisResults(
        seismic_displacements_mm={},
        support_reactions=[],
        beam_envelopes={},
        column_envelopes={
            20: ColumnForceEnvelope(
                member_id=20,
                pu_max_kn=350.0,
                pu_min_kn=220.0,
                mux_max_knm=35.0,
                muy_max_knm=20.0,
                vu_max_kn=30.0,
                governing_combo="1.2 DL + 1.6 LL",
                demands=[ColumnComboDemand(combo_name="1.2 DL + 1.6 LL", pu_kn=350.0, mux_knm=35.0, muy_knm=20.0, vu_kn=30.0)],
            )
        },
    )
    for min_dia in (20, 25, 28):
        cd = design_columns(p_col, res_c, DesignParameters(main_bar_dia_col_mm=min_dia))[0]
        assert cd.status == "PASS"
        assert cd.main_bars_spec is not None
        assert cd.main_bars_spec.min_dia_mm >= min_dia
        assert all(g.diameter_mm >= min_dia for g in cd.main_bars_spec.groups)
        assert cd.rho_provided >= 0.01


def test_mixed_corner_bars_selected_before_two_layers_or_section_growth():
    # 1. Beam: 300x550 with main_bar_dia_beam_mm=16 fits up to 5-16mm (1005 mm2) in 1 row.
    # Choose Mu- requiring ~1180 mm2 (more than 5-16mm, less than 2-20 + 3-16 = 1231.5 mm2)
    # so 1-row mixed corner bars (2-20mm (C) + 3-16mm (I)) fit in 1 row and PASS before 2 layers or 4-20mm!
    p_bm = _make_single_beam_project(width_mm=300.0, depth_mm=550.0)
    res_b = AnalysisResults(
        seismic_displacements_mm={},
        support_reactions=[],
        beam_envelopes={
            10: BeamForceEnvelope(member_id=10, mu_neg_start_knm=192.0, mu_pos_mid_knm=60.0, mu_neg_end_knm=192.0, vu_max_kn=110.0)
        },
        column_envelopes={},
    )
    bd = design_beams(p_bm, res_b, DesignParameters(main_bar_dia_beam_mm=16))[0]
    assert bd.status == "PASS"
    assert bd.bars_top_start_spec is not None
    assert bd.bars_top_start_spec.is_mixed is True
    assert "(C)" in bd.bars_top_start and "(I)" in bd.bars_top_start
    assert len(bd.bars_top_start_spec.layers) == 1
    assert bd.bars_top_start_spec.min_dia_mm >= 16
    assert bd.bars_top_start_spec.clear_spacing_mm >= bd.bars_top_start_spec.min_clear_spacing_mm

    # 2. Column: 400x400 with main_bar_dia_col_mm=16; 8-16mm (1608 mm2) fails P-M slightly,
    #    while mixed 4-20mm (C) + 4-16mm (S) (2061 mm2) passes P-M cleanly before 12-16mm or 8-20mm!
    p_col = _make_single_col_project(width_mm=400.0, depth_mm=400.0)
    dem = ColumnComboDemand(combo_name="1.4 DL + EX+", pu_kn=920.0, mux_knm=145.0, muy_knm=65.0, vu_kn=80.0)
    env_8_16_fail = ColumnForceEnvelope(
        member_id=20,
        pu_max_kn=920.0,
        pu_min_kn=620.0,
        mux_max_knm=145.0,
        muy_max_knm=65.0,
        vu_max_kn=80.0,
        governing_combo=dem.combo_name,
        demands=[dem],
    )
    res_c = AnalysisResults(seismic_displacements_mm={}, support_reactions=[], beam_envelopes={}, column_envelopes={20: env_8_16_fail})
    cd = design_columns(p_col, res_c, DesignParameters(main_bar_dia_col_mm=16))[0]
    assert cd.status == "PASS"
    assert cd.main_bars == "4-20mm (C) + 4-16mm (S)"
    assert cd.main_bars_spec is not None and cd.main_bars_spec.is_mixed is True
    assert cd.main_bars_spec.clear_spacing_mm >= cd.main_bars_spec.min_clear_spacing_mm


def test_auto_resolve_scwb_rebar_first_avoids_concrete_upsize_then_falls_back():
    # Part A: Frame where columns pass P-M & joint shear with 400x400, only SCWB fails (< 1.20)
    # -> Auto-Resolve upgrades column rebar (rebar-first) WITHOUT growing 400x400 concrete dimensions!
    p = _make_2story_frame(col_b=400.0, col_h=400.0)
    for sec in p.member_sizing.sections:
        if sec.category == "column":
            sec.width_mm = 400.0
            sec.depth_mm = 400.0
            sec.label = f"{sec.section_id} (400x400)"
        else:
            sec.width_mm = 300.0
            sec.depth_mm = 500.0
            sec.label = f"{sec.section_id} (300x500)"
    p.load_generation = generate_loads(p)

    ad_before, _ = run_analysis_and_design(p, DesignParameters(main_bar_dia_col_mm=16, main_bar_dia_beam_mm=16))
    p.analysis_design = ad_before
    # Confirm we have at least one non-roof SCWB-only failure with joint shear PASS before auto-resolve
    scwb_fails_before = [
        j for j in ad_before.smrf_joint_checks
        if j.floor_level == "2F" and j.scwb_status == "FAIL" and j.joint_shear_status == "PASS"
    ]
    assert scwb_fails_before, f"Expected 2F SCWB-only failure in setup, got: {ad_before.smrf_joint_checks}"

    initial_col_dims = {
        s.section_id: (s.width_mm, s.depth_mm)
        for s in p.member_sizing.sections
        if s.category == "column"
    }

    res = run_auto_resolve(p, AutoResolveRequest(max_iterations=6, enforce_scwb=True))
    assert res.converged is True
    assert any("Rebar-first SCWB upgrade" in act for h in res.history for act in h["actions"])
    final_col_dims = {
        s.section_id: (s.width_mm, s.depth_mm)
        for s in p.member_sizing.sections
        if s.category == "column"
    }
    # Concrete column sizes stay at 400x400 because rebar-first resolved SCWB!
    assert final_col_dims == initial_col_dims

    # Part B: Deliberately deep beams (300x650) with 300x300 columns -> rebar alone cannot pass SCWB/joint shear
    # -> Auto-Resolve still falls back cleanly to concrete section growth (+50 mm)
    p2 = _make_2story_frame(col_b=300.0, col_h=300.0)
    for sec in p2.member_sizing.sections:
        if sec.category == "column":
            sec.width_mm = 300.0
            sec.depth_mm = 300.0
        else:
            sec.width_mm = 300.0
            sec.depth_mm = 650.0
    p2.load_generation = generate_loads(p2)
    res2 = run_auto_resolve(p2, AutoResolveRequest(max_iterations=8, enforce_scwb=True))
    assert any(
        s.width_mm > 300.0 or s.depth_mm > 300.0
        for s in p2.member_sizing.sections
        if s.category == "column"
    )
    assert res2.iterations_run >= 2


def test_nscp_clear_spacing_limits_enforced_and_beam_widened_on_congestion():
    # Beam: 150x400 with 25mm bars -> avail_w = 150 - 100 = 50mm; 2-25mm gives clear_spacing = 0 < 25.33mm -> FAIL!
    p_bm = _make_single_beam_project(width_mm=150.0, depth_mm=400.0)
    res_b = AnalysisResults(
        seismic_displacements_mm={},
        support_reactions=[],
        beam_envelopes={
            10: BeamForceEnvelope(member_id=10, mu_neg_start_knm=40.0, mu_pos_mid_knm=30.0, mu_neg_end_knm=40.0, vu_max_kn=40.0)
        },
        column_envelopes={},
    )
    bd = design_beams(p_bm, res_b, DesignParameters(main_bar_dia_beam_mm=25))[0]
    assert bd.status == "FAIL"
    assert any("clear-spacing" in n.lower() for n in bd.notes)
    assert bd.bars_top_start_spec is not None
    assert bd.bars_top_start_spec.clear_spacing_mm < bd.bars_top_start_spec.min_clear_spacing_mm

    # Columns: 300x300 (w_b = 200mm) must reject 16-20mm (s_clr=25mm < 40mm) in generate_column_bar_candidates
    cands_300 = generate_column_bar_candidates(300.0, 300.0, min_dia_mm=20, max_rho=0.06)
    assert all(c.total_bars < 16 for c in cands_300)
    assert all(c.clear_spacing_mm >= c.min_clear_spacing_mm for c in cands_300)

    # Micro-column 160x160 with 20mm bars -> s_clr = 20mm < 40mm -> FAIL with Sec. 425.2.3 spacing violation
    p_col = _make_single_col_project(width_mm=160.0, depth_mm=160.0)
    res_c = AnalysisResults(
        seismic_displacements_mm={},
        support_reactions=[],
        beam_envelopes={},
        column_envelopes={20: ColumnForceEnvelope(member_id=20, pu_max_kn=50.0, pu_min_kn=40.0, mux_max_knm=5.0, muy_max_knm=5.0, vu_max_kn=10.0)},
    )
    cd = design_columns(p_col, res_c, DesignParameters(main_bar_dia_col_mm=20))[0]
    assert cd.status == "FAIL"
    assert any("425.2.3" in n or "clear-spacing" in n.lower() for n in cd.notes)


def test_mixed_callout_parity_across_state_smrf_bom_cad_and_obo_reports():
    p = _make_2story_frame(col_b=400.0, col_h=400.0)
    p.analysis_design, _ = run_analysis_and_design(p)

    # Apply manual mixed-bar overrides via official override handler (heavier than baseline 8-20mm so it governs C1)
    target_col = p.analysis_design.column_designs[0]
    target_beam = p.analysis_design.beam_designs[0]
    override_member_design(
        p,
        MemberOverrideRequest(
            target_type="column",
            target_id=str(target_col.member_id),
            updates={"main_bars": "4-25mm (C) + 4-20mm (S)"},
        ),
    )
    override_member_design(
        p,
        MemberOverrideRequest(
            target_type="beam",
            target_id=str(target_beam.member_id),
            updates={
                "bars_top_start": "2-20mm (C) + 2-16mm (I)",
                "bars_bot_mid": "2-20mm (C) + 2-16mm (I)",
            },
        ),
    )

    # 1. Strict ProjectState (extra='forbid') round-trip + legacy JSON without *_spec fields
    round_trip = ProjectState.model_validate_json(p.model_dump_json())
    assert round_trip.analysis_design.column_designs[0].main_bars == "4-25mm (C) + 4-20mm (S)"
    assert round_trip.analysis_design.column_designs[0].main_bars_spec is not None
    assert round_trip.analysis_design.column_designs[0].main_bars_spec.is_mixed is True
    assert round_trip.analysis_design.beam_designs[0].bars_top_start == "2-20mm (C) + 2-16mm (I)"
    legacy_ad = AnalysisDesignState.model_validate(
        {
            "generated_at": "2026-01-01T00:00:00Z",
            "beam_designs": [
                {
                    k: v
                    for k, v in round_trip.analysis_design.beam_designs[0].model_dump().items()
                    if not k.endswith("_spec")
                }
            ],
            "column_designs": [
                {
                    k: v
                    for k, v in round_trip.analysis_design.column_designs[0].model_dump().items()
                    if not k.endswith("_spec")
                }
            ],
        }
    )
    assert legacy_ad.beam_designs[0].bars_top_start_spec is None

    # 2. Parser & SMRF exact area parity
    expected_col_area = 4.0 * bar_area_mm2(20.0) + 4.0 * bar_area_mm2(16.0)
    as_smrf, d_smrf = parse_bar_callout_area_mm2("4-20mm (C) + 4-16mm (S)")
    assert as_smrf == pytest.approx(expected_col_area, rel=1e-4)
    assert d_smrf == 20.0
    assert parse_bar_callout("4-20mm (C) + 4-16mm (S)") == (8, 20)
    assert parse_bar_callout_groups("4-20mm (C) + 4-16mm (S)") == [(4, 20), (4, 16)]

    # Check layout spacing helpers handle mixed bar groups
    rows, s_clr_b, _, fits_b = layout_beam_bar_rows(
        parse_bar_groups("2-20mm (C) + 2-16mm (I)"), 300.0
    )
    assert fits_b is True and len(rows) == 1 and rows[0][0] == 20 and rows[0][-1] == 20 and s_clr_b > 25.0
    nx, ny, dc, ds_col, s_clr_c, _, fits_c = layout_column_perimeter_bars(
        parse_bar_groups("4-20mm (C) + 4-16mm (S)"), 400.0, 400.0
    )
    assert fits_c is True and dc == 20 and ds_col == 16 and (nx + ny) == 2 and s_clr_c > 40.0

    # 3. BOM allocates 25mm, 20mm, and 16mm steel quantities across mixed groups
    bom = compute_bom_summary(round_trip, BomCostParameters())
    by_dia = {r.diameter_mm: r for r in bom.rebar_rows}
    assert 25 in by_dia and by_dia[25].net_length_m > 0.0
    assert 20 in by_dia and by_dia[20].net_length_m > 0.0
    assert 16 in by_dia and by_dia[16].net_length_m > 0.0

    # 4. CAD DXF contains exact mixed callouts in schedule tables and typical details
    dxf_bytes, _ = build_dxf_bytes(round_trip)
    doc_dxf = ezdxf.read(StringIO(dxf_bytes.decode("utf-8", errors="ignore")))
    dxf_texts = [
        e.plain_text() if hasattr(e, "plain_text") else getattr(e.dxf, "text", "")
        for e in doc_dxf.modelspace()
        if e.dxftype() in ("TEXT", "MTEXT")
    ]
    joined_dxf = "\n".join(dxf_texts)
    assert "4-25mm (C) + 4-20mm (S)" in joined_dxf
    assert "2-20mm (C) + 2-16mm (I)" in joined_dxf

    # 5. OBO Calc Sheets, Beam Thumbnail Chart, DOCX, and PDF contain mixed callouts cleanly
    sheets = build_member_calculation_sheets(round_trip)
    beam_txt = str(sheets["beam_sheets"])
    col_txt = str(sheets["col_sheets"])
    assert "2-20mm (C) + 2-16mm (I)" in beam_txt
    assert "4-25mm (C) + 4-20mm (S)" in col_txt

    thumb_png = render_beam_section_thumbnail_png(round_trip.analysis_design.beam_designs[0])
    assert thumb_png.startswith(b"\x89PNG")

    round_trip.reporting = ReportState(bom=bom)
    docx_bytes = build_calculation_report_docx(round_trip)
    parsed_docx = docx.Document(BytesIO(docx_bytes))
    docx_full = "\n".join(
        [p.text for p in parsed_docx.paragraphs]
        + [cell.text for tbl in parsed_docx.tables for row in tbl.rows for cell in row.cells]
    )
    assert "4-25mm (C) + 4-20mm (S)" in docx_full
    assert "2-20mm (C) + 2-16mm (I)" in docx_full

    pdf_bytes = build_calculation_report_pdf(round_trip)
    pdf_doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    pdf_text = "\n".join(page.get_text("text") for page in pdf_doc)
    assert "4-25mm (C) + 4-20mm (S)" in pdf_text
    assert "2-20mm (C) + 2-16mm (I)" in pdf_text


def test_nscp_clear_spacing_blocks_six_25mm_in_250mm_beam():
    """6-25mm bars cannot fit in 1 layer of a 250 mm beam, and 8-25mm exceeds 2 layers (NSCP 425.2)."""
    rows_1, s_clr_6, req_s_min, fits_1 = layout_beam_bar_rows(
        [BarGroupSpec(count=6, diameter_mm=25, role="main")],
        b_mm=250.0,
        clear_cover_mm=40.0,
        stirrup_dia_mm=10.0,
        max_agg_mm=20.0,
        max_layers=1,
    )
    assert req_s_min == pytest.approx((4.0 / 3.0) * 20.0, rel=1e-4)
    assert rows_1 == [[25, 25, 25], [25, 25, 25]]
    assert s_clr_6 == pytest.approx(37.5, rel=1e-3)
    assert fits_1 is False

    rows_3, _, _, fits_2 = layout_beam_bar_rows(
        [BarGroupSpec(count=8, diameter_mm=25, role="main")],
        b_mm=250.0,
        clear_cover_mm=40.0,
        stirrup_dia_mm=10.0,
        max_agg_mm=20.0,
        max_layers=2,
    )
    assert len(rows_3) > 2
    assert fits_2 is False


def test_design_and_auto_resolve_api_reject_extra_keys():
    """Verify /design/auto-resolve and /design/run enforce Pydantic extra='forbid' contracts."""
    with TestClient(app) as client:
        bad_auto = client.post(
            "/api/projects/DEMO/design/auto-resolve",
            json={"unexpected_key": 123},
        )
        assert bad_auto.status_code == 422

        bad_run = client.post(
            "/api/projects/DEMO/design/run",
            json={"unexpected_key": 123},
        )
        assert bad_run.status_code == 422

        bad_params = client.post(
            "/api/projects/DEMO/design/run",
            json={"params": {"unexpected_param": 1}},
        )
        assert bad_params.status_code == 422
