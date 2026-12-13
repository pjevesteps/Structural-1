"""
Module 02 Sprint 4 regression & feature tests (P2-1, P2-2):
- P2-1: ExtractRequest.resolved_options() dynamic field parity & dead-helper removal
- P2-2: Raster skew estimation (estimate_raster_skew_deg), rotated & circular column
        detection via minAreaRect, automated double-line CHB wall detection (90-220mm),
        and ExtractionResponse.diagnostics telemetry.
"""
from __future__ import annotations

import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import cv2
import numpy as np
import pymupdf
import pytest
from fastapi.testclient import TestClient

from backend.app import storage
from backend.app.main import app
from backend.app.pdf_importer import detector as det_mod
from backend.app.pdf_importer.detector import (
    detect_shaded_hatched_columns,
)
from backend.app.pdf_importer.inspector import estimate_raster_skew_deg
from backend.app.pdf_importer.schemas import (
    ExtractionOptions,
    ExtractRequest,
    PageInfo,
    ReviewStatus,
)

client: TestClient


@pytest.fixture(scope="module", autouse=True)
def _managed_test_client():
    global client
    with TestClient(app) as tc:
        client = tc
        yield


def _create_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pid: str) -> str:
    proj_dir = tmp_path / "projects"
    proj_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(storage, "DATA_DIR", proj_dir)
    payload = {
        "project_info": {
            "project_id": pid,
            "project_name": f"Sprint 4 Test {pid}",
            "location": "Baguio City",
            "design_code": "NSCP 2015",
            "materials": {
                "fc_mpa": 28.0,
                "fy_mpa": 415.0,
                "concrete_density_kn_m3": 24.0,
            },
        },
        "levels": [
            {"id": "GF", "elevation_m": 0.0},
            {"id": "2F", "elevation_m": 3.2},
        ],
        "grids": {"x_grids": [], "y_grids": []},
        "columns": [],
        "beams": [],
    }
    resp = client.post("/api/projects", json=payload)
    assert resp.status_code in (200, 201), resp.text
    return pid


# ---------------------------------------------------------------------------
# P2-1: Dynamic ExtractRequest.resolved_options() & dead-helper cleanup
# ---------------------------------------------------------------------------

def test_extract_request_resolved_options_covers_all_extraction_option_fields():
    for fname in ExtractionOptions.model_fields:
        assert fname in ExtractRequest.model_fields, f"Missing override field {fname} on ExtractRequest"

    req = ExtractRequest(
        detect_chb_walls=True,
        detect_circular_columns=True,
        column_max_aspect_ratio=3.2,
    )
    opts = req.resolved_options()
    assert opts.detect_chb_walls is True
    assert opts.detect_circular_columns is True
    assert opts.column_max_aspect_ratio == 3.2

    assert not hasattr(det_mod, "_deduplicate_boxes")
    assert not hasattr(det_mod, "_assign_grid_ref")


# ---------------------------------------------------------------------------
# P2-2: Raster Auto-Deskew estimation ([-5 deg, +5 deg])
# ---------------------------------------------------------------------------

def test_estimate_raster_skew_deg_detects_tilted_scan(tmp_path):
    w, h = 1000, 800
    canvas = np.full((h, w), 255, dtype=np.uint8)
    for y in range(120, 700, 90):
        cv2.line(canvas, (100, y), (900, y), 0, 2)
    for x in range(140, 880, 120):
        cv2.line(canvas, (x, 100), (x, 700), 0, 2)

    rot_mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), -2.5, 1.0)
    tilted = cv2.warpAffine(canvas, rot_mat, (w, h), borderValue=255)

    tilted_png = tmp_path / "tilted.png"
    clean_png = tmp_path / "clean.png"
    cv2.imwrite(str(tilted_png), tilted)
    cv2.imwrite(str(clean_png), canvas)

    skew_clean = estimate_raster_skew_deg(clean_png)
    skew_tilted = estimate_raster_skew_deg(tilted_png)
    assert abs(skew_clean) < 0.2, f"Expected ~0 deg for clean scan, got {skew_clean}"
    assert 1.8 <= skew_tilted <= 3.2, f"Expected ~2.5 deg skew, got {skew_tilted}"


# ---------------------------------------------------------------------------
# P2-2: Rotated rectangular & solid circular column detection
# ---------------------------------------------------------------------------

def test_rotated_and_circular_columns_detected_via_min_area_rect(tmp_path):
    w, h = 1000, 800
    img = np.full((h, w, 3), 255, dtype=np.uint8)

    # 1) 45-degree rotated 40x40 px mid-gray column at (320, 320)
    cx1, cy1, half = 320, 320, 20
    pts = []
    for dx, dy in [(-half, -half), (half, -half), (half, half), (-half, half)]:
        rx = cx1 + dx * math.cos(math.radians(45)) - dy * math.sin(math.radians(45))
        ry = cy1 + dx * math.sin(math.radians(45)) + dy * math.cos(math.radians(45))
        pts.append([int(round(rx)), int(round(ry))])
    cv2.fillPoly(img, [np.array(pts, dtype=np.int32)], (140, 140, 140))

    # 2) Solid mid-gray circular column (diameter = 44 px) at (600, 320)
    cv2.circle(img, (600, 320), 22, (140, 140, 140), -1)

    png_path = tmp_path / "rot_circ.png"
    cv2.imwrite(str(png_path), img)

    pi = PageInfo(
        page_number=1, width_pt=480.0, height_pt=384.0,
        width_px=w, height_px=h, dpi=150,
        classification="scanned", image_filename="rot_circ.png",
    )
    opts_default = ExtractionOptions(
        detect_grids=False, detect_columns=True, detect_circular_columns=False
    )
    cols_default = detect_shaded_hatched_columns(
        pdf_path=None, png_path=png_path, page_info=pi,
        options=opts_default, pixels_per_meter=100.0, use_vector=False,
    )
    assert len(cols_default) == 1
    assert abs(cols_default[0].x_px - 320) < 6

    opts_circ = ExtractionOptions(
        detect_grids=False, detect_columns=True, detect_circular_columns=True
    )
    cols_circ = detect_shaded_hatched_columns(
        pdf_path=None, png_path=png_path, page_info=pi,
        options=opts_circ, pixels_per_meter=100.0, use_vector=False,
    )
    assert len(cols_circ) == 2
    xs = sorted(round(c.x_px) for c in cols_circ)
    assert abs(xs[0] - 320) < 6 and abs(xs[1] - 600) < 6


# ---------------------------------------------------------------------------
# P2-2: Automated double-line CHB wall detection (90-220 mm) & diagnostics
# ---------------------------------------------------------------------------

def test_detect_chb_walls_vector_and_extraction_diagnostics(tmp_path, monkeypatch):
    pid = _create_project(tmp_path, monkeypatch, "S4-CHB-DIAG")
    doc = pymupdf.open()
    pg = doc.new_page(width=840, height=600)
    # At 150 DPI, 840 pt -> 1750 px (scale = 1750/840 = 2.08333 px/pt).
    # Calibration = 100 px/m => 150 mm CHB wall = 15 px = 7.2 pt apart!
    pg.draw_line((200, 200), (420, 200), color=(0, 0, 0), width=0.8)
    pg.draw_line((200, 207.2), (420, 207.2), color=(0, 0, 0), width=0.8)
    # 200 mm CHB wall (gap = 20 px = 9.6 pt)
    pg.draw_line((500, 150), (500, 350), color=(0, 0, 0), width=0.8)
    pg.draw_line((509.6, 150), (509.6, 350), color=(0, 0, 0), width=0.8)
    # Wide 600 mm gap (NOT a CHB wall -> 60 px = 28.8 pt) that must be ignored
    pg.draw_line((200, 380), (420, 380), color=(0, 0, 0), width=0.8)
    pg.draw_line((200, 408.8), (420, 408.8), color=(0, 0, 0), width=0.8)
    pdf_bytes = doc.tobytes()
    doc.close()

    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("chb_walls.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 200, up.text
    doc_id = up.json()["doc_id"]

    cal = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/calibrate",
        json={"p1": {"x_px": 100.0, "y_px": 100.0}, "p2": {"x_px": 500.0, "y_px": 100.0}, "known_distance": 4.0, "unit": "m"},
    )
    assert cal.status_code == 200, cal.text

    ext = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract",
        json={"method": "vector", "detect_chb_walls": True},
    )
    assert ext.status_code == 200, ext.text
    body = ext.json()
    assert body["chb_walls_detected"] == 2
    assert body["diagnostics"] is not None
    assert body["diagnostics"]["method"] == "vector"
    assert body["diagnostics"]["chb_walls_detected"] == 2

    walls = body["document"]["chb_walls"]
    assert len(walls) == 2
    thicknesses = sorted(w["thickness_mm"] for w in walls)
    assert thicknesses == [150, 200]
    assert all(w["review_status"] == ReviewStatus.PENDING.value for w in walls)
    assert all(w["engineer_approved"] is False for w in walls)
