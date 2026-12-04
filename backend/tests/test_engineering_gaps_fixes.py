from __future__ import annotations

from io import StringIO
from pathlib import Path
import sys

import ezdxf

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.cad.dxf_builder import build_default_sheet_configs, build_dxf_bytes
from backend.app.design.auto_resolve import AutoResolveRequest, run_auto_resolve, sanitize_member_section_roles
from backend.app.design.rc_design import (
    design_beams,
    design_columns,
    design_footings,
    run_analysis_and_design,
)
from backend.app.design.smrf_joints import evaluate_smrf_joints
from backend.app.design.solver import (
    AnalysisResults,
    BeamForceEnvelope,
    ColumnComboDemand,
    ColumnForceEnvelope,
)
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.models import (
    AnalyticalMember,
    AnalyticalNode,
    CadDrawingOptions,
    Column,
    DesignParameters,
    GridLine,
    Grids,
    Level,
    MaterialProperties,
    MemberPropertyAssignment,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
    SectionDefinition,
    StructuralModelState,
    SupportReactionEnvelope,
)
from backend.app.reports.obo_visuals import render_3d_solid_rendered_png
from backend.app.reports.report_charts import (
    render_2d_foundation_plan_png,
    render_2d_key_framing_plan_png,
)
from backend.app.sizing.engine import auto_size_members


def _make_rect_col_frame(project_id: str = "RECT-COL-01") -> ProjectState:
    levels = [
        Level(id="GF", elevation_m=0.0),
        Level(id="2F", elevation_m=3.4),
    ]
    grids = Grids(
        x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=5.0)],
        y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=5.0)],
    )
    cols = [
        Column(id="C-A1", grid="A-1", floor_level="GF", x_m=0.0, y_m=0.0, width_mm=300.0, depth_mm=600.0),
        Column(id="C-B1", grid="B-1", floor_level="GF", x_m=5.0, y_m=0.0, width_mm=300.0, depth_mm=600.0),
        Column(id="C-A2", grid="A-2", floor_level="GF", x_m=0.0, y_m=5.0, width_mm=300.0, depth_mm=600.0),
        Column(id="C-B2", grid="B-2", floor_level="GF", x_m=5.0, y_m=5.0, width_mm=300.0, depth_mm=600.0),
    ]
    p = ProjectState(
        project_info=ProjectInfo(
            project_id=project_id,
            project_name="Rectangular Column Orientation Check",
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
    for sec in p.member_sizing.sections:
        if sec.category == "column":
            sec.width_mm = 300.0
            sec.depth_mm = 600.0
    p.load_generation = generate_loads(p)
    ad, _ = run_analysis_and_design(p)
    p.analysis_design = ad
    return p


def _column_dxf_spans(dxf_bytes: bytes) -> list[tuple[float, float]]:
    doc = ezdxf.read(StringIO(dxf_bytes.decode("utf-8")))
    msp = doc.modelspace()
    spans: list[tuple[float, float]] = []
    for ent in msp.query('LWPOLYLINE[layer=="S-COL"]'):
        pts = [(pt[0], pt[1]) for pt in ent.get_points("xy")]
        if len(pts) == 4:
            xs = [p[0] for p in pts]
            ys = [p[1] for p in pts]
            spans.append((max(xs) - min(xs), max(ys) - min(ys)))
    return spans


def test_column_local_axis_alignment_smrf_dxf_and_report_charts():
    # Compare SMRF X-only beam joint sum_mnc and DXF column polygon spans between beta=0 and beta=90
    p0 = _make_rect_col_frame("RECT-BETA-0")
    # Keep only column lines + X-direction beams to isolate X-plane SCWB bending
    for m in p0.structural_model.members:
        if m.member_type == "column":
            asgn = next(a for a in p0.member_sizing.member_assignments if a.member_id == m.member_id)
            asgn.beta_angle_deg = 0.0
    p0_xonly = p0.model_copy(deep=True)
    p0_xonly.structural_model.members = [
        m
        for m in p0_xonly.structural_model.members
        if m.member_type == "column"
        or abs(
            next(n for n in p0_xonly.structural_model.nodes if n.node_id == m.start_node).z_m
            - next(n for n in p0_xonly.structural_model.nodes if n.node_id == m.end_node).z_m
        )
        < 1e-3
    ]
    j_beta0 = evaluate_smrf_joints(
        p0_xonly,
        p0_xonly.analysis_design.beam_designs,
        p0_xonly.analysis_design.column_designs,
        p0_xonly.analysis_design.params,
    )
    assert len(j_beta0) > 0

    p90 = p0_xonly.model_copy(deep=True)
    for m in p90.structural_model.members:
        if m.member_type == "column":
            asgn = next(a for a in p90.member_sizing.member_assignments if a.member_id == m.member_id)
            asgn.beta_angle_deg = 90.0
    j_beta90 = evaluate_smrf_joints(
        p90,
        p90.analysis_design.beam_designs,
        p90.analysis_design.column_designs,
        p90.analysis_design.params,
    )
    assert len(j_beta90) > 0
    # At beta=0, depth=600mm aligns along X -> significantly larger sum_mnc_knm for X-plane sway than beta=90 (300mm)
    assert j_beta0[0].sum_mnc_knm > j_beta90[0].sum_mnc_knm * 1.4

    # DXF column rectangles must rotate with beta_angle_deg (beta=0: X > Z; beta=90: Z > X)
    cad_opts0 = CadDrawingOptions(
        sheet_size="A1",
        preset="a1_permit_set",
        include_general_notes=False,
        include_schedules=False,
        include_typical_details=False,
    )
    cad_opts0.sheets = build_default_sheet_configs(p0, cad_opts0)
    dxf0, _ = build_dxf_bytes(p0, options=cad_opts0)
    spans0 = _column_dxf_spans(dxf0)
    assert spans0 and all(dx > dy * 1.5 for dx, dy in spans0)

    p0_90 = p0.model_copy(deep=True)
    for m in p0_90.structural_model.members:
        if m.member_type == "column":
            asgn = next(a for a in p0_90.member_sizing.member_assignments if a.member_id == m.member_id)
            asgn.beta_angle_deg = 90.0
    cad_opts90 = CadDrawingOptions(
        sheet_size="A1",
        preset="a1_permit_set",
        include_general_notes=False,
        include_schedules=False,
        include_typical_details=False,
    )
    cad_opts90.sheets = build_default_sheet_configs(p0_90, cad_opts90)
    dxf90, _ = build_dxf_bytes(p0_90, options=cad_opts90)
    spans90 = _column_dxf_spans(dxf90)
    assert spans90 and all(dy > dx * 1.5 for dx, dy in spans90)

    # OBO report 2D framing plan (including beams bugfix), 2D foundation plan, and 3D solid views must render cleanly
    png_2f = render_2d_key_framing_plan_png(p0_90, "2F")
    png_ftg = render_2d_foundation_plan_png(p0_90)
    png_3d = render_3d_solid_rendered_png(p0_90)
    assert png_2f.startswith(b"\x89PNG") and len(png_2f) > 5000
    assert png_ftg.startswith(b"\x89PNG") and len(png_ftg) > 5000
    assert png_3d.startswith(b"\x89PNG") and len(png_3d) > 5000


def test_sanitize_member_section_roles_repairs_primary_and_secondary_beams():
    p = _make_rect_col_frame("ROLE-GUARD-01")
    beam_m = next(m for m in p.structural_model.members if m.member_type == "primary_beam")
    col_sec = next(s for s in p.member_sizing.sections if s.category == "column")
    asgn = next(a for a in p.member_sizing.member_assignments if a.member_id == beam_m.member_id)
    asgn.section_id = col_sec.section_id

    notes = sanitize_member_section_roles(p)
    assert any("beam(s) assigned column section tags" in n for n in notes)
    sec_by_id = {s.section_id: s for s in p.member_sizing.sections}
    assert sec_by_id[asgn.section_id].category != "column"


def test_beam_and_column_rebar_auto_stepping():
    # 1. Narrow beam (250x550) under high moment with 12mm bars would need >2 layers -> steps up diameter
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=3.4, z_m=0.0, floor_level="2F")
    nb = AnalyticalNode(node_id=2, x_m=6.0, y_m=3.4, z_m=0.0, floor_level="2F")
    bm = AnalyticalMember(member_id=10, member_type="primary_beam", start_node=1, end_node=2, floor_level="2F", length_m=6.0)
    sec_b = SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=250.0, depth_mm=550.0)
    p_bm = ProjectState(
        project_info=ProjectInfo(
            project_id="REBAR-STEP-B",
            project_name="Beam Rebar Step",
            location="Baguio City, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.4)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[bm]),
        member_sizing=MemberSizingState_helper(sec_b, 10),
    )
    res_b = AnalysisResults(
        seismic_displacements_mm={},
        support_reactions=[],
        beam_envelopes={10: BeamForceEnvelope(member_id=10, mu_neg_start_knm=190.0, mu_pos_mid_knm=45.0, mu_neg_end_knm=190.0, vu_max_kn=120.0)},
        column_envelopes={},
    )
    bd = design_beams(p_bm, res_b, DesignParameters(main_bar_dia_beam_mm=12))[0]
    assert bd.status == "PASS"
    assert not bd.bars_top_start.endswith("-12mm")
    assert any("Auto-stepped beam bar diameter" in n for n in bd.notes)
    # Mild midspan stays at requested 12mm
    assert bd.bars_bot_mid.endswith("-12mm")

    # 2. Heavily-loaded 450x450 column failing with 16mm bars steps up bar diameter to PASS,
    #    while tiny 160x160 column still FAILs.
    nc1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    nc2 = AnalyticalNode(node_id=2, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F")
    col = AnalyticalMember(member_id=20, member_type="column", start_node=1, end_node=2, floor_level="GF", length_m=3.5)
    sec_c = SectionDefinition(section_id="C1", label="C1", category="column", width_mm=450.0, depth_mm=450.0)
    p_col = ProjectState(
        project_info=ProjectInfo(
            project_id="REBAR-STEP-C",
            project_name="Col Rebar Step",
            location="Baguio City, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[nc1, nc2], members=[col]),
        member_sizing=MemberSizingState_helper(sec_c, 20),
    )
    col_env = ColumnForceEnvelope(
        member_id=20,
        pu_max_kn=1800.0,
        pu_min_kn=900.0,
        mux_max_knm=260.0,
        muy_max_knm=120.0,
        vu_max_kn=140.0,
        governing_combo="1.464 DL + 1 EX+",
        demands=[ColumnComboDemand(combo_name="1.464 DL + 1 EX+", pu_kn=1800.0, mux_knm=260.0, muy_knm=120.0, vu_kn=140.0)],
    )
    res_c = AnalysisResults(seismic_displacements_mm={}, support_reactions=[], beam_envelopes={}, column_envelopes={20: col_env})
    cd = design_columns(p_col, res_c, DesignParameters(main_bar_dia_col_mm=16))[0]
    assert cd.status == "PASS"
    assert not cd.main_bars.endswith("-16mm")
    assert 0.01 <= cd.rho_provided <= 0.06
    assert any("Auto-stepped column bar diameter" in n for n in cd.notes)

    p_col.member_sizing.sections[0].width_mm = 160.0
    p_col.member_sizing.sections[0].depth_mm = 160.0
    cd_tiny = design_columns(p_col, res_c, DesignParameters(main_bar_dia_col_mm=16))[0]
    assert cd_tiny.status == "FAIL"


def MemberSizingState_helper(sec: SectionDefinition, mid: int):
    from backend.app.models import MemberSizingState

    return MemberSizingState(
        material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
        sections=[sec],
        member_assignments=[MemberPropertyAssignment(member_id=mid, section_id=sec.section_id)],
    )


def test_footing_thickening_and_auto_resolve_footing_diagnostics():
    # Heavy support load (Pu=5200 kN on 400x400 column) needs > 900 mm footing depth to pass 2-way punching shear
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F")
    col = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=2, floor_level="GF", length_m=3.5)
    sec_c = SectionDefinition(section_id="C1", label="C1", category="column", width_mm=400.0, depth_mm=400.0)
    p = ProjectState(
        project_info=ProjectInfo(
            project_id="FTG-THICK",
            project_name="Heavy Footing Check",
            location="Baguio City, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2], members=[col]),
        member_sizing=MemberSizingState_helper(sec_c, 1),
    )
    rxn = SupportReactionEnvelope(
        node_id=1,
        floor_level="GF",
        max_asd_fy_kn=4600.0,
        min_asd_fy_kn=1000.0,
        max_lrfd_pu_kn=6800.0,
        max_lrfd_mux_knm=0.0,
        max_lrfd_muz_knm=0.0,
        max_lrfd_v_kn=0.0,
    )
    ftgs = design_footings(p, [rxn], DesignParameters(soil_bearing_qa_kpa=250.0))
    assert len(ftgs) == 1
    assert ftgs[0].thickness_mm > 900.0
    assert ftgs[0].punching_shear_dcr <= 1.0
    assert ftgs[0].status == "PASS"

    # Heavy gravity load on small 250x250 column induces footing punching shear failure at iteration 1,
    # triggering Auto-Resolve's footing shear diagnostic & supporting column upsizing
    p_ar = _make_rect_col_frame("AR-FTG-DIAG")
    for sec in p_ar.member_sizing.sections:
        if sec.category == "column":
            sec.width_mm = 250.0
            sec.depth_mm = 250.0
    for bld in p_ar.load_generation.beam_loads:
        if bld.load_case == "DL":
            bld.w1_kn_m = -950.0
            bld.w2_kn_m = -950.0
    p_ar.analysis_design.params.soil_bearing_qa_kpa = 250.0
    res = run_auto_resolve(p_ar, AutoResolveRequest(max_iterations=2, enforce_scwb=False, upsize_beams=False))
    actions_text = " ".join(act for h in res.history for act in h.get("actions", []))
    assert "punching perimeter" in actions_text or "bearing DCR=" in actions_text
