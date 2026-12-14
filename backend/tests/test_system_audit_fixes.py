import importlib
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
import pytest

from backend.app import storage
from backend.app.cad.dxf_builder import _draw_schedule_item
from backend.app.design.anl_parser import parse_staad_anl
from backend.app.main import app
from backend.app.models import (
    AnalyticalMember,
    AnalyticalNode,
    BomCostParameters,
    ColumnDesignResult,
    CombinedFootingDesign,
    MatFoundationDesign,
    ProjectState,
)
from backend.app.pdf_importer.schemas import ImportDocumentState
from backend.app.pdf_importer.service import list_imports
from backend.app.pdf_importer.staad_importer import _expand_staad_id_list
from backend.app.reports.bom_engine import compute_bom_summary
from backend.app.reports.calc_sheets import build_obo_design_summary_rows
from backend.app.reports.pdf_builder import _safe_pdf_text, build_calculation_report_pdf

verification_router_mod = importlib.import_module("backend.app.verification.router")


def _minimal_project_dict(pid: str = "AUDIT-01", name: str = "A & B Builders <Tower>") -> dict:
    return {
        "project_info": {
            "project_id": pid,
            "project_name": name,
            "location": "Baguio City & Benguet",
            "design_code": "NSCP 2015",
            "materials": {
                "fc_mpa": 28.0,
                "fy_mpa": 415.0,
                "concrete_density_kn_m3": 23.54,
            },
        },
        "levels": [
            {"id": "1F", "elevation_m": 0.0},
            {"id": "2F", "elevation_m": 3.2},
            {"id": "ROOF", "elevation_m": 6.4},
        ],
        "columns": [
            {"id": "C1", "grid": "A-1", "x_m": 0.0, "y_m": 0.0, "width_mm": 400, "depth_mm": 400},
            {"id": "C2", "grid": "A-2", "x_m": 5.0, "y_m": 0.0, "width_mm": 400, "depth_mm": 400},
            {"id": "C3", "grid": "B-1", "x_m": 0.0, "y_m": 4.5, "width_mm": 400, "depth_mm": 400},
            {"id": "C4", "grid": "B-2", "x_m": 5.0, "y_m": 4.5, "width_mm": 400, "depth_mm": 400},
        ],
    }


def _full_pipeline_project(client: TestClient, pid: str = "AUDIT-PIPE", name: str = "R & D <Test>") -> ProjectState:
    assert client.post("/api/projects", json=_minimal_project_dict(pid, name)).status_code == 200
    assert client.post(f"/api/projects/{pid}/geometry/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/sizing/auto-size", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/loads/generate", json={}).status_code == 200
    assert client.post(f"/api/projects/{pid}/design/run", json={}).status_code == 200
    return storage.load_project(pid)


def test_combined_footing_obo_summary_and_pdf_xml_escaping(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "vol"))
    client = TestClient(app, headers={"Origin": "http://testserver"})
    proj = _full_pipeline_project(client, "XML-CF-01", "A & B Engineering <Phase 1>")
    proj.analysis_design.combined_footing_designs = [
        CombinedFootingDesign(
            combined_id="CF1",
            merged_node_ids=[1, 2],
            merged_footing_marks=["F1", "F1"],
            center_x_m=2.5,
            center_z_m=0.0,
            y_m=0.0,
            length_l_m=6.4,
            width_b_m=2.0,
            thickness_mm=500.0,
            total_pu_kn=1100.0,
            total_ps_kn=800.0,
            q_max_kpa=125.0,
            q_net_allow_kpa=180.0,
            bearing_dcr=0.69,
            one_way_shear_dcr=0.45,
            punching_shear_dcr=0.52,
            top_long_bars="8-16mm",
            bot_long_bars="10-16mm",
            bot_trans_bars="16mm @ 175mm o.c.",
            status="PASS",
        )
    ]

    rows = build_obo_design_summary_rows(proj)
    assert any("CF1 (Combined)" in r[0] and "16mm @ 175mm o.c." in r[2] for r in rows)

    assert _safe_pdf_text("A & B <Builders>") == "A &amp; B &lt;Builders&gt;"
    pdf_bytes = build_calculation_report_pdf(proj)
    assert pdf_bytes[:5] == b"%PDF-"


def test_anl_parser_preserves_column_tension_uplift():
    proj = ProjectState(
        project_info={
            "project_id": "ANL-UP",
            "project_name": "Uplift Test",
            "location": "Manila",
            "design_code": "NSCP 2015",
            "materials": {"fc_mpa": 28.0, "fy_mpa": 415.0, "concrete_density_kn_m3": 23.54},
        },
        levels=[{"id": "1F", "elevation_m": 0.0}, {"id": "2F", "elevation_m": 3.0}],
        columns=[{"id": "C1", "grid": "A-1", "x_m": 0.0, "y_m": 0.0, "width_mm": 400, "depth_mm": 400}],
    )
    proj.structural_model.nodes = [
        AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="1F", is_support=True, support_type="FIXED"),
        AnalyticalNode(node_id=2, x_m=0.0, y_m=3.0, z_m=0.0, floor_level="2F"),
    ]
    proj.structural_model.members = [
        AnalyticalMember(member_id=1, start_node=1, end_node=2, member_type="column", floor_level="1F", length_m=3.0)
    ]

    anl = """
BEAM END FORCES
   BEAM   LOAD       JT     AXIAL       SHEAR-Y     SHEAR-Z     TORSION     MOM-Y       MOM-Z
      1    101        1    -120.00      12.00       0.00        0.00        0.00        18.00
                      2     120.00     -12.00       0.00        0.00        0.00        18.00
END OF LATEST ANALYSIS
"""
    results = parse_staad_anl(anl, proj)
    assert results.column_envelopes[1].pu_min_kn == pytest.approx(-120.0)


def test_add_member_replicate_all_floors_never_duplicates_member_ids(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "vol"))
    client = TestClient(app, headers={"Origin": "http://testserver"})
    pid = "DUP-MID-01"
    assert client.post("/api/projects", json=_minimal_project_dict(pid)).status_code == 200
    assert client.post(f"/api/projects/{pid}/geometry/generate", json={}).status_code == 200

    # Insert mid-span node on 2F along A-1..A-2 at x=2.5, z=0.0 so replicate splits ROOF host beam
    p = storage.load_project(pid)
    nid_2f_b1 = next(n.node_id for n in p.structural_model.nodes if n.floor_level == "2F" and abs(n.x_m - 0.0) < 0.05 and abs(n.z_m - 4.5) < 0.05)
    mid_nid = max(n.node_id for n in p.structural_model.nodes) + 1
    p.structural_model.nodes.append(
        AnalyticalNode(node_id=mid_nid, x_m=2.5, y_m=3.2, z_m=0.0, floor_level="2F", grid_ref="X-1")
    )
    storage.save_project(p)

    res = client.post(
        f"/api/projects/{pid}/geometry/members",
        json={
            "start_node": nid_2f_b1,
            "end_node": mid_nid,
            "member_type": "secondary_beam",
            "floor_level": "2F",
            "replicate_all_floors": True,
        },
    )
    assert res.status_code == 200, res.text
    mids = [m["member_id"] for m in res.json()["members"]]
    assert len(mids) == len(set(mids)), f"Duplicate member_id found: {mids}"


def test_bom_includes_mat_and_combined_footings(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "vol"))
    client = TestClient(app, headers={"Origin": "http://testserver"})
    proj = _full_pipeline_project(client, "BOM-MAT-01")
    proj.foundation_system = "mat_raft"
    proj.analysis_design.footing_designs = []
    proj.analysis_design.mat_foundation_design = MatFoundationDesign(
        mat_id="MAT-1",
        y_m=0.0,
        min_x_m=-0.75,
        max_x_m=5.75,
        min_z_m=-0.75,
        max_z_m=5.25,
        width_bx_m=6.5,
        length_lz_m=6.0,
        thickness_mm=600.0,
        total_pu_kn=2400.0,
        total_ps_kn=1800.0,
        eccentricity_ex_m=0.05,
        eccentricity_ez_m=0.04,
        q_max_kpa=65.0,
        q_min_kpa=45.0,
        q_net_allow_kpa=150.0,
        bearing_dcr=0.43,
        max_punching_dcr=0.51,
        top_bars_x="16mm @ 200mm o.c.",
        top_bars_z="16mm @ 200mm o.c.",
        bot_bars_x="16mm @ 150mm o.c.",
        bot_bars_z="16mm @ 150mm o.c.",
        status="PASS",
    )

    bom = compute_bom_summary(proj, BomCostParameters())
    groups = {r.element_group: r for r in bom.concrete_rows}
    assert "Mat / Raft Foundation" in groups
    assert groups["Mat / Raft Foundation"].net_volume_m3 == pytest.approx(6.5 * 6.0 * 0.6, rel=1e-3)
    assert bom.total_rebar_kg > 0


def test_cad_schedule_picks_governing_member_not_first():
    import ezdxf

    doc = ezdxf.new("R2010")
    msp = doc.modelspace()
    proj = ProjectState(
        project_info={
            "project_id": "CAD-GOV",
            "project_name": "Governing Schedule",
            "location": "Manila",
            "design_code": "NSCP 2015",
            "materials": {"fc_mpa": 28.0, "fy_mpa": 415.0, "concrete_density_kn_m3": 23.54},
        },
        levels=[{"id": "1F", "elevation_m": 0.0}],
        columns=[{"id": "C1", "grid": "A-1", "x_m": 0.0, "y_m": 0.0, "width_mm": 400, "depth_mm": 400}],
    )
    proj.analysis_design.column_designs = [
        ColumnDesignResult(
            member_id=1,
            floor_level="1F",
            section_id="C1",
            width_mm=400,
            depth_mm=400,
            length_m=3.2,
            pu_max_kn=400,
            pu_min_kn=120,
            mux_max_knm=40,
            muy_max_knm=30,
            vu_max_kn=25,
            governing_combo="1.2DL+1.6LL",
            rho_provided=0.0157,
            main_bars="8-20mm",
            ties_confined="10mm @ 100mm o.c.",
            ties_mid="10mm @ 150mm o.c.",
            pm_dcr=0.45,
            shear_dcr=0.20,
            governing_dcr=0.45,
            status="PASS",
        ),
        ColumnDesignResult(
            member_id=2,
            floor_level="1F",
            section_id="C1",
            width_mm=400,
            depth_mm=400,
            length_m=3.2,
            pu_max_kn=1200,
            pu_min_kn=350,
            mux_max_knm=140,
            muy_max_knm=110,
            vu_max_kn=75,
            governing_combo="1.2DL+1.0EX+",
            rho_provided=0.0368,
            main_bars="12-25mm",
            ties_confined="10mm @ 90mm o.c.",
            ties_mid="10mm @ 150mm o.c.",
            pm_dcr=0.92,
            shear_dcr=0.55,
            governing_dcr=0.92,
            status="PASS",
        ),
    ]
    _draw_schedule_item(msp, proj, "schedule_columns", (0.0, 0.0, 100.0, 50.0), 1.0)
    texts = [e.dxf.text for e in msp if e.dxftype() in ("TEXT", "MTEXT")]
    joined = " | ".join(texts)
    assert "12-25mm" in joined
    assert "8-20mm" not in joined


def test_verification_pdf_respects_stale_commit_gate(monkeypatch):
    fake_status = {
        "release_gate": "UNVERIFIED_BUILD",
        "gate_reason": "Working code moved beyond last verified commit.",
        "latest_run": {
            "run_id": "VV-20261206",
            "timestamp_utc": "2026-12-06T00:00:00Z",
            "git_commit": "deadbeef",
            "app_version": "1.0.0",
            "release_gate": "VERIFIED_RELEASE",
            "gate_reason": "Stale record claim",
            "benchmarks_total": 1,
            "benchmarks_passed": 1,
            "benchmarks": [],
        },
    }
    captured = {}
    monkeypatch.setattr(verification_router_mod, "get_verification_status", lambda: fake_status)

    def _fake_pdf(record):
        captured["release_gate"] = record.get("release_gate")
        return b"%PDF-1.4\n%%EOF"

    monkeypatch.setattr(verification_router_mod, "build_verification_pdf", _fake_pdf)
    resp = verification_router_mod.api_verification_report_pdf()
    assert captured["release_gate"] == "UNVERIFIED_BUILD"
    assert "UNVERIFIED.pdf" in resp.headers["content-disposition"]


def test_security_rbac_and_approval_field_protection(tmp_path, monkeypatch):
    vol = tmp_path / "sec_vol"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-secret-0123456789abcdef0123456789")
    monkeypatch.setenv("BETA_USERS", "viewer1:viewpass,eng1:engpass")
    monkeypatch.setenv("AUTH_ROLES", "eng1:engineer")

    viewer = TestClient(app, headers={"Origin": "http://testserver"})
    assert viewer.post("/api/auth/login", json={"username": "viewer1", "password": "viewpass"}).status_code == 200

    eng = TestClient(app, headers={"Origin": "http://testserver"})
    assert eng.post("/api/auth/login", json={"username": "eng1", "password": "engpass"}).status_code == 200

    forged = _minimal_project_dict("SEC-01")
    forged["analysis_design"] = {
        "engineer_approved": True,
        "approved_release_gate": "VERIFIED_RELEASE",
        "approved_by": "forger",
    }
    forged["structural_model"] = {"engineer_approved": True}
    # Viewer is strictly read-only on all mutating API endpoints
    assert viewer.post("/api/projects", json=forged).status_code == 403
    assert viewer.post("/api/projects/SEC-01/design/run").status_code == 403
    assert viewer.delete("/api/projects/SEC-01").status_code == 403
    assert viewer.post("/api/projects/SEC-01/geometry/approve").status_code == 403
    assert viewer.post("/api/projects/SEC-01/sizing/approve").status_code == 403
    assert viewer.post("/api/projects/SEC-01/loads/approve").status_code == 403
    assert viewer.put("/api/profile", json={"full_name": "Attacker"}).status_code == 403

    # Even an engineer cannot forge approval fields via POST /api/projects
    assert eng.post("/api/projects", json=forged).status_code == 200
    saved = eng.get("/api/projects/SEC-01").json()
    assert saved["analysis_design"]["engineer_approved"] is False
    assert saved["analysis_design"]["approved_release_gate"] is None
    assert saved["structural_model"]["engineer_approved"] is False


def test_staad_range_cap_legacy_migration_delete_cleanup_and_list_imports(tmp_path, monkeypatch):
    with pytest.raises(ValueError, match="maximum allowed is 100,000"):
        _expand_staad_id_list(["1", "TO", "999999999"], [], {})

    vol = tmp_path / "mig_vol"
    monkeypatch.setenv("DATA_DIR", str(vol))

    # Legacy v0 JSON with `pdelta` under seismic
    proj_dir = vol / "projects"
    proj_dir.mkdir(parents=True, exist_ok=True)
    legacy = _minimal_project_dict("LEG-01", "Legacy Project")
    legacy["load_generation"] = {"seismic": {"zone": 4, "pdelta": True}}
    (proj_dir / "LEG-01.json").write_text(__import__("json").dumps(legacy), encoding="utf-8")

    listed = storage.list_projects()
    leg_item = next(p for p in listed if p["project_id"] == "LEG-01")
    assert leg_item["corrupted"] is False

    # list_imports preserves source_format ("CAD" / "STAAD")
    imp_doc_dir = vol / "imports" / "LEG-01" / "doc-cad"
    imp_doc_dir.mkdir(parents=True, exist_ok=True)
    st = ImportDocumentState(
        doc_id="doc-cad",
        project_id="LEG-01",
        filename="plan.dxf",
        source_format="CAD",
        file_size_bytes=123,
        sha256="0" * 64,
        page_count=1,
        pages=[],
        created_at="2026-12-06T00:00:00Z",
        updated_at="2026-12-06T00:00:00Z",
    )
    (imp_doc_dir / "state.json").write_text(st.model_dump_json(), encoding="utf-8")
    summaries = list_imports("LEG-01")
    assert len(summaries) == 1
    assert summaries[0].source_format == "CAD"

    # Add decoy report + backup dirs and confirm delete_project cleans them
    rep_dir = vol / "exports" / "reports" / "LEG-01"
    bak_dir = vol / "backups" / "LEG-01"
    rep_dir.mkdir(parents=True, exist_ok=True)
    bak_dir.mkdir(parents=True, exist_ok=True)
    (rep_dir / "report.pdf").write_bytes(b"%PDF-1.4")
    (bak_dir / "snap.json").write_text("{}", encoding="utf-8")

    storage.delete_project("LEG-01")
    assert not rep_dir.exists()
    assert not bak_dir.exists()


def test_image_validation_and_readonly_get_downloads(tmp_path, monkeypatch):
    import base64
    from pydantic import ValidationError
    from backend.app.design.rc_design import run_analysis_and_design
    from backend.app.geometry.generator import generate_structural_model
    from backend.app.loads.engine import generate_loads
    from backend.app.models import (
        Column,
        GridLine,
        Grids,
        Level,
        PinDesignSnapshotRequest,
        ProjectInfo,
        ProjectMaterialProperties,
        ProjectState,
    )
    from backend.app.profile import EngineerProfile
    from backend.app.sizing.engine import auto_size_members

    # 1x1 valid PNG bytes
    tiny_png = (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
        b"\x08\x02\x00\x00\x00\x90wS\xde\x00\x00\x00\x0cIDATx\x9cc`\x00\x00"
        b"\x00\x02\x00\x01\xe2!\xbc3\x00\x00\x00\x00IEND\xaeB`\x82"
    )
    tiny_b64 = base64.b64encode(tiny_png).decode("ascii")
    valid_url = f"data:image/png;base64,{tiny_b64}"

    ok_req = PinDesignSnapshotRequest(title="Valid Map", caption="ok", image_data_url=valid_url)
    assert ok_req.image_data_url.startswith("data:image/png;base64,")

    for bad_url in (
        "https://evil.example/xx.png",
        "data:image/svg+xml;base64,PHN2Zy8+",
        f"data:image/jpeg;base64,{tiny_b64}",
        "data:image/png;base64,not_valid_base64!!!",
    ):
        with pytest.raises(ValidationError):
            PinDesignSnapshotRequest(title="Bad", image_data_url=bad_url)

    ok_prof = EngineerProfile(full_name="Engr. Valid", signature_image_b64=tiny_b64)
    assert ok_prof.signature_image_b64 == tiny_b64
    with pytest.raises(ValidationError):
        EngineerProfile(full_name="Engr. Bad", signature_image_b64="R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7")

    # Read-only GET download endpoints must not mutate project.json or exports/
    vol = tmp_path / "ro_dl_vol"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "false")

    p = ProjectState(
        project_info=ProjectInfo(
            project_id="RO-DL-01",
            project_name="ReadOnly DL",
            location="Manila",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=4.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=4.0)],
        ),
        columns=[
            Column(id="C-A1", grid="A-1", floor_level="2F", x_m=0.0, y_m=0.0, width_mm=350, depth_mm=350),
            Column(id="C-B1", grid="B-1", floor_level="2F", x_m=4.0, y_m=0.0, width_mm=350, depth_mm=350),
            Column(id="C-A2", grid="A-2", floor_level="2F", x_m=0.0, y_m=4.0, width_mm=350, depth_mm=350),
            Column(id="C-B2", grid="B-2", floor_level="2F", x_m=4.0, y_m=4.0, width_mm=350, depth_mm=350),
        ],
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.load_generation = generate_loads(p)
    p.analysis_design, _ = run_analysis_and_design(p)
    storage.save_project(p)
    client = TestClient(app, headers={"Origin": "http://testserver"})

    r_std = client.get("/api/projects/RO-DL-01/staad/download")
    assert r_std.status_code == 200
    assert not (vol / "exports" / "RO-DL-01.std").exists()

    r_dxf = client.get("/api/projects/RO-DL-01/cad/download/dxf")
    assert r_dxf.status_code == 200
    assert storage.load_project("RO-DL-01").cad_drawings.generated_at is None

    r_csv = client.get("/api/projects/RO-DL-01/reports/download/bom-csv")
    assert r_csv.status_code == 200
    assert storage.load_project("RO-DL-01").reporting.bom is None


def test_batch4_engineering_and_perf_fixes():
    from unittest.mock import patch
    from backend.app.design.retaining_wall import design_retaining_wall
    from backend.app.design.secondary_elements import design_roof_truss
    from backend.app.geometry.validator import validate_structural_model
    from backend.app.models import (
        AnalyticalNode,
        Level,
        LoadGenerationState,
        ProjectInfo,
        ProjectMaterialProperties,
        ProjectState,
        ReportState,
        RetainingWallInput,
        RoofTrussInput,
        SeismicParameters,
        SeismicSummary,
        StructuralModelState,
        WindParameters,
    )
    from backend.app.reports.bom_engine import compute_bom_summary
    from backend.app.reports.docx_builder import build_calculation_report_docx
    from backend.app.reports.pdf_builder import build_calculation_report_pdf
    from backend.app.staad import build_staad_text

    # 1. Roof truss bottom-chord wind uplift compression check
    p_low = ProjectState(
        project_info=ProjectInfo(
            project_id="TR-UPLIFT",
            project_name="Truss Uplift",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=[Level(id="BASE", elevation_m=0.0)],
        columns=[],
        load_generation=LoadGenerationState(wind=WindParameters(basic_wind_speed_kph=120.0)),
    )
    p_hi = p_low.model_copy(deep=True)
    p_hi.load_generation.wind.basic_wind_speed_kph = 380.0
    tr_in = RoofTrussInput(truss_id="T1", span_m=12.0, truss_spacing_m=3.5, pitch_deg=12.0, truss_type="Pratt")
    res_low = design_roof_truss(p_low, tr_in)
    res_hi = design_roof_truss(p_hi, tr_in)
    assert res_hi.bottom_chord_section != res_low.bottom_chord_section or res_hi.max_chord_dcr >= res_low.max_chord_dcr

    # 2. Retaining wall groundwater uplift + submerged stem gamma_sub
    rw_dry = design_retaining_wall(
        p_low,
        RetainingWallInput(wall_id="RW1", retained_height_m=3.2, base_width_m=2.6, water_table_height_m=0.0),
    )
    rw_wet = design_retaining_wall(
        p_low,
        RetainingWallInput(wall_id="RW1", retained_height_m=3.2, base_width_m=2.6, water_table_height_m=2.5),
    )
    assert rw_wet.fs_overturning < rw_dry.fs_overturning
    assert rw_wet.fs_sliding < rw_dry.fs_sliding
    assert rw_wet.max_toe_bearing_kpa != rw_dry.max_toe_bearing_kpa

    # 3. STAAD Method B distinct PX/PZ and use_pdelta -> REPEAT LOAD
    p_st = p_low.model_copy(deep=True)
    p_st.levels = [Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.5)]
    p_st.structural_model = StructuralModelState(
        nodes=[
            AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED"),
            AnalyticalNode(node_id=2, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F"),
        ],
        members=[],
    )
    # Give minimal sizing + loads
    from backend.app.models import LoadCombinationDef, MemberPropertyAssignment, MemberSizingState, SectionDefinition, AnalyticalMember
    p_st.structural_model.members = [
        AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=2, floor_level="2F", length_m=3.5)
    ]
    p_st.member_sizing = MemberSizingState(
        sections=[SectionDefinition(section_id="C1", label="C1", category="column", width_mm=400.0, depth_mm=400.0)],
        member_assignments=[MemberPropertyAssignment(member_id=1, section_id="C1")],
    )
    p_st.load_generation = LoadGenerationState(
        generated_at="2026-12-06T00:00:00Z",
        seismic=SeismicParameters(
            staad_seismic_method="ubc_auto",
            use_method_b_period=True,
            computed_rayleigh_tx_sec=0.31,
            computed_rayleigh_tz_sec=0.47,
            use_pdelta=True,
        ),
        seismic_summary=SeismicSummary(z_factor=0.4, na=1.0, nv=1.0, ca=0.44, cv=0.64, building_height_m=3.5, period_t_sec=0.47),
        combinations=[LoadCombinationDef(combo_id=101, name="1.4DL", design_basis="LRFD", factors={"DL": 1.4})],
    )
    std_txt = build_staad_text(p_st)
    assert "PX 0.310 PZ 0.470" in std_txt
    assert "REPEAT LOAD" in std_txt
    assert "PDELTA " in std_txt

    # 4. Shared figure_cache across DOCX + PDF builders
    p_st.analysis_design.generated_at = "2026-12-06T00:00:00Z"
    p_st.reporting = ReportState(bom=compute_bom_summary(p_st, p_st.reporting.bom_params))
    cache: dict[str, object] = {}
    from backend.app.reports import obo_visuals
    with patch.object(obo_visuals, "render_3d_solid_rendered_png", wraps=obo_visuals.render_3d_solid_rendered_png) as spy_solid:
        import backend.app.reports.docx_builder as db_mod
        import backend.app.reports.pdf_builder as pb_mod
        with patch.object(db_mod, "render_3d_solid_rendered_png", side_effect=spy_solid), patch.object(
            pb_mod, "render_3d_solid_rendered_png", side_effect=spy_solid
        ):
            build_calculation_report_docx(p_st, figure_cache=cache)
            calls_after_docx = spy_solid.call_count
            build_calculation_report_pdf(p_st, figure_cache=cache)
            assert spy_solid.call_count == calls_after_docx
    assert "cover_3d" in cache

    # 5. Spatial hash duplicate node check across cell boundaries (x=0.009 vs x=0.011 at tol=0.01)
    m_dup = StructuralModelState(
        nodes=[
            AnalyticalNode(node_id=10, x_m=0.009, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED"),
            AnalyticalNode(node_id=20, x_m=0.011, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED"),
        ],
        members=[],
    )
    issues = validate_structural_model(m_dup)
    dup_issues = [iss for iss in issues if iss.code == "DUPLICATE_NODE"]
    assert len(dup_issues) == 1
    assert dup_issues[0].node_ids == [10, 20]


def test_shx_vector_grids_chamfer_omitted_beams_and_scwb_presizing(tmp_path, monkeypatch):
    import pymupdf
    from backend.app.pdf_importer.detector import detect_vector_elements
    from backend.app.pdf_importer.schemas import ExtractionOptions, PageInfo
    from backend.app.models import (
        Column,
        GridLine,
        Grids,
        Level,
        ProjectInfo,
        ProjectMaterialProperties,
        ProjectState,
        SizingOptions,
    )
    from backend.app.sizing.engine import auto_size_members

    # --- 1. Feature 1: SHX vector dashed-grid + bubble fallback (0 selectable text) ---
    pdf_path = tmp_path / "shx_mock.pdf"
    doc = pymupdf.open()
    page = doc.new_page(width=1000, height=700)
    x_positions = [200, 350, 500, 650]
    y_positions = [150, 300, 450]
    # Draw dashed grid segments (no text anywhere on page!) and circular perimeter bubbles
    for xp in x_positions:
        for seg_y in range(130, 510, 24):
            page.draw_line((xp, seg_y), (xp, seg_y + 12))
        page.draw_circle((xp, 90), 14)
    for yp in y_positions:
        for seg_x in range(180, 700, 24):
            page.draw_line((seg_x, yp), (seg_x + 12, yp))
        page.draw_circle((140, yp), 14)
    doc.save(str(pdf_path))
    doc.close()

    pi_page = PageInfo(
        page_number=1,
        width_pt=1000.0,
        height_pt=700.0,
        width_px=1000,
        height_px=700,
        dpi=72,
        classification="vector",
        drawing_count=100,
        image_count=0,
        text_word_count=0,
        image_coverage=0.0,
        image_filename="page_001.png",
    )
    det = detect_vector_elements(pdf_path, pi_page, options=ExtractionOptions(require_grid_label=True, detect_columns=False))
    det_x = sorted(g.label for g in det.grids if g.axis == "x")
    det_y = sorted(g.label for g in det.grids if g.axis == "y")
    assert det_x == ["A", "B", "C", "D"]
    assert det_y == ["1", "2", "3"]
    assert all(g.confidence == pytest.approx(0.78, abs=0.05) for g in det.grids)

    # --- 2 & 3. Features 2 & 3: Omitted beams, outer chamfers, and SCWB pre-sizing ---
    vol = tmp_path / "f23_vol"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "false")

    # Stepped chamfer corner (E-2 missing E-1 while F-2 and F-1 exist) + 12m long-span girder (B->E)
    p = ProjectState(
        project_info=ProjectInfo(
            project_id="FEAT-23",
            project_name="Features 2 & 3",
            location="Manila",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=[
            Level(id="1F", elevation_m=0.0),
            Level(id="2F", elevation_m=4.0),
            Level(id="3F", elevation_m=7.2),
        ],
        grids=Grids(
            x_grids=[
                GridLine(label="A", coord_m=0.0),
                GridLine(label="E", coord_m=12.0),
                GridLine(label="F", coord_m=16.5),
            ],
            y_grids=[
                GridLine(label="1", coord_m=0.0),
                GridLine(label="2", coord_m=3.0),
                GridLine(label="3", coord_m=7.5),
            ],
        ),
        columns=[
            Column(id="C-A2", grid="A-2", floor_level="1F", x_m=0.0, y_m=3.0, width_mm=350, depth_mm=350),
            Column(id="C-A3", grid="A-3", floor_level="1F", x_m=0.0, y_m=7.5, width_mm=350, depth_mm=350),
            Column(id="C-E2", grid="E-2", floor_level="1F", x_m=12.0, y_m=3.0, width_mm=350, depth_mm=350),
            Column(id="C-E3", grid="E-3", floor_level="1F", x_m=12.0, y_m=7.5, width_mm=350, depth_mm=350),
            Column(id="C-F1", grid="F-1", floor_level="1F", x_m=16.5, y_m=0.0, width_mm=350, depth_mm=350),
            Column(id="C-F2", grid="F-2", floor_level="1F", x_m=16.5, y_m=3.0, width_mm=350, depth_mm=350),
            Column(id="C-F3", grid="F-3", floor_level="1F", x_m=16.5, y_m=7.5, width_mm=350, depth_mm=350),
            # Upper story continues identically
            Column(id="C2-A2", grid="A-2", floor_level="2F", x_m=0.0, y_m=3.0, width_mm=350, depth_mm=350),
            Column(id="C2-A3", grid="A-3", floor_level="2F", x_m=0.0, y_m=7.5, width_mm=350, depth_mm=350),
            Column(id="C2-E2", grid="E-2", floor_level="2F", x_m=12.0, y_m=3.0, width_mm=350, depth_mm=350),
            Column(id="C2-E3", grid="E-3", floor_level="2F", x_m=12.0, y_m=7.5, width_mm=350, depth_mm=350),
            Column(id="C2-F1", grid="F-1", floor_level="2F", x_m=16.5, y_m=0.0, width_mm=350, depth_mm=350),
            Column(id="C2-F2", grid="F-2", floor_level="2F", x_m=16.5, y_m=3.0, width_mm=350, depth_mm=350),
            Column(id="C2-F3", grid="F-3", floor_level="2F", x_m=16.5, y_m=7.5, width_mm=350, depth_mm=350),
        ],
    )
    storage.save_project(p)
    client = TestClient(app, headers={"Origin": "http://testserver"})

    r_gen = client.post("/api/projects/FEAT-23/geometry/generate", json={"max_beam_span_m": 15.0})
    assert r_gen.status_code == 200, r_gen.text
    sm = r_gen.json()
    beams_2f = [m for m in sm["members"] if m["member_type"] != "column" and m["floor_level"] == "2F"]
    assert len(beams_2f) >= 6

    # Connect chamfer on 2F -> must add diagonal edge_beam E-2 (12,3) -> F-1 (16.5,0)
    r_ch = client.post("/api/projects/FEAT-23/geometry/connect-chamfers?floor_level=2F")
    assert r_ch.status_code == 200, r_ch.text
    chamfers = [m for m in r_ch.json()["members"] if m["grid_ref"] == "CHAMFER"]
    assert len(chamfers) == 1
    assert chamfers[0]["length_m"] == pytest.approx(5.4083, abs=0.02)

    # Delete an auto-generated beam on 2F -> persists across regenerate, then restores cleanly
    auto_bm = next(m for m in r_ch.json()["members"] if m["member_type"] == "primary_beam" and m["floor_level"] == "2F")
    r_del = client.delete(f"/api/projects/FEAT-23/geometry/members/{auto_bm['member_id']}")
    assert r_del.status_code == 200
    assert len(r_del.json()["omitted_beams"]) == 1

    r_regen = client.post("/api/projects/FEAT-23/geometry/generate", json={"max_beam_span_m": 15.0})
    assert r_regen.status_code == 200
    assert len(r_regen.json()["omitted_beams"]) == 1
    assert any(m["grid_ref"] == "CHAMFER" for m in r_regen.json()["members"])
    assert len([m for m in r_regen.json()["members"] if m["member_type"] == "primary_beam" and m["floor_level"] == "2F"]) == len(beams_2f) - 1

    r_rest = client.post("/api/projects/FEAT-23/geometry/restore-omitted-beams")
    assert r_rest.status_code == 200
    assert len(r_rest.json()["omitted_beams"]) == 0
    assert len([m for m in r_rest.json()["members"] if m["member_type"] == "primary_beam" and m["floor_level"] == "2F"]) == len(beams_2f)

    # Feature 3: SCWB-aware column pre-sizing on 12m long-span girder frame
    p_sz = storage.load_project("FEAT-23")
    sz_on = auto_size_members(p_sz, options=SizingOptions(seismic_smrf_zone4=True, scwb_aware_column_sizing=True))
    sz_off = auto_size_members(p_sz, options=SizingOptions(seismic_smrf_zone4=True, scwb_aware_column_sizing=False))
    max_col_on = max(s.width_mm for s in sz_on.sections if s.category == "column")
    max_col_off = max(s.width_mm for s in sz_off.sections if s.category == "column")
    assert max_col_on >= 650.0
    assert max_col_off < max_col_on
    assert any(i.code == "SCWB_COLUMN_PRE_SIZED" for i in sz_on.validation_issues)


def test_roof_tributary_nscp_slenderness_and_local_scwb_sizing():
    from backend.app.design.rc_design import run_analysis_and_design
    from backend.app.geometry.generator import generate_structural_model
    from backend.app.loads.engine import beam_load_total_force_kn, generate_loads
    from backend.app.models import (
        Column,
        FloorGravityLoad,
        GeometryGenerationOptions,
        GridLine,
        Grids,
        Level,
        ProjectInfo,
        ProjectMaterialProperties,
        ProjectState,
        RoofTrussDesign,
        RoofTrussInput,
        SectionDefinition,
        SizingOptions,
    )
    from backend.app.sizing.engine import auto_size_members
    from backend.app.sizing.validator import validate_member_sizing

    # Asymmetrical 2-bay frame: bay A-B = 4.5 m (short), bay B-C = 12.0 m (long span girder)
    p = ProjectState(
        project_info=ProjectInfo(
            project_id="FIX-3GAPS",
            project_name="Roof Load / Slenderness / Local SCWB",
            location="Manila",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=[
            Level(id="1F", elevation_m=0.0),
            Level(id="2F", elevation_m=4.0),
            Level(id="ROOF", elevation_m=7.2),
        ],
        grids=Grids(
            x_grids=[
                GridLine(label="A", coord_m=0.0),
                GridLine(label="B", coord_m=4.5),
                GridLine(label="C", coord_m=16.5),
            ],
            y_grids=[
                GridLine(label="1", coord_m=0.0),
                GridLine(label="2", coord_m=4.5),
            ],
        ),
        columns=[
            Column(id=f"C-{lv}-{xg}{yg}", grid=f"{xg}-{yg}", floor_level=lv, x_m=xv, y_m=yv, width_mm=400, depth_mm=400)
            for lv in ("1F", "2F")
            for xg, xv in [("A", 0.0), ("B", 4.5), ("C", 16.5)]
            for yg, yv in [("1", 0.0), ("2", 4.5)]
        ],
    )
    p.structural_model = generate_structural_model(
        p,
        options=GeometryGenerationOptions(max_beam_span_m=15.0, roof_framing_style="full_grid"),
    )

    # 1. Fix 1C: Local stack-aware SCWB sizing + Zone 4 multistory primary beam min depth >= 400mm
    sz = auto_size_members(p, options=SizingOptions(seismic_smrf_zone4=True, scwb_aware_column_sizing=True))
    p.member_sizing = sz
    sec_by_id = {s.section_id: s for s in sz.sections}
    asgn_by_mid = {a.member_id: a for a in sz.member_assignments}
    node_by_id = {n.node_id: n for n in p.structural_model.nodes}

    for m in p.structural_model.members:
        if m.member_type in ("primary_beam", "edge_beam", "cantilever_beam"):
            assert sec_by_id[asgn_by_mid[m.member_id].section_id].depth_mm >= 400.0

    cols_grid_a = []
    cols_grid_bc = []
    for m in p.structural_model.members:
        if m.member_type != "column":
            continue
        cx = node_by_id[m.start_node].x_m
        w = sec_by_id[asgn_by_mid[m.member_id].section_id].width_mm
        if abs(cx - 0.0) < 0.2:
            cols_grid_a.append(w)
        else:
            cols_grid_bc.append(w)
    assert min(cols_grid_bc) >= 650.0
    assert max(cols_grid_a) <= 450.0
    assert any(i.code == "SCWB_COLUMN_PRE_SIZED" for i in sz.validation_issues)

    # 2. Fix 1A: Roof framing tributary fallback when no ROOF slabs or trusses exist
    fl_loads = [
        FloorGravityLoad(floor_level="2F", sdl_finish_kpa=1.2, sdl_ceiling_mep_kpa=0.5, sdl_partitions_kpa=1.0, live_load_kpa=2.4, is_roof=False),
        FloorGravityLoad(floor_level="ROOF", sdl_finish_kpa=0.5, sdl_ceiling_mep_kpa=0.35, sdl_partitions_kpa=0.0, live_load_kpa=0.60, is_roof=True, exterior_wall_line_kn_m=0.0, apply_exterior_wall_perimeter=False),
    ]
    lg = generate_loads(p, floor_loads=fl_loads)
    member_by_id = {m.member_id: m for m in p.structural_model.members}
    rf_dl = sum(beam_load_total_force_kn(b, member_by_id[b.member_id].length_m) for b in lg.beam_loads if b.source == "roof_framing_dl")
    rf_lr = sum(beam_load_total_force_kn(b, member_by_id[b.member_id].length_m) for b in lg.beam_loads if b.source == "roof_framing_lr")
    roof_area = 16.5 * 4.5
    assert rf_dl == pytest.approx(0.85 * roof_area, rel=0.02)
    assert rf_lr == pytest.approx(0.60 * roof_area, rel=0.02)

    # Verify fallback is skipped when a transferred RoofTrussDesign covers ROOF
    from backend.app.design.secondary_elements import design_roof_truss
    tr_in = RoofTrussInput(
        truss_id="TR-1",
        span_m=4.5,
        truss_spacing_m=4.5,
        target_floor_level="ROOF",
        transfer_to_roof_beams=True,
    )
    p.load_generation = lg
    tr_des = design_roof_truss(p, tr_in)
    p.analysis_design.roof_truss_inputs = [tr_in]
    p.analysis_design.roof_truss_designs = [tr_des]
    lg_tr = generate_loads(p, floor_loads=fl_loads)
    assert not any(b.source in ("roof_framing_dl", "roof_framing_lr") for b in lg_tr.beam_loads)
    p.analysis_design.roof_truss_inputs = []
    p.analysis_design.roof_truss_designs = []

    # 3. Fix 1B: SMRF width check on edge_beam + NSCP Table 409.3.1.1 slenderness failure on 12m 200x300 beam
    p.load_generation = lg
    edge_sec = SectionDefinition(section_id="EB-SLENDER", label="EB 200x300", category="primary_beam", width_mm=200.0, depth_mm=300.0)
    p.member_sizing.sections.append(edge_sec)
    long_roof_beam = next(m for m in p.structural_model.members if m.floor_level == "ROOF" and m.length_m >= 11.9)
    long_roof_beam.member_type = "edge_beam"
    asgn_by_mid[long_roof_beam.member_id].section_id = "EB-SLENDER"
    val_issues = validate_member_sizing(p)
    assert any(i.code == "SMRF_BEAM_MIN_WIDTH" and "EB-SLENDER" in i.entity_ids for i in val_issues)
    assert any(i.code == "BEAM_UNDER_MIN_DEPTH" and f"M{long_roof_beam.member_id}" in i.entity_ids for i in val_issues)

    ad, _ = run_analysis_and_design(p)
    bd = next(b for b in ad.beam_designs if b.member_id == long_roof_beam.member_id)
    assert bd.status == "FAIL"
    assert any("NSCP Table 409.3.1.1" in note for note in bd.notes)
    assert any(i.code == "BEAM_SLENDERNESS_DEFLECTION" for i in ad.validation_issues)

