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
    client = TestClient(app)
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
    client = TestClient(app)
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
    client = TestClient(app)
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

    viewer = TestClient(app)
    assert viewer.post("/api/auth/login", json={"username": "viewer1", "password": "viewpass"}).status_code == 200

    forged = _minimal_project_dict("SEC-01")
    forged["analysis_design"] = {
        "engineer_approved": True,
        "approved_release_gate": "VERIFIED_RELEASE",
        "approved_by": "forger",
    }
    forged["structural_model"] = {"engineer_approved": True}
    assert viewer.post("/api/projects", json=forged).status_code == 200
    saved = viewer.get("/api/projects/SEC-01").json()
    assert saved["analysis_design"]["engineer_approved"] is False
    assert saved["analysis_design"]["approved_release_gate"] is None
    assert saved["structural_model"]["engineer_approved"] is False

    # Viewer cannot delete project or approve geometry/sizing/loads or update profile
    assert viewer.delete("/api/projects/SEC-01").status_code == 403
    assert viewer.post("/api/projects/SEC-01/geometry/approve").status_code == 403
    assert viewer.post("/api/projects/SEC-01/sizing/approve").status_code == 403
    assert viewer.post("/api/projects/SEC-01/loads/approve").status_code == 403
    assert viewer.put("/api/profile", json={"full_name": "Attacker"}).status_code == 403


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
