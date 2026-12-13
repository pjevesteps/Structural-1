from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2
import ezdxf
import numpy as np
import pymupdf
import pytest
from fastapi.testclient import TestClient

from backend.app import storage
from backend.app.main import app
from backend.app.models import ProjectState
from backend.app.pdf_importer.router import router as pdf_router


def _make_sample_project(project_id: str = "SPRINT1-P2") -> dict:
    return {
        "project_info": {
            "project_id": project_id,
            "project_name": "Sprint 1 Module 02 Verification Frame",
            "location": "Baguio City",
            "design_code": "NSCP 2015",
            "materials": {
                "fc_mpa": 28.0,
                "fy_mpa": 415.0,
                "concrete_density_kn_m3": 24.0,
            },
        },
        "levels": [
            {"id": "BASE", "elevation_m": 0.0},
            {"id": "2F", "elevation_m": 3.5},
        ],
        "grids": {
            "x_grids": [{"label": "1", "coord_m": 0.0}],
            "y_grids": [{"label": "A", "coord_m": 0.0}],
        },
        "columns": [
            {
                "id": "C0",
                "grid": "A-1",
                "x_m": 0.0,
                "y_m": 0.0,
                "width_mm": 400.0,
                "depth_mm": 400.0,
            }
        ],
        "beams": [],
    }


@pytest.fixture()
def isolated_client(tmp_path, monkeypatch):
    projects_dir = tmp_path / "data" / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(storage, "DATA_DIR", projects_dir)
    with TestClient(app) as client:
        yield client, tmp_path / "data"


def _build_vector_plan_pdf(*, rotation: int = 0, include_solid_black_col: bool = False) -> bytes:
    doc = pymupdf.open()
    page = doc.new_page(width=640, height=480)
    x_coords = [("1", 140.0), ("2", 320.0), ("3", 500.0)]
    y_coords = [("A", 350.0), ("B", 170.0)]

    sh = page.new_shape()
    for label, x in x_coords:
        sh.draw_line(pymupdf.Point(x, 85.0), pymupdf.Point(x, 400.0))
        sh.finish(color=(0.2, 0.2, 0.2), width=0.8)
        sh.draw_circle(pymupdf.Point(x, 65.0), 12.0)
        sh.finish(color=(0.2, 0.2, 0.2), width=0.8)
        page.insert_text(pymupdf.Point(x - 3.5, 69.0), label, fontsize=11)

    for label, y in y_coords:
        sh.draw_line(pymupdf.Point(85.0, y), pymupdf.Point(555.0, y))
        sh.finish(color=(0.2, 0.2, 0.2), width=0.8)
        sh.draw_circle(pymupdf.Point(65.0, y), 12.0)
        sh.finish(color=(0.2, 0.2, 0.2), width=0.8)
        page.insert_text(pymupdf.Point(61.5, y + 4.0), label, fontsize=11)

    col_half = 6.0  # 12 pt = 0.40 m at 30 pt/m
    for yi, (_, y) in enumerate(y_coords):
        for xi, (_, x) in enumerate(x_coords):
            rect = pymupdf.Rect(x - col_half, y - col_half, x + col_half, y + col_half)
            sh.draw_rect(rect)
            if include_solid_black_col and xi == 2 and yi == 1:
                sh.finish(color=(0.0, 0.0, 0.0), fill=(0.0, 0.0, 0.0), width=0.6)
            else:
                sh.finish(color=(0.1, 0.1, 0.1), fill=(0.55, 0.55, 0.55), width=0.6)

    if include_solid_black_col:
        # Off-grid pitch-black stove icon (0.50m x 0.50m) that should be rejected in shaded_or_hatched
        # and detected in any_filled.
        sh.draw_rect(pymupdf.Rect(225.0, 250.0, 240.0, 265.0))
        sh.finish(color=(0.0, 0.0, 0.0), fill=(0.0, 0.0, 0.0), width=0.6)

    page.insert_text(pymupdf.Point(40.0, 445.0), "GROUND FLOOR PLAN  SCALE 1:100", fontsize=10)
    sh.commit()
    if rotation:
        page.set_rotation(rotation)
    data = doc.tobytes()
    doc.close()
    return data


# ---------------------------------------------------------------------------
# P0-1: Smart Auto-Scan runs snap_and_clean even before manual calibration confirm
# ---------------------------------------------------------------------------
def test_p0_1_smart_scan_runs_snap_and_clean_on_unconfirmed_calibration(isolated_client):
    client, _ = isolated_client
    pid = "S1-P01"
    assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200

    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("plan.pdf", _build_vector_plan_pdf(), "application/pdf")},
    )
    assert up.status_code == 200, up.text
    doc_id = up.json()["doc_id"]

    res = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/smart-scan",
        json={},
    )
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["snap_and_clean_applied"] is True
    assert len(body["document"]["grid_candidates"]) >= 4
    assert len(body["document"]["column_candidates"]) >= 4


# ---------------------------------------------------------------------------
# P0-2: Transfer invalidates downstream Module 03-06 engineer approvals
# ---------------------------------------------------------------------------
def test_p0_2_transfer_invalidates_downstream_approvals(isolated_client):
    client, _ = isolated_client
    pid = "S1-P02"
    proj_payload = _make_sample_project(pid)
    proj_payload["structural_model"] = {"engineer_approved": True}
    proj_payload["member_sizing"] = {"engineer_approved": True}
    proj_payload["load_generation"] = {"engineer_approved": True}
    proj_payload["analysis_design"] = {
        "engineer_approved": True,
        "approved_at": "2026-01-01T00:00:00Z",
        "approved_by": "Engr. Test",
    }
    assert client.post("/api/projects", json=proj_payload).status_code == 200

    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("plan.pdf", _build_vector_plan_pdf(), "application/pdf")},
    )
    assert up.status_code == 200
    doc_id = up.json()["doc_id"]

    # 1. Manual level + transfer-levels should invalidate downstream approvals
    lvl = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/levels",
        json={"page_number": 1, "name": "3F", "elevation_m": 7.0},
    )
    assert lvl.status_code == 200, lvl.text
    tr_lvl = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/transfer-levels",
        json={},
    )
    assert tr_lvl.status_code == 200, tr_lvl.text
    proj_after_lvl = client.get(f"/api/projects/{pid}").json()
    assert proj_after_lvl["structural_model"]["engineer_approved"] is False
    assert proj_after_lvl["member_sizing"]["engineer_approved"] is False
    assert proj_after_lvl["load_generation"]["engineer_approved"] is False
    assert proj_after_lvl["analysis_design"]["engineer_approved"] is False
    assert proj_after_lvl["analysis_design"]["approved_at"] is None

    # 2. Re-approve downstream, then run geometry transfer -> must invalidate again
    proj_after_lvl["structural_model"]["engineer_approved"] = True
    proj_after_lvl["member_sizing"]["engineer_approved"] = True
    proj_after_lvl["load_generation"]["engineer_approved"] = True
    proj_after_lvl["analysis_design"]["engineer_approved"] = True
    proj_after_lvl["analysis_design"]["approved_at"] = "2026-02-02T00:00:00Z"
    assert client.post("/api/projects", json=proj_after_lvl).status_code == 200

    p1 = up.json()["pages"][0]
    sx = p1["width_px"] / p1["width_pt"]
    sy = p1["height_px"] / p1["height_pt"]
    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/calibrate",
        json={
            "p1": {"x_px": 140.0 * sx, "y_px": 350.0 * sy},
            "p2": {"x_px": 320.0 * sx, "y_px": 350.0 * sy},
            "known_distance": 6.0,
            "unit": "m",
            "confirmed": True,
        },
    ).status_code == 200
    ext = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract",
        json={"method": "auto"},
    )
    assert ext.status_code == 200
    ext_doc = ext.json()["document"]
    all_cids = [g["id"] for g in ext_doc["grid_candidates"]] + [c["id"] for c in ext_doc["column_candidates"]]
    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/candidates/bulk-review",
        json={"candidate_ids": all_cids, "status": "approved"},
    ).status_code == 200
    tr = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/transfer",
        json={"merge_mode": "replace_geometry"},
    )
    assert tr.status_code == 200, tr.text
    proj_after_geo = client.get(f"/api/projects/{pid}").json()
    assert proj_after_geo["structural_model"]["engineer_approved"] is False
    assert proj_after_geo["member_sizing"]["engineer_approved"] is False
    assert proj_after_geo["load_generation"]["engineer_approved"] is False
    assert proj_after_geo["analysis_design"]["engineer_approved"] is False
    assert proj_after_geo["analysis_design"]["approved_at"] is None


# ---------------------------------------------------------------------------
# P0-3: Rotated PDF (/Rotate 90 and /Rotate 270) detection invariance
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("rotation", [90, 270])
def test_p0_3_rotated_pdf_detection_invariance(isolated_client, rotation):
    client, _ = isolated_client
    pid = f"S1-ROT-{rotation}"
    assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200

    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": (f"rot_{rotation}.pdf", _build_vector_plan_pdf(rotation=rotation), "application/pdf")},
    )
    assert up.status_code == 200, up.text
    doc_state = up.json()
    doc_id = doc_state["doc_id"]
    p1 = doc_state["pages"][0]
    # Rotated 90/270 swaps 640x480 -> 480x640
    assert p1["width_pt"] == pytest.approx(480.0, abs=1.0)
    assert p1["height_pt"] == pytest.approx(640.0, abs=1.0)

    sx = p1["width_px"] / p1["width_pt"]
    sy = p1["height_px"] / p1["height_pt"]
    # 180 pt = 6.0 m along the rendered horizontal axis
    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/calibrate",
        json={
            "p1": {"x_px": 100.0 * sx, "y_px": 100.0 * sy},
            "p2": {"x_px": 280.0 * sx, "y_px": 100.0 * sy},
            "known_distance": 6.0,
            "unit": "m",
            "confirmed": True,
        },
    ).status_code == 200

    ex = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract",
        json={"method": "vector"},
    )
    assert ex.status_code == 200, ex.text
    state = ex.json()["document"]
    assert len(state["grid_candidates"]) >= 5
    assert len(state["column_candidates"]) == 6
    # Verify all detected column centers lie within the rendered page bounds
    for col in state["column_candidates"]:
        assert 0.0 < col["x_px"] < p1["width_px"]
        assert 0.0 < col["y_px"] < p1["height_px"]


# ---------------------------------------------------------------------------
# P0-4: column_fill_mode="any_filled", mixed solid-black+gray, scanned solid-black
# ---------------------------------------------------------------------------
def test_p0_4_mixed_solid_black_and_any_filled_modes(isolated_client):
    client, _ = isolated_client
    pid = "S1-P04-MIX"
    assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200

    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("mixed.pdf", _build_vector_plan_pdf(include_solid_black_col=True), "application/pdf")},
    )
    assert up.status_code == 200
    doc_id = up.json()["doc_id"]
    p1 = up.json()["pages"][0]
    sx = p1["width_px"] / p1["width_pt"]
    sy = p1["height_px"] / p1["height_pt"]

    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/calibrate",
        json={
            "p1": {"x_px": 140.0 * sx, "y_px": 350.0 * sy},
            "p2": {"x_px": 320.0 * sx, "y_px": 350.0 * sy},
            "known_distance": 6.0,
            "unit": "m",
            "confirmed": True,
        },
    ).status_code == 200

    # Under shaded_or_hatched: all 6 on-grid columns (5 gray + 1 solid black) detected, off-grid black stove rejected
    ex_shaded = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract",
        json={
            "method": "auto",
            "options": {"column_fill_mode": "shaded_or_hatched", "require_near_grid": False},
        },
    )
    assert ex_shaded.status_code == 200, ex_shaded.text
    assert len(ex_shaded.json()["document"]["column_candidates"]) == 6

    # Under any_filled: off-grid solid black box is also included (7 total)
    ex_any = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract",
        json={
            "method": "auto",
            "options": {"column_fill_mode": "any_filled", "require_near_grid": False},
        },
    )
    assert ex_any.status_code == 200, ex_any.text
    assert len(ex_any.json()["document"]["column_candidates"]) == 7


def test_p0_4_scanned_raster_solid_black_columns(isolated_client):
    client, _ = isolated_client
    pid = "S1-P04-SCAN"
    assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200

    # Pure scanned raster with 2x2 grids and 4 solid-black column squares (no gray columns)
    raster = np.full((600, 800, 3), 255, dtype=np.uint8)
    for gx in (200, 560):
        cv2.line(raster, (gx, 80), (gx, 520), (50, 50, 50), 2)
    for gy in (180, 420):
        cv2.line(raster, (100, gy), (700, gy), (50, 50, 50), 2)
    for gy in (180, 420):
        for gx in (200, 560):
            cv2.rectangle(raster, (gx - 12, gy - 12), (gx + 12, gy + 12), (0, 0, 0), -1)

    ok, png_buf = cv2.imencode(".png", raster)
    assert ok
    doc = pymupdf.open()
    pg = doc.new_page(width=640, height=480)
    pg.insert_image(pg.rect, stream=png_buf.tobytes())
    pdf_bytes = doc.tobytes()
    doc.close()

    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("scanned_black.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 200
    doc_id = up.json()["doc_id"]
    p1 = up.json()["pages"][0]
    sx = p1["width_px"] / 800.0
    sy = p1["height_px"] / 600.0

    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/calibrate",
        json={
            "p1": {"x_px": 200.0 * sx, "y_px": 420.0 * sy},
            "p2": {"x_px": 560.0 * sx, "y_px": 420.0 * sy},
            "known_distance": 6.0,
            "unit": "m",
            "confirmed": True,
        },
    ).status_code == 200

    ex = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract",
        json={"method": "raster", "options": {"column_fill_mode": "any_filled"}},
    )
    assert ex.status_code == 200, ex.text
    assert len(ex.json()["document"]["column_candidates"]) >= 4


# ---------------------------------------------------------------------------
# P0-5: All 15 STAAD .std benchmark models round-trip + warnings/truss/groups
# ---------------------------------------------------------------------------
STAAD_BENCHMARKS = sorted(Path(ROOT / "benchmarks").glob("**/*.std"))
assert len(STAAD_BENCHMARKS) == 15, f"Expected 15 STAAD benchmarks, found {len(STAAD_BENCHMARKS)}"


@pytest.mark.parametrize("std_path", STAAD_BENCHMARKS, ids=[p.stem if p.stem != "model" else p.parents[1].name for p in STAAD_BENCHMARKS])
def test_p0_5_staad_15_benchmarks_roundtrip_and_strict_schema(isolated_client, std_path: Path):
    client, _ = isolated_client
    slug = std_path.stem if std_path.stem != "model" else std_path.parents[1].name
    pid = f"STD-{slug[:18]}"
    assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200

    up = client.post(
        f"/api/projects/{pid}/pdf-imports/upload-staad",
        files={"file": (std_path.name, std_path.read_bytes(), "text/plain")},
    )
    assert up.status_code == 200, f"{slug}: {up.text}"
    doc_state = up.json()
    doc_id = doc_state["doc_id"]
    assert doc_state["source_format"] == "STAAD"

    tr = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/transfer",
        json={"merge_mode": "replace_geometry"},
    )
    assert tr.status_code == 200, f"{slug}: {tr.text}"
    proj_dict = client.get(f"/api/projects/{pid}").json()
    validated = ProjectState.model_validate(proj_dict)
    assert len(validated.structural_model.nodes) >= 4
    assert len(validated.structural_model.members) >= 3

    # Portal 1F (2 elevations) must NOT get a phantom ROOF level auto-added
    if slug == "01_portal_1f":
        level_ids = [lv.id for lv in validated.levels]
        assert "ROOF" not in level_ids


def test_p0_5_staad_warnings_truss_and_joint_groups(isolated_client):
    client, _ = isolated_client
    pid = "S1-STD-WARN"
    assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200

    std_text = """STAAD SPACE
UNIT METER KN
JOINT COORDINATES
1 0 0 0; 2 6 0 0; 3 0 3.5 0; 4 6 3.5 0
MEMBER INCIDENCES
1 1 3; 2 2 4; 3 3 4
ELEMENT INCIDENCES SHELL
10 1 2 4 3
START GROUP DEFINITION
JOINT
_BASE 1 2
MEMBER
_COLS 1 2
END GROUP DEFINITION
MEMBER PROPERTY AMERICAN
1 2 PRIS YD 0.4 ZD 0.4
3 TABLE ST W12X26
MEMBER OFFSET
3 START 0 0.2 0
MEMBER TRUSS
3
SUPPORTS
1 FIXED
2 FIXED BUT MX MY
LOAD 1 LOADTYPE Dead TITLE DL
SELFWEIGHT Y -1
FINISH
"""
    up = client.post(
        f"/api/projects/{pid}/pdf-imports/upload-staad",
        files={"file": ("warn_test.std", std_text.encode("utf-8"), "text/plain")},
    )
    assert up.status_code == 200, up.text
    doc_state = up.json()
    warnings_joined = " | ".join(doc_state["import_warnings"]).lower()
    assert "element" in warnings_joined or "plate" in warnings_joined
    assert "offset" in warnings_joined
    assert "load" in warnings_joined
    assert "table st" in warnings_joined or "steel" in warnings_joined
    assert "fixed but" in warnings_joined
    assert "truss" in warnings_joined

    tr = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_state['doc_id']}/transfer",
        json={"merge_mode": "replace_geometry"},
    )
    assert tr.status_code == 200, tr.text
    proj = ProjectState.model_validate(client.get(f"/api/projects/{pid}").json())
    truss_assigns = [a for a in proj.member_sizing.member_assignments if a.member_id == 3]
    assert len(truss_assigns) == 1
    assert truss_assigns[0].release_start_moment is True
    assert truss_assigns[0].release_end_moment is True


# ---------------------------------------------------------------------------
# P0-6: Security headers, bad DWG/STD rejection, Binary DXF, concurrency
# ---------------------------------------------------------------------------
def test_p0_6_security_headers_binary_dxf_and_concurrency(isolated_client):
    client, data_dir = isolated_client
    pid = "S1-P06"
    assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200

    # 1. Bad DWG header -> 400
    bad_dwg = client.post(
        f"/api/projects/{pid}/pdf-imports/upload-cad",
        files={"file": ("corrupt.dwg", b"NOT_A_DWG_HEADER_12345", "application/octet-stream")},
    )
    assert bad_dwg.status_code == 400

    # 2. Bad STD with NUL byte -> 400
    bad_std = client.post(
        f"/api/projects/{pid}/pdf-imports/upload-staad",
        files={"file": ("corrupt.std", b"STAAD SPACE\x00BINARY", "text/plain")},
    )
    assert bad_std.status_code == 400

    # 3. Binary DXF upload -> 200
    dxf_doc = ezdxf.new("R2010")
    msp = dxf_doc.modelspace()
    msp.add_line((0, 0), (0, 6000), dxfattribs={"layer": "GRID"})
    msp.add_line((6000, 0), (6000, 6000), dxfattribs={"layer": "GRID"})
    msp.add_line((0, 0), (6000, 0), dxfattribs={"layer": "GRID"})
    msp.add_line((0, 6000), (6000, 6000), dxfattribs={"layer": "GRID"})
    with tempfile.NamedTemporaryFile(suffix=".dxf", delete=False) as tf:
        tmp_dxf = Path(tf.name)
    try:
        dxf_doc.saveas(tmp_dxf, fmt="bin")
        bin_bytes = tmp_dxf.read_bytes()
    finally:
        tmp_dxf.unlink(missing_ok=True)
    assert bin_bytes.startswith(b"AutoCAD Binary DXF")

    up_dxf = client.post(
        f"/api/projects/{pid}/pdf-imports/upload-cad",
        files={"file": ("binary_plan.dxf", bin_bytes, "application/dxf")},
    )
    assert up_dxf.status_code == 200, up_dxf.text

    # 4. Page PNG Cache-Control header + concurrent candidate reviews
    up_pdf = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("plan.pdf", _build_vector_plan_pdf(), "application/pdf")},
    )
    assert up_pdf.status_code == 200
    doc_id = up_pdf.json()["doc_id"]

    img_res = client.get(f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/image")
    assert img_res.status_code == 200
    assert img_res.headers.get("cache-control") == "private, no-store"

    # Extract so we have multiple candidates to review concurrently
    ex = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract",
        json={"method": "vector"},
    )
    assert ex.status_code == 200
    cand_ids = [c["id"] for c in ex.json()["document"]["column_candidates"]][:6]
    assert len(cand_ids) >= 4

    from backend.app.pdf_importer import service as pdf_service
    from backend.app.pdf_importer.schemas import CandidateReviewUpdate, ReviewStatus

    def _approve_one(cid: str) -> int:
        pdf_service.update_candidate(
            pid,
            doc_id,
            cid,
            CandidateReviewUpdate(status=ReviewStatus.APPROVED),
        )
        return 200

    with ThreadPoolExecutor(max_workers=4) as pool:
        codes = list(pool.map(_approve_one, cand_ids))
    assert all(c == 200 for c in codes)

    # Verify state.json and audit.jsonl are completely intact & revision incremented
    final_doc = client.get(f"/api/projects/{pid}/pdf-imports/{doc_id}").json()
    assert final_doc["revision"] >= 1 + len(cand_ids)
    approved_ids = {c["id"] for c in final_doc["column_candidates"] if c["status"] == "approved"}
    assert set(cand_ids).issubset(approved_ids)

    aud_res = client.get(f"/api/projects/{pid}/pdf-imports/{doc_id}/audit")
    assert aud_res.status_code == 200
    assert len(aud_res.json()) >= len(cand_ids)


# ---------------------------------------------------------------------------
# P0-9: CHB Walls lifecycle + docs/API.md route parity for all 43 Module 02 routes
# ---------------------------------------------------------------------------
def test_p0_9_chb_walls_lifecycle_and_api_doc_route_parity(isolated_client):
    client, _ = isolated_client
    pid = "S1-P09"
    assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200

    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("plan.pdf", _build_vector_plan_pdf(), "application/pdf")},
    )
    assert up.status_code == 200
    doc_id = up.json()["doc_id"]
    p1 = up.json()["pages"][0]
    sx = p1["width_px"] / p1["width_pt"]
    sy = p1["height_px"] / p1["height_pt"]

    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/calibrate",
        json={
            "p1": {"x_px": 140.0 * sx, "y_px": 350.0 * sy},
            "p2": {"x_px": 320.0 * sx, "y_px": 350.0 * sy},
            "known_distance": 6.0,
            "unit": "m",
            "confirmed": True,
        },
    ).status_code == 200

    # Create CHB wall line
    add_wall = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/chb-walls",
        json={
            "page_number": 1,
            "floor_level": "2F",
            "start_px": {"x_px": 140.0 * sx, "y_px": 350.0 * sy},
            "end_px": {"x_px": 320.0 * sx, "y_px": 350.0 * sy},
            "thickness_mm": 150.0,
            "height_m": 3.0,
            "label": "Exterior CHB Wall",
        },
    )
    assert add_wall.status_code == 200, add_wall.text
    walls = add_wall.json()["chb_walls"]
    assert len(walls) == 1
    wall_id = walls[0]["wall_id"]

    # Delete CHB wall line
    del_wall = client.delete(f"/api/projects/{pid}/pdf-imports/{doc_id}/chb-walls/{wall_id}")
    assert del_wall.status_code == 200, del_wall.text
    assert len(del_wall.json()["chb_walls"]) == 0

    # API doc route parity check for all 43 Module 02 routes (42 router + 1 main.py alias)
    api_doc = (ROOT / "docs" / "API.md").read_text(encoding="utf-8")
    expected_routes: list[tuple[str, str]] = []
    for r in pdf_router.routes:
        methods = sorted(m for m in getattr(r, "methods", set()) if m not in {"HEAD", "OPTIONS"})
        for m in methods:
            expected_routes.append((m, r.path))
    for r in app.routes:
        path = getattr(r, "path", "")
        if path == "/api/projects/{project_id}/pdf-import/upload-cad":
            methods = sorted(m for m in getattr(r, "methods", set()) if m not in {"HEAD", "OPTIONS"})
            for m in methods:
                expected_routes.append((m, path))

    assert len(expected_routes) == 45
    missing = [f"{m} {p}" for m, p in expected_routes if f"`{m} {p}`" not in api_doc]
    assert not missing, f"Module 02 routes missing from docs/API.md: {missing}"
