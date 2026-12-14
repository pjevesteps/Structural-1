from __future__ import annotations

from io import BytesIO, StringIO
from pathlib import Path
import sys
import uuid

import docx
import ezdxf
from fastapi.testclient import TestClient
import pymupdf
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import storage
from backend.app.cad.dxf_builder import build_dxf_bytes
from backend.app.design.bar_callouts import bar_callout_summary
from backend.app.design.calc_trace import build_member_calculation_trace
from backend.app.design.rc_design import run_analysis_and_design
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.main import app
from backend.app.models import (
    BomCostParameters,
    Column,
    DesignParameters,
    GridLine,
    Grids,
    Level,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
    ReportState,
    RetainingWallInput,
    RoofTrussInput,
)
from backend.app.reports.bom_engine import compute_bom_summary
from backend.app.reports.calc_sheets import build_obo_design_summary_rows
from backend.app.reports.docx_builder import build_calculation_report_docx
from backend.app.reports.pdf_builder import build_calculation_report_pdf
from backend.app.sizing.engine import auto_size_members


def _build_full_building_project(project_id: str) -> ProjectState:
    levels = [
        Level(id="GF", elevation_m=0.0),
        Level(id="2F", elevation_m=3.2),
        Level(id="ROOF", elevation_m=6.4),
    ]
    grids = Grids(
        x_grids=[
            GridLine(label="A", coord_m=0.0),
            GridLine(label="B", coord_m=5.0),
        ],
        y_grids=[
            GridLine(label="1", coord_m=0.0),
            GridLine(label="2", coord_m=5.0),
        ],
    )
    cols = []
    for fl in ("GF", "2F"):
        for gx, xl in ((0.0, "A"), (5.0, "B")):
            for gz, zl in ((0.0, "1"), (5.0, "2")):
                cols.append(
                    Column(
                        id=f"C-{fl}-{xl}{zl}",
                        grid=f"{xl}-{zl}",
                        floor_level=fl,
                        x_m=gx,
                        y_m=gz,
                        width_mm=400.0,
                        depth_mm=400.0,
                    )
                )
    project = ProjectState(
        project_info=ProjectInfo(
            project_id=project_id,
            project_name="ASEO Calc Trace & Cross-Artifact Audit",
            location="Makati City, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(
                fc_mpa=28.0,
                fy_mpa=415.0,
                concrete_density_kn_m3=23.54,
            ),
        ),
        levels=levels,
        grids=grids,
        columns=cols,
    )
    project.structural_model = generate_structural_model(project)
    project.member_sizing = auto_size_members(project)
    project.load_generation = generate_loads(project)
    project.analysis_design.params = DesignParameters(
        soil_bearing_qa_kpa=180.0,
        main_bar_dia_beam_mm=16,
        main_bar_dia_col_mm=20,
    )
    project.soil_investigation.allowable_bearing_kpa = 180.0
    return project


def test_calculation_trace_api_all_element_types_and_errors(tmp_path):
    pid = f"TRACE-API-{uuid.uuid4().hex[:8]}"
    project = _build_full_building_project(pid)

    with TestClient(app) as client:
        try:
            create_resp = client.post("/api/projects", json=project.model_dump())
            assert create_resp.status_code in (200, 201), create_resp.text

            # Before running analysis, calculation trace must fail with 400
            pre_resp = client.get(f"/api/projects/{pid}/design/calculation-trace/beam/M1")
            assert pre_resp.status_code == 400

            # Run analysis & RC design
            run_resp = client.post(
                f"/api/projects/{pid}/design/run",
                json={"params": project.analysis_design.params.model_dump()},
            )
            assert run_resp.status_code == 200, run_resp.text

            # Add retaining wall (explicit override at 150 kPa with inherit_project_soil_qa=False)
            rw_payload = RetainingWallInput(
                wall_id="RW-EXPLICIT",
                label="Explicit 150 kPa Wall",
                retained_height_m=2.6,
                total_length_m=10.0,
                stem_thickness_mm=250.0,
                base_width_m=2.0,
                toe_width_m=0.5,
                base_thickness_mm=300.0,
                allowable_bearing_kpa=150.0,
                inherit_project_soil_qa=False,
            )
            rw_resp = client.post(
                f"/api/projects/{pid}/design/retaining-walls",
                json=rw_payload.model_dump(),
            )
            assert rw_resp.status_code == 200, rw_resp.text

            # Add steel roof truss
            truss_payload = RoofTrussInput(
                truss_id="TR-1",
                span_m=8.0,
                truss_spacing_m=3.0,
                pitch_deg=18.0,
                truss_type="Pratt",
                transfer_to_roof_beams=False,
            )
            truss_resp = client.post(
                f"/api/projects/{pid}/design/roof-trusses",
                json=truss_payload.model_dump(),
            )
            assert truss_resp.status_code == 200, truss_resp.text

            loaded = client.get(f"/api/projects/{pid}").json()
            ad = loaded["analysis_design"]
            beam_id = ad["beam_designs"][0]["member_id"]
            col_id = ad["column_designs"][0]["member_id"]
            ftg_node = ad["footing_designs"][0]["node_id"]
            slab0 = ad["slab_designs"][0]
            slab_key = f"{slab0['floor_level']}::{slab0['panel_id']}"

            expected_codes = {
                ("beam", str(beam_id)): "BEAM_ANCHORAGE_CUTOFF",
                ("column", str(col_id)): "COL_PM_APPROXIMATION",
                ("footing", f"N{ftg_node}"): "FTG_BIAXIAL_UPLIFT",
                ("slab", slab_key): "SLAB_OPENINGS_POINT_LOADS",
                ("retaining_wall", "RW-EXPLICIT"): "RW_GLOBAL_STABILITY",
                ("roof_truss", "TR-1"): "TRUSS_CONNECTIONS",
            }
            for (etype, eid), expected_lim in expected_codes.items():
                resp = client.get(
                    f"/api/projects/{pid}/design/calculation-trace/{etype}/{eid}"
                )
                assert resp.status_code == 200, f"{etype}/{eid}: {resp.text}"
                body = resp.json()
                assert body["element_type"] == etype
                assert len(body["inputs"]) >= 4
                assert len(body["steps"]) >= 3
                assert any("NSCP 2015" in s["code_clause"] for s in body["steps"])
                lim_codes = {l["code"] for l in body["limitations"]}
                assert expected_lim in lim_codes
                assert body["solver_stability_status"] == "STABLE"

                if etype == "retaining_wall":
                    qa_inputs = [i for i in body["inputs"] if "Allowable Bearing qa" in i["label"]]
                    assert qa_inputs
                    assert qa_inputs[0]["value"] == "150.0"
                    assert "Wall-specific override" in qa_inputs[0]["source"]

            # Error handling: invalid type -> 400, missing member -> 404
            bad_type = client.get(f"/api/projects/{pid}/design/calculation-trace/pile/P1")
            assert bad_type.status_code == 400
            missing_id = client.get(f"/api/projects/{pid}/design/calculation-trace/beam/999999")
            assert missing_id.status_code == 404

            # ProjectState extra='forbid' check remains intact
            with pytest.raises(Exception):
                ProjectState.model_validate({**loaded, "unexpected_field": 123})
        finally:
            proj_path = storage.project_path(pid)
            if proj_path.exists():
                proj_path.unlink()


def test_calculation_trace_surfaces_non_stable_solver_notice():
    project = _build_full_building_project("TRACE-SOLVER-WARN")
    ad, _ = run_analysis_and_design(project)
    project.analysis_design = ad
    project.analysis_design.solver_stability_status = "STABILIZED_ROTATIONAL_DOF"
    project.analysis_design.solver_diagnostics = {"regularized_dofs": 3}

    mid = project.analysis_design.beam_designs[0].member_id
    trace = build_member_calculation_trace(project, "beam", f"M{mid}")
    assert trace.solver_stability_status == "STABILIZED_ROTATIONAL_DOF"
    lim_codes = {lim.code for lim in trace.limitations}
    assert "SOLVER_STABILITY_NOTICE" in lim_codes
    notice_lim = next(l for l in trace.limitations if l.code == "SOLVER_STABILITY_NOTICE")
    assert "3" in notice_lim.detail


def test_module06_07_08_cross_artifact_consistency_audit():
    """
    Verify exact consistency across:
      - Module 06 (`AnalysisDesignState` schedules & mixed-bar callouts)
      - Module 07 (`build_dxf_bytes` DXF schedule text)
      - Module 08 (`build_obo_design_summary_rows`, `build_calculation_report_docx`,
                   `build_calculation_report_pdf`, and `compute_bom_summary`)
    """
    project = _build_full_building_project("CROSS-AUDIT-01")
    # Boost gravity load substantially so beams and/or columns receive realistic stepped/mixed bars
    for fl in project.load_generation.floor_loads:
        fl.live_load_kpa = 8.0
        fl.sdl_partitions_kpa = 3.5
    project.load_generation = generate_loads(project)

    ad, _ = run_analysis_and_design(project)
    project.analysis_design = ad
    # Attach a retaining wall so footings/walls also cross-check across Modules 06/07/08
    rw_in = RetainingWallInput(
        wall_id="RW-AUDIT",
        label="Perimeter Audit Wall",
        retained_height_m=2.4,
        total_length_m=10.0,
        stem_thickness_mm=250.0,
        base_width_m=2.0,
        toe_width_m=0.5,
        base_thickness_mm=300.0,
        allowable_bearing_kpa=180.0,
        inherit_project_soil_qa=True,
    )
    from backend.app.design.retaining_wall import design_retaining_wall

    ad.retaining_wall_inputs = [rw_in]
    ad.retaining_wall_designs = [design_retaining_wall(project, rw_in, ad.params)]

    # Ensure at least one beam AND one column demonstrate full mixed-bar cross-artifact parity
    from backend.app.design.bar_callouts import parse_bar_groups
    from backend.app.design.rc_design import override_member_design
    from backend.app.models import MemberOverrideRequest

    if not any((b.bars_top_start_spec and b.bars_top_start_spec.is_mixed) for b in ad.beam_designs):
        b0 = ad.beam_designs[0]
        ad = override_member_design(
            project,
            MemberOverrideRequest(
                target_type="beam",
                target_id=str(b0.member_id),
                updates={
                    "bars_top_start": "2-20mm (C) + 2-16mm (I)",
                    "bars_bot_mid": "2-20mm (C) + 1-16mm (I)",
                    "bars_top_end": "2-20mm (C) + 2-16mm (I)",
                },
            ),
        )
        project.analysis_design = ad

    if not any((c.main_bars_spec and c.main_bars_spec.is_mixed) for c in ad.column_designs):
        c0 = ad.column_designs[0]
        ad = override_member_design(
            project,
            MemberOverrideRequest(
                target_type="column",
                target_id=str(c0.member_id),
                updates={"main_bars": "4-25mm (C) + 4-20mm (S)"},
            ),
        )
        project.analysis_design = ad

    dp = ad.params

    # Compute governing beam & column schedules identically to Module 07 / 08 grouping
    beam_groups: dict[str, list] = {}
    for b in ad.beam_designs:
        beam_groups.setdefault(b.section_id, []).append(b)
    gov_beams = {
        sec_id: max(
            grp,
            key=lambda x: (
                round(
                    max(
                        bar_callout_summary(x.bars_top_start, 2, dp.main_bar_dia_beam_mm)[3],
                        bar_callout_summary(x.bars_bot_mid, 2, dp.main_bar_dia_beam_mm)[3],
                        bar_callout_summary(x.bars_top_end, 2, dp.main_bar_dia_beam_mm)[3],
                    ),
                    1,
                ),
                x.governing_dcr,
            ),
        )
        for sec_id, grp in beam_groups.items()
    }

    col_groups: dict[str, list] = {}
    for c in ad.column_designs:
        col_groups.setdefault(c.section_id, []).append(c)
    gov_cols = {
        sec_id: max(
            grp,
            key=lambda x: (
                round(bar_callout_summary(x.main_bars, 4, dp.main_bar_dia_col_mm)[3], 1),
                x.governing_dcr,
            ),
        )
        for sec_id, grp in col_groups.items()
    }

    # Module 08: BOM & OBO Executive Design Summary Rows
    bom = compute_bom_summary(project, BomCostParameters())
    assert bom.total_concrete_net_m3 > 0.0
    assert bom.total_rebar_kg > 0.0
    bom_dias = {r.diameter_mm: r.net_length_m for r in bom.rebar_rows}
    expected_dias: set[int] = set()
    for b in ad.beam_designs:
        for callout in (b.bars_top_start, b.bars_bot_mid, b.bars_top_end):
            for g in parse_bar_groups(callout):
                expected_dias.add(g.diameter_mm)
    for c in ad.column_designs:
        for g in parse_bar_groups(c.main_bars):
            expected_dias.add(g.diameter_mm)
    for d_mm in sorted(expected_dias):
        assert bom_dias.get(d_mm, 0.0) > 0.0, f"Bar diameter {d_mm}mm missing from BOM"

    obo_rows = build_obo_design_summary_rows(project)
    obo_flat = "\n".join(" | ".join(r) for r in obo_rows)

    project.reporting = ReportState(bom=bom)
    docx_bytes = build_calculation_report_docx(project)
    doc = docx.Document(BytesIO(docx_bytes))
    docx_text = "\n".join(
        [p.text for p in doc.paragraphs]
        + [cell.text for tbl in doc.tables for row in tbl.rows for cell in row.cells]
    )

    pdf_bytes = build_calculation_report_pdf(project)
    pdf_doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    pdf_text = "\n".join(page.get_text("text") for page in pdf_doc)

    # Module 07: DXF text entities
    dxf_bytes, _ = build_dxf_bytes(project)
    doc_dxf = ezdxf.read(StringIO(dxf_bytes.decode("utf-8", errors="ignore")))
    dxf_text = "\n".join(
        e.plain_text() if hasattr(e, "plain_text") else getattr(e.dxf, "text", "")
        for e in doc_dxf.modelspace()
        if e.dxftype() in ("TEXT", "MTEXT")
    )

    # Cross-check governing beams across Modules 06 -> 07 (DXF) & 08 (OBO summary, DOCX, PDF)
    for sec_id, gb in gov_beams.items():
        dim_mm = f"{gb.width_mm:.0f}x{gb.depth_mm:.0f}"
        dim_m = f"{gb.width_mm / 1000.0:.2f}m x {gb.depth_mm / 1000.0:.2f}m"
        assert sec_id in dxf_text and dim_mm in dxf_text
        assert gb.bars_top_start in dxf_text
        assert gb.bars_bot_mid in dxf_text
        assert gb.bars_top_end in dxf_text

        assert sec_id in obo_flat and dim_m in obo_flat
        assert gb.bars_top_start in obo_flat and gb.bars_bot_mid in obo_flat

        assert gb.bars_top_start in docx_text and gb.bars_bot_mid in docx_text
        assert gb.bars_top_start in pdf_text and gb.bars_bot_mid in pdf_text

    # Cross-check governing columns across Modules 06 -> 07 & 08
    for sec_id, gc in gov_cols.items():
        dim_mm = f"{gc.width_mm:.0f}x{gc.depth_mm:.0f}"
        dim_m = f"{gc.width_mm / 1000.0:.2f}m x {gc.depth_mm / 1000.0:.2f}m"
        assert sec_id in dxf_text and dim_mm in dxf_text
        assert gc.main_bars in dxf_text

        assert sec_id in obo_flat and dim_m in obo_flat and gc.main_bars in obo_flat
        assert gc.main_bars in docx_text
        assert gc.main_bars in pdf_text

    # Cross-check governing footings & retaining wall
    f0 = ad.footing_designs[0]
    ftg_dim_dxf = f"{f0.b_m:.2f}x{f0.l_m:.2f}x{f0.thickness_mm:.0f}"
    assert ftg_dim_dxf in dxf_text
    assert f0.bottom_bars_x in dxf_text and f0.bottom_bars_x in obo_flat
    assert f0.bottom_bars_x in docx_text and f0.bottom_bars_x in pdf_text

    rw0 = ad.retaining_wall_designs[0]
    assert rw0.stem_vertical_bars in obo_flat
    assert rw0.stem_vertical_bars in docx_text and rw0.stem_vertical_bars in pdf_text
