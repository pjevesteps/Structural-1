"""Sprint 3 regression & corpus benchmark tests for Module 02 (P1-1, P1-2, P1-3, P1-7)."""

from __future__ import annotations

import io
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ezdxf
import pymupdf
import pytest
from fastapi.testclient import TestClient

from backend.app import storage
from backend.app.main import app
from backend.app.pdf_importer.detector import (
    detect_openings_and_stairs,
    extract_levels_from_elevation_or_section,
)
from backend.app.pdf_importer.inspector import (
    classify_sheet_type_from_text,
    detect_scale_callout_from_page,
    infer_scale_from_grid_dimensions,
)
from backend.app.pdf_importer.schemas import GridCandidate, PageInfo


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
            "project_name": f"Sprint 3 Test {pid}",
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
# P1-1: Imperial scales, 1:1000, NTS rejection, Fit-to-Paper >8% mismatch guard
# ---------------------------------------------------------------------------

def test_scale_callout_supports_imperial_1_to_1000_and_rejects_nts(tmp_path):
    # 1. Imperial scale 1/4" = 1'-0" -> denom 48
    p_imp = tmp_path / "imperial.pdf"
    doc = pymupdf.open()
    pg = doc.new_page(width=840, height=600)
    pg.insert_text((100, 520), 'GROUND FLOOR PLAN   SCALE: 1/4" = 1\'-0"', fontsize=12)
    doc.save(str(p_imp))
    doc.close()
    pi = PageInfo(
        page_number=1, width_pt=840.0, height_pt=600.0,
        width_px=1750, height_px=1250, dpi=150,
        classification="vector", image_filename="page_001.png",
    )
    res_imp = detect_scale_callout_from_page(p_imp, pi)
    assert res_imp is not None
    denom, ppm, matched = res_imp
    assert denom == 48
    assert ppm > 100.0

    # 2. NTS sheet -> rejected (returns None)
    p_nts = tmp_path / "nts.pdf"
    doc = pymupdf.open()
    pg = doc.new_page(width=840, height=600)
    pg.insert_text((100, 520), "SITE SKETCH  SCALE: NTS", fontsize=12)
    doc.save(str(p_nts))
    doc.close()
    assert detect_scale_callout_from_page(p_nts, pi) is None

    # 3. Metric 1:1000 -> supported
    p_1000 = tmp_path / "s1000.pdf"
    doc = pymupdf.open()
    pg = doc.new_page(width=840, height=600)
    pg.insert_text((100, 520), "MASTER PLAN  SCALE: 1:1000M", fontsize=12)
    doc.save(str(p_1000))
    doc.close()
    res_1000 = detect_scale_callout_from_page(p_1000, pi)
    assert res_1000 is not None and res_1000[0] == 1000


def test_fit_to_paper_dimension_cross_validation_detects_mismatch(tmp_path):
    pdf_path = tmp_path / "fit_to_paper.pdf"
    doc = pymupdf.open()
    pg = doc.new_page(width=840, height=600)
    # Dimension text "6.00" centered between X=200 pt and X=400 pt (bay = 200 pt = 416.67 px at 150 DPI)
    # Implied ppm = 416.67 / 6.0 = 69.44 px/m
    pg.insert_text((290, 120), "6.00", fontsize=11)
    doc.save(str(pdf_path))
    doc.close()

    pi = PageInfo(
        page_number=1, width_pt=840.0, height_pt=600.0,
        width_px=1750, height_px=1250, dpi=150,
        classification="vector", image_filename="page_001.png",
    )
    sx = 1750.0 / 840.0
    g1 = GridCandidate(
        id="g1", page_number=1, axis="x", label="A", source="vector",
        x1_px=200 * sx, y1_px=150, x2_px=200 * sx, y2_px=900, coord_px=200 * sx,
    )
    g2 = GridCandidate(
        id="g2", page_number=1, axis="x", label="B", source="vector",
        x1_px=400 * sx, y1_px=150, x2_px=400 * sx, y2_px=900, coord_px=400 * sx,
    )

    # Matching callout (69.4 px/m) -> verified, no warning
    ok, warn_ok, inferred = infer_scale_from_grid_dimensions(pdf_path, pi, [g1, g2], [], callout_ppm=69.44)
    assert ok is True
    assert warn_ok == ""
    assert inferred is not None and abs(inferred - 69.44) < 1.0

    # Fit-to-Paper distorted callout (100 px/m vs 69.44 px/m = 30.6% error) -> warning!
    ok_bad, warn_bad, _ = infer_scale_from_grid_dimensions(pdf_path, pi, [g1, g2], [], callout_ppm=100.0)
    assert ok_bad is False
    assert "SCALE_MISMATCH_FIT_TO_PAPER" in warn_bad


# ---------------------------------------------------------------------------
# P1-2: Mixed SHX/TrueType grids, mixed-datum elevation, 4-line open stairwell
# ---------------------------------------------------------------------------

def test_mixed_shx_truetype_plan_recovers_dashed_grids(tmp_path, monkeypatch):
    pid = _create_project(tmp_path, monkeypatch, "S3-SHX-01")
    doc = pymupdf.open()
    p1 = doc.new_page(width=840, height=600)
    # TrueType note exists (len(words) > 0), but grid bubbles are omitted/SHX-stroked!
    p1.insert_text((300, 560), "GROUND FLOOR PLAN", fontsize=14)
    p1.insert_text((500, 560), "SCALE: 1:100M", fontsize=11)
    # Draw dashed grid lines as 12 short collinear segments (SHX-style dashed grids)
    for gx in (200, 500):
        for seg_y in range(90, 470, 30):
            p1.draw_line((gx, seg_y), (gx, seg_y + 16), color=(0.3, 0.3, 0.3), width=0.8)
    for gy in (150, 390):
        for seg_x in range(110, 620, 30):
            p1.draw_line((seg_x, gy), (seg_x + 16, gy), color=(0.3, 0.3, 0.3), width=0.8)
    pdf_bytes = doc.tobytes()
    doc.close()

    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("mixed_shx.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 200, up.text
    doc_id = up.json()["doc_id"]

    ext = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract",
        json={"method": "vector", "options": {"require_grid_label": True, "merge_dashed_segments": True}},
    )
    assert ext.status_code == 200, ext.text
    grids = ext.json()["document"]["grid_candidates"]
    assert sum(1 for g in grids if g["axis"] == "x") >= 2
    assert sum(1 for g in grids if g["axis"] == "y") >= 2


def test_mixed_datum_elevation_uses_mm_dims_when_only_gf_has_inline_elev(tmp_path):
    pdf_path = tmp_path / "mixed_elev.pdf"
    doc = pymupdf.open()
    pg = doc.new_page(width=840, height=600)
    # Three floor datum lines: GF has inline +0.00m, 2F and RD have NO inline elevation,
    # with mm dimension strings 3000 and 2800 between them.
    pg.draw_line((100, 450), (700, 450), color=(0, 0, 0), width=1.0)
    pg.insert_text((710, 453), "GROUND FLOOR LINE EL. +0.00m", fontsize=10)
    pg.draw_line((100, 330), (700, 330), color=(0, 0, 0), width=1.0)
    pg.insert_text((710, 333), "SECOND FLOOR LINE", fontsize=10)
    pg.draw_line((100, 220), (700, 220), color=(0, 0, 0), width=1.0)
    pg.insert_text((710, 223), "ROOF DECK LINE", fontsize=10)
    pg.insert_text((65, 390), "3000", fontsize=10)
    pg.insert_text((65, 275), "2800", fontsize=10)
    doc.save(str(pdf_path))
    doc.close()

    pi = PageInfo(
        page_number=1, width_pt=840.0, height_pt=600.0,
        width_px=1750, height_px=1250, dpi=150,
        classification="vector", image_filename="page_001.png",
    )
    lvls, _notes = extract_levels_from_elevation_or_section(pdf_path, tmp_path / "page_001.png", pi)
    elevs = sorted(round(lv.elevation_m, 2) for lv in lvls)
    assert len(elevs) == 3, f"Expected 3 distinct levels, got {elevs}"
    assert elevs == [0.0, 3.0, 5.8], f"Expected [0.0, 3.0, 5.8], got {elevs}"


def test_open_four_line_stairwell_detected_via_ray_cast(tmp_path):
    pdf_path = tmp_path / "open_stair.pdf"
    doc = pymupdf.open()
    pg = doc.new_page(width=840, height=600)
    # 4 separate wall lines (NOT a single closed rect!) enclosing STAIRWELL label
    pg.draw_line((200, 180), (320, 180), color=(0, 0, 0), width=1.0)
    pg.draw_line((200, 300), (320, 300), color=(0, 0, 0), width=1.0)
    pg.draw_line((200, 180), (200, 300), color=(0, 0, 0), width=1.0)
    pg.draw_line((320, 180), (320, 300), color=(0, 0, 0), width=1.0)
    pg.insert_text((230, 245), "STAIRWELL", fontsize=10)
    doc.save(str(pdf_path))
    doc.close()

    pi = PageInfo(
        page_number=1, width_pt=840.0, height_pt=600.0,
        width_px=1750, height_px=1250, dpi=150,
        classification="vector", image_filename="page_001.png",
    )
    openings = detect_openings_and_stairs(pdf_path, pi)
    assert any(op.category == "stairwell" for op in openings)


# ---------------------------------------------------------------------------
# P1-3: Sheet classification precedence & auto elevation PlanRegion
# ---------------------------------------------------------------------------

def test_floor_plan_with_vicinity_inset_classified_as_floor_plan_and_auto_elevation_region(tmp_path, monkeypatch):
    assert classify_sheet_type_from_text("GROUND FLOOR PLAN  VICINITY MAP INSET") == "floor_plan"
    assert classify_sheet_type_from_text("STRUCTURAL FRAMING PLAN  VICINITY") == "structural_plan"
    assert classify_sheet_type_from_text("VICINITY MAP AND LOCATION") == "cover_toc"

    pid = _create_project(tmp_path, monkeypatch, "S3-ELEV-REG")
    doc = pymupdf.open()
    p1 = doc.new_page(width=840, height=600)
    p1.insert_text((300, 560), "FRONT ELEVATION", fontsize=14)
    p1.draw_line((100, 420), (700, 420), color=(0, 0, 0), width=1.0)
    pdf_bytes = doc.tobytes()
    doc.close()

    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("front_elev.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 200, up.text
    body = up.json()
    assert body["pages"][0]["sheet_type"] == "elevation"
    elev_regs = [r for r in body["regions"] if r["region_type"] == "elevation"]
    assert len(elev_regs) == 1


# ---------------------------------------------------------------------------
# P1-7: PDF /Rotate 90/180/270 invariance & nested DXF INSERT + F1 benchmark
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_rotated_pdf_detection_preserves_grid_and_column_recall(tmp_path, monkeypatch, rotation):
    pid = _create_project(tmp_path, monkeypatch, f"S3-ROT-{rotation}")
    doc = pymupdf.open()
    p1 = doc.new_page(width=840, height=600)
    p1.insert_text((280, 565), "GROUND FLOOR PLAN", fontsize=14)
    p1.insert_text((500, 565), "SCALE: 1:100M", fontsize=11)
    for gx, lbl in ((180, "A"), (480, "B")):
        p1.draw_line((gx, 90), (gx, 480), color=(0.3, 0.3, 0.3), width=0.8, dashes="[6 3] 0")
        p1.insert_text((gx - 4, 80), lbl, fontsize=11)
    for gy, lbl in ((160, "1"), (400, "2")):
        p1.draw_line((110, gy), (550, gy), color=(0.3, 0.3, 0.3), width=0.8, dashes="[6 3] 0")
        p1.insert_text((95, gy + 4), lbl, fontsize=11)
    for cx in (180, 480):
        for cy in (160, 400):
            p1.draw_rect(pymupdf.Rect(cx - 7, cy - 7, cx + 7, cy + 7), color=(0, 0, 0), fill=(0.5, 0.5, 0.5))
    p1.set_rotation(rotation)
    pdf_bytes = doc.tobytes()
    doc.close()

    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": (f"rot_{rotation}.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code == 200, up.text
    doc_id = up.json()["doc_id"]

    ext = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract",
        json={"method": "vector", "options": {"detect_grids": True, "detect_columns": True}},
    )
    assert ext.status_code == 200, ext.text
    res = ext.json()
    # F1 >= 0.80 recall on 4 grids and 4 columns across all 4 PDF page rotations
    assert res["grids_detected"] >= 4, f"rot={rotation} got {res['grids_detected']} grids"
    assert res["columns_detected"] >= 4, f"rot={rotation} got {res['columns_detected']} cols"


def test_nested_rotated_dxf_insert_block_columns_f1_benchmark(tmp_path, monkeypatch):
    pid = _create_project(tmp_path, monkeypatch, "S3-DXF-NESTED")
    dxf_doc = ezdxf.new("R2010")
    dxf_doc.header["$INSUNITS"] = 4  # mm
    msp = dxf_doc.modelspace()

    for x in (0, 5000, 10000):
        msp.add_line((x, -1000), (x, 7000), dxfattribs={"layer": "GRID"})
    for y in (0, 6000):
        msp.add_line((-1000, y), (11000, y), dxfattribs={"layer": "GRID"})

    # Column block inserted at 6 intersections with 90-deg rotation on half of them
    col_blk = dxf_doc.blocks.new(name="COL_400")
    col_blk.add_lwpolyline(
        [(-200, -200), (200, -200), (200, 200), (-200, 200)],
        close=True,
        dxfattribs={"layer": "S-COLS"},
    )
    gt_cols = [(x, y) for x in (0, 5000, 10000) for y in (0, 6000)]
    for idx, (cx, cy) in enumerate(gt_cols):
        msp.add_blockref(
            "COL_400",
            insert=(cx, cy),
            dxfattribs={"layer": "S-COLS", "rotation": 90 if idx % 2 else 0},
        )

    buf = io.StringIO()
    dxf_doc.write(buf)
    resp = client.post(
        f"/api/projects/{pid}/pdf-imports/upload-cad",
        files={"file": ("nested_cols.dxf", buf.getvalue().encode("utf-8"), "application/dxf")},
    )
    assert resp.status_code == 200, resp.text
    cols = resp.json()["column_candidates"]
    tp = len(cols)
    precision = tp / max(len(cols), 1)
    recall = min(tp, len(gt_cols)) / len(gt_cols)
    f1 = 2 * precision * recall / max(precision + recall, 1e-6)
    assert f1 >= 0.90, f"Expected F1 >= 0.90 on nested rotated INSERT columns, got {f1:.3f}"
