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
from backend.app.pdf_importer import detector


def _make_sample_project(project_id: str = "ELEV-REGR-01") -> dict:
    return {
        "project_info": {
            "project_id": project_id,
            "project_name": "Elevation Regression Frame",
            "location": "Manila",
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


def _ocr_line(text: str, x0_px: float, y_px: float) -> dict:
    return {
        "text": text,
        "upper": text.upper(),
        "block_upper": text.upper(),
        "x0": x0_px,
        "y0": y_px - 8.0,
        "x1": x0_px + max(len(text) * 10.0, 40.0),
        "y1": y_px + 8.0,
        "cx": x0_px + max(len(text) * 5.0, 20.0),
        "cy": y_px,
    }


def test_mixed_font_shx_triggers_ocr_and_parses_ph_datums(tmp_path, monkeypatch):
    """
    A vector elevation sheet whose title ("FRONT ELEVATION") & scale ("SCALE 1:100M")
    are selectable TrueType text (words >= 3) while floor labels are outlined SHX
    must still trigger the OCR fallback, parse GFL/2ND FLR/3RD FLR/RBL + +-0.00/+3.20,
    and exclude NAT. GRADE LINE.
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pid = "ELEV-OCR-PH"

    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page(width=840, height=594)
    page.insert_text((320, 42), "FRONT ELEVATION", fontsize=14)
    page.insert_text((320, 565), "SCALE 1:100M", fontsize=10)
    # Datum horizontal lines bottom-to-top (in PDF pt)
    datum_ys_pt = [460, 420, 320, 230, 140]
    for y_pt in datum_ys_pt:
        page.draw_line((80, y_pt), (760, y_pt), color=(0, 0, 0), width=0.8)
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    dpi_scale = 150.0 / 72.0
    fake_ocr_rows = [
        _ocr_line("NAT. GRADE LINE -0.40", 90 * dpi_scale, 460 * dpi_scale),
        _ocr_line("GFL \u00b10.00", 90 * dpi_scale, 420 * dpi_scale),
        _ocr_line("2ND FLR +3.20", 90 * dpi_scale, 320 * dpi_scale),
        _ocr_line("3RD FLR +6.20", 90 * dpi_scale, 230 * dpi_scale),
        _ocr_line("RBL +9.20", 90 * dpi_scale, 140 * dpi_scale),
    ]
    monkeypatch.setattr(detector, "_run_optional_ocr_on_crop", lambda *args, **kwargs: list(fake_ocr_rows))

    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("mixed_shx_ph.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]

        ex = client.post(f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["levels_detected"] == 4
        lvls = body["document"]["detected_levels"]
        names = [l["name"].upper() for l in lvls]
        assert not any("GRADE" in n or "NGL" in n for n in names)
        assert [round(l["elevation_m"], 2) for l in lvls] == [0.0, 3.2, 6.2, 9.2]
        assert [l["story_height_m"] for l in lvls] == [None, 3.2, 3.0, 3.0]


def test_decimal_meter_dimension_chain_fallback_without_floor_labels(tmp_path, monkeypatch):
    """
    When datum floor labels are stroked SHX (0 structural labels detected),
    a vertical decimal-meter dimension chain (3.00, 2.80, 2.70) between datum lines
    accumulates upward from 0.00 m while ignoring < 1.50 m curbs/parapets (0.90).
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pid = "ELEV-DIM-CHAIN"

    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page(width=840, height=594)
    page.insert_text((320, 42), "REAR ELEVATION", fontsize=14)
    # 4 structural datum lines + 1 NGL line below + 1 parapet line above
    for y_pt in (465, 430, 330, 235, 145, 115):
        page.draw_line((100, y_pt), (720, y_pt), color=(0, 0, 0), width=0.8)
    page.insert_text((560, 463), "NAT. GRADE LINE", fontsize=9)
    page.insert_text((560, 113), "PARAPET", fontsize=9)
    # Vertical dimension chain along x=115 pt (3.00, 2.80, 2.70) + sub-1.5m 0.90 ignored
    page.insert_text((115, 380), "3.00", fontsize=10, rotate=90)
    page.insert_text((115, 282), "2.80", fontsize=10, rotate=90)
    page.insert_text((115, 190), "2.70", fontsize=10, rotate=90)
    page.insert_text((115, 130), "0.90", fontsize=10, rotate=90)
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("dim_chain.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]

        ex = client.post(f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["levels_detected"] == 4
        lvls = body["document"]["detected_levels"]
        assert [round(l["elevation_m"], 2) for l in lvls] == [0.0, 3.0, 5.8, 8.5]
        assert [l["story_height_m"] for l in lvls] == [None, 3.0, 2.8, 2.7]


def test_scale_callout_fallback_on_shx_elevation_without_calibration(tmp_path, monkeypatch):
    """
    When an uncalibrated elevation sheet has stroked SHX labels and no story-dimension numbers
    but contains a 'SCALE 1:100M' callout, extract_levels falls back to the paper scale
    to derive approximate datum spacing with an explicit verification warning.
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pid = "ELEV-SCALE-FALLBACK"

    # At 1:100, 1.0 m = 10 mm = 28.346457 pt. Place datum lines at 0.0 m, 3.2 m, 6.2 m, 9.2 m.
    pt_per_m = (10.0 / 25.4) * 72.0
    base_y_pt = 460.0
    elevs_m = [0.0, 3.2, 6.2, 9.2]

    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page(width=840, height=594)
    page.insert_text((320, 42), "FRONT ELEVATION", fontsize=14)
    page.insert_text((340, 550), "SCALE 1:100M", fontsize=10)
    for em in elevs_m:
        y_pt = base_y_pt - em * pt_per_m
        page.draw_line((100, y_pt), (720, y_pt), color=(0, 0, 0), width=0.8)
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("shx_scale_1_100.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]

        ex = client.post(f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["levels_detected"] == 4
        lvls = body["document"]["detected_levels"]
        assert lvls[0]["elevation_m"] == 0.0
        assert abs(lvls[1]["elevation_m"] - 3.2) <= 0.1
        assert abs(lvls[2]["elevation_m"] - 6.2) <= 0.1
        assert abs(lvls[3]["elevation_m"] - 9.2) <= 0.1
        assert any("scale callout" in w.lower() for w in body["warnings"])


def test_multi_elevation_auto_split_left_right_and_top_bottom(tmp_path, monkeypatch):
    """
    Multi-elevation sheets split cleanly into distinct Elevation regions for both:
      - Page 1: Left/Right ('LEFT SIDE ELEVATION (WEST)' & 'RIGHT SIDE ELEVATION (EAST)' + bare 'ELEVATION')
      - Page 2: Top/Bottom ('FRONT ELEVATION' & 'REAR ELEVATION')
    And bare sheet title 'ELEVATION' is stripped when specific view titles exist.
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pid = "ELEV-SPLIT-MULTI"

    pdf_doc = pymupdf.open()
    # Page 1: Left/Right side-by-side elevations
    p1 = pdf_doc.new_page(width=1000, height=600)
    p1.insert_text((130, 480), "LEFT SIDE ELEVATION (WEST)", fontsize=14)
    p1.insert_text((630, 480), "RIGHT SIDE ELEVATION (EAST)", fontsize=14)
    p1.insert_text((820, 565), "ELEVATION", fontsize=11)
    for y_pt in (420, 320, 220):
        p1.draw_line((60, y_pt), (450, y_pt), color=(0, 0, 0), width=0.8)
        p1.draw_line((550, y_pt), (940, y_pt), color=(0, 0, 0), width=0.8)

    # Page 2: Top/Bottom stacked elevations
    p2 = pdf_doc.new_page(width=840, height=720)
    p2.insert_text((320, 330), "FRONT ELEVATION", fontsize=14)
    p2.insert_text((320, 620), "REAR ELEVATION", fontsize=14)
    p2.insert_text((680, 690), "ELEVATION", fontsize=11)
    for y_pt in (280, 190, 100):
        p2.draw_line((100, y_pt), (720, y_pt), color=(0, 0, 0), width=0.8)
    for y_pt in (570, 480, 390):
        p2.draw_line((100, y_pt), (720, y_pt), color=(0, 0, 0), width=0.8)

    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("multi_elev_splits.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_state = up.json()

        p1_info = next(p for p in doc_state["pages"] if p["page_number"] == 1)
        p2_info = next(p for p in doc_state["pages"] if p["page_number"] == 2)
        assert p1_info["sheet_title"] == "LEFT SIDE ELEVATION (WEST) / RIGHT SIDE ELEVATION (EAST)"
        assert p1_info["viewport_count"] == 2
        assert p2_info["sheet_title"] == "FRONT ELEVATION / REAR ELEVATION"
        assert p2_info["viewport_count"] == 2

        p1_regs = [r for r in doc_state["regions"] if r["page_number"] == 1]
        p2_regs = [r for r in doc_state["regions"] if r["page_number"] == 2]
        assert len(p1_regs) == 2
        assert all(r["region_type"] == "elevation" for r in p1_regs)
        assert [r["name"] for r in p1_regs] == [
            "LEFT SIDE ELEVATION (WEST)",
            "RIGHT SIDE ELEVATION (EAST)",
        ]
        assert p1_regs[0]["x_px"] + p1_regs[0]["width_px"] <= p1_regs[1]["x_px"] + 2.0

        assert len(p2_regs) == 2
        assert all(r["region_type"] == "elevation" for r in p2_regs)
        assert [r["name"] for r in p2_regs] == ["FRONT ELEVATION", "REAR ELEVATION"]
        assert p2_regs[0]["y_px"] + p2_regs[0]["height_px"] <= p2_regs[1]["y_px"] + 2.0


def test_wide_region_x_column_dedup_and_conflict_flag(tmp_path, monkeypatch):
    """
    If a single wide Elevation region spans two side-by-side elevation views:
      - Identical datums within <= 0.05 m (GF +0.00, ROOF +6.20) deduplicate cleanly to 1 entry.
      - Conflicting datums > 0.05 m (2ND FLOOR +3.20 vs +3.50) are explicitly flagged as a conflict
        warning without silently dropping either elevation.
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pid = "ELEV-WIDE-CONFLICT"

    pdf_doc = pymupdf.open()
    p = pdf_doc.new_page(width=1000, height=560)
    p.insert_text((380, 40), "ELEVATION", fontsize=14)
    for y_pt in (420, 300, 180):
        p.draw_line((60, y_pt), (940, y_pt), color=(0, 0, 0), width=0.8)
    # Left elevation column
    p.insert_text((80, 417), "GROUND FLOOR", fontsize=9)
    p.insert_text((360, 417), "+0.00m", fontsize=9)
    p.insert_text((80, 297), "2ND FLOOR", fontsize=9)
    p.insert_text((360, 297), "+3.20m", fontsize=9)
    p.insert_text((80, 177), "ROOF BEAM", fontsize=9)
    p.insert_text((360, 177), "+6.20m", fontsize=9)
    # Right elevation column (matching GF & ROOF BEAM, conflicting 2ND FLOOR +3.50m)
    p.insert_text((560, 417), "GROUND FLOOR", fontsize=9)
    p.insert_text((840, 417), "+0.00m", fontsize=9)
    p.insert_text((560, 297), "2ND FLOOR", fontsize=9)
    p.insert_text((840, 297), "+3.50m", fontsize=9)
    p.insert_text((560, 177), "ROOF BEAM", fontsize=9)
    p.insert_text((840, 177), "+6.20m", fontsize=9)
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("wide_conflict.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]
        reg_id = up.json()["regions"][0]["region_id"]

        ex = client.post(
            f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels",
            json={"region_id": reg_id},
        )
        assert ex.status_code == 200, ex.text
        body = ex.json()
        lvls = body["document"]["detected_levels"]
        # GF (deduped = 1), 2ND FLOOR (2 conflicting entries preserved), ROOF BEAM (deduped = 1)
        assert len(lvls) == 4
        gf_rows = [l for l in lvls if "GROUND" in l["name"].upper()]
        f2_rows = [l for l in lvls if "2ND" in l["name"].upper()]
        rb_rows = [l for l in lvls if "ROOF BEAM" in l["name"].upper()]
        assert len(gf_rows) == 1
        assert len(rb_rows) == 1
        assert len(f2_rows) == 2
        assert sorted(round(l["elevation_m"], 2) for l in f2_rows) == [3.2, 3.5]
        assert any("conflict" in w.lower() for w in body["warnings"])
        assert not any("Duplicate level label detected" in w for w in body["warnings"])


def test_elevation_region_extraction_on_floor_plan_page_warns_not_fails(tmp_path, monkeypatch):
    """
    An Elevation region manually placed on a floor_plan page must extract levels normally
    while emitting a helpful non-blocking warning referencing dedicated elevation sheets.
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pid = "ELEV-ON-PLAN"

    pdf_doc = pymupdf.open()
    # Page 1: Ground Floor Plan with an inset Elevation box on the right side
    p1 = pdf_doc.new_page(width=1000, height=600)
    p1.insert_text((120, 50), "GROUND FLOOR PLAN", fontsize=14)
    for y_pt in (420, 300, 180):
        p1.draw_line((620, y_pt), (950, y_pt), color=(0, 0, 0), width=0.8)
    p1.insert_text((635, 417), "GROUND FLOOR LINE", fontsize=9)
    p1.insert_text((880, 417), "+0.00m", fontsize=9)
    p1.insert_text((635, 297), "2ND FLOOR LINE", fontsize=9)
    p1.insert_text((880, 297), "+3.20m", fontsize=9)
    p1.insert_text((635, 177), "ROOF BEAM LINE", fontsize=9)
    p1.insert_text((880, 177), "+6.20m", fontsize=9)

    # Page 2: Dedicated Elevation sheet
    p2 = pdf_doc.new_page(width=840, height=594)
    p2.insert_text((320, 42), "FRONT ELEVATION", fontsize=14)
    for y_pt in (420, 300, 180):
        p2.draw_line((100, y_pt), (720, y_pt), color=(0, 0, 0), width=0.8)
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("plan_plus_elev.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_state = up.json()
        doc_id = doc_state["doc_id"]
        p1_info = next(p for p in doc_state["pages"] if p["page_number"] == 1)
        assert p1_info["sheet_type"] == "floor_plan"

        dpi_scale = 150.0 / 72.0
        reg_resp = client.post(
            f"/api/projects/{pid}/pdf-imports/{doc_id}/regions",
            json={
                "page_number": 1,
                "name": "Inset Elevation",
                "region_type": "elevation",
                "x_px": 600 * dpi_scale,
                "y_px": 140 * dpi_scale,
                "width_px": 370 * dpi_scale,
                "height_px": 320 * dpi_scale,
            },
        )
        assert reg_resp.status_code == 200, reg_resp.text
        new_reg_id = reg_resp.json()["regions"][-1]["region_id"]

        ex = client.post(
            f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels",
            json={"region_id": new_reg_id},
        )
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["levels_detected"] == 3
        lvls = [l for l in body["document"]["detected_levels"] if l["region_id"] == new_reg_id]
        assert [round(l["elevation_m"], 2) for l in lvls] == [0.0, 3.2, 6.2]
        assert any("floor_plan" in w and "page(s) 2" in w for w in body["warnings"])


def _draw_stroked_shx_label(
    page: pymupdf.Page,
    x_pt: float,
    y_bottom_pt: float,
    text: str,
    target_h_pt: float = 10.5,
) -> None:
    """Render crisp AutoCAD-style vector stroke paths into `page` (zero selectable PDF text)."""
    canvas = np.zeros((80, max(160, len(text) * 44)), dtype=np.uint8)
    cv2.putText(canvas, text, (8, 58), cv2.FONT_HERSHEY_SIMPLEX, 1.4, 255, 2, cv2.LINE_8)
    ys, xs = np.where(canvas > 0)
    if len(ys) == 0:
        return
    y_min, y_max = int(ys.min()), int(ys.max())
    x_min, x_max = int(xs.min()), int(xs.max())
    px_h = max(float(y_max - y_min + 1), 1.0)
    scale = target_h_pt / px_h
    y_top_pt = y_bottom_pt - target_h_pt
    shape = page.new_shape()
    for r in range(y_min, y_max + 1):
        row = canvas[r, x_min : x_max + 1] > 0
        c = 0
        n = len(row)
        py = y_top_pt + (r - y_min + 0.5) * scale
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                px0 = x_pt + start * scale
                px1 = x_pt + c * scale
                if px1 - px0 < scale * 0.6:
                    px1 = px0 + scale * 0.6
                shape.draw_line(pymupdf.Point(px0, py), pymupdf.Point(px1, py))
            else:
                c += 1
    shape.finish(color=(0.0, 0.0, 0.0), width=max(0.35, scale * 1.15))
    shape.commit()


def test_stroked_shx_labels_decode_and_normalize_gf_offset_over_scale_1_75(tmp_path, monkeypatch):
    """
    Vector-stroked SHX datum callouts (NGL +0.00, GF +0.45, 2F +3.65, 3F +6.85, RB +9.65, APEX +11.25)
    paired with Fit-to-Paper selectable title text ('SCALE 1:75 M') must:
      1) Decode stroked datum callouts directly via the zero-dep strip recognizer (no monkeypatch),
      2) Ignore 'SCALE 1:75 M' Fit-to-Paper scaling distortion (~1.139x),
      3) Exclude NGL & APEX, keep GF / 2F / 3F / RB, and normalize GF +0.45 -> GF = 0.00 m
         yielding [0.0, 3.2, 6.4, 9.2].
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pid = "ELEV-SHX-GF45"

    # Simulated Fit-to-Paper 1:75 plot (~1.139x scale distortion): 1 m real = 33.24 pt (wrong for 1:75 = 37.795 pt/m)
    fit_pt_per_m = 33.24
    base_ngl_y_pt = 500.0
    specs = [
        (0.00, "NGL +0.00"),
        (0.45, "GF +0.45"),
        (3.65, "2F +3.65"),
        (6.85, "3F +6.85"),
        (9.65, "RB +9.65"),
        (11.25, "APEX +11.25"),
    ]

    pdf_doc = pymupdf.open()
    p = pdf_doc.new_page(width=900, height=620)
    p.insert_text((320, 40), "FRONT ELEVATION", fontsize=14)
    p.insert_text((360, 585), "SCALE 1:75 M", fontsize=10)
    sh = p.new_shape()
    for elev_raw, shx_txt in specs:
        y_pt = base_ngl_y_pt - elev_raw * fit_pt_per_m
        sh.draw_line((190.0, y_pt), (720.0, y_pt))
        _draw_stroked_shx_label(p, 55.0, y_pt - 2.0, shx_txt, target_h_pt=9.5)
    sh.finish(color=(0.1, 0.1, 0.1), width=0.8, dashes="[6 4]")
    sh.commit()
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("shx_gf_offset.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]

        ex = client.post(f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["levels_detected"] == 4
        lvls = sorted(body["document"]["detected_levels"], key=lambda l: l["elevation_m"])
        names = [l["name"].upper() for l in lvls]
        assert names == ["GF", "2F", "3F", "RB"]
        assert [round(l["elevation_m"], 2) for l in lvls] == [0.0, 3.2, 6.4, 9.2]
        assert [round(l["story_height_m"], 2) if l["story_height_m"] is not None else None for l in lvls] == [None, 3.2, 3.2, 2.8]
        assert not any("NGL" in n or "APEX" in n for n in names)
        assert any("0.45 m" in w and "NGL-to-GF offset" in w for w in body["warnings"])


def test_ocr_collinearity_gate_corrects_isolated_digit_misread(tmp_path, monkeypatch):
    """
    When OCR misreads one digit on an elevation datum ('2F +8.65' instead of '+3.65'),
    the y_px vs elevation_m linear collinearity gate (<= 0.08 m tolerance) detects the outlier,
    corrects it from the consensus px/m fit, and normalizes GF = 0.00 -> [0.0, 3.2, 6.4, 9.2].
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pid = "ELEV-COLLINEAR-FIX"

    pt_per_m = 32.0
    base_y_pt = 480.0
    elevs_true = [0.45, 3.65, 6.85, 9.65]
    ocr_labels = ["GF +0.45", "2F +8.65", "3F +6.85", "RB +9.65"]  # intentional 3->8 misread on 2F

    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page(width=840, height=594)
    page.insert_text((320, 42), "FRONT ELEVATION", fontsize=14)
    for em in elevs_true:
        y_pt = base_y_pt - em * pt_per_m
        page.draw_line((80, y_pt), (760, y_pt), color=(0, 0, 0), width=0.8)
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    dpi_scale = 150.0 / 72.0
    fake_ocr = [
        _ocr_line(lbl, 90.0 * dpi_scale, (base_y_pt - em * pt_per_m) * dpi_scale)
        for lbl, em in zip(ocr_labels, elevs_true)
    ]
    monkeypatch.setattr(detector, "_run_optional_ocr_on_crop", lambda *args, **kwargs: list(fake_ocr))

    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("collinear_ocr.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]

        ex = client.post(f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["levels_detected"] == 4
        lvls = sorted(body["document"]["detected_levels"], key=lambda l: l["elevation_m"])
        assert [round(l["elevation_m"], 2) for l in lvls] == [0.0, 3.2, 6.4, 9.2]
        assert any("Collinearity check adjusted" in w and "2F" in w for w in body["warnings"])


def test_plural_parenthetical_elevation_heading_splits_cleanly(tmp_path, monkeypatch):
    """
    A combined plural elevation sheet heading like 'FRONT (SOUTH) & REAR (NORTH) ELEVATIONS'
    is classified as 'elevation' and automatically splits into two distinct Elevation regions.
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pid = "ELEV-PLURAL-SPLIT"

    pdf_doc = pymupdf.open()
    p = pdf_doc.new_page(width=1000, height=620)
    # Left elevation geometry + Right elevation geometry separated by blank middle column
    for y_pt in (430, 330, 230, 140):
        p.draw_line((60, y_pt), (430, y_pt), color=(0, 0, 0), width=0.9)
        p.draw_line((570, y_pt), (940, y_pt), color=(0, 0, 0), width=0.9)
    p.draw_rect(pymupdf.Rect(140, 140, 360, 430), color=(0, 0, 0), width=1.0)
    p.draw_rect(pymupdf.Rect(640, 140, 860, 430), color=(0, 0, 0), width=1.0)
    p.insert_text((260, 575), "FRONT (SOUTH) & REAR (NORTH) ELEVATIONS", fontsize=14)
    p.insert_text((440, 595), "SCALE 1:75 M", fontsize=10)
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("plural_elevs.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_state = up.json()
        p_info = doc_state["pages"][0]
        assert p_info["sheet_type"] == "elevation"
        assert "FRONT (SOUTH) & REAR (NORTH) ELEVATIONS" in p_info["sheet_title"]
        assert p_info["viewport_count"] == 2
        regs = [r for r in doc_state["regions"] if r["page_number"] == 1]
        assert len(regs) == 2
        assert all(r["region_type"] == "elevation" for r in regs)
        assert [r["name"] for r in regs] == ["FRONT (SOUTH) ELEVATION", "REAR (NORTH) ELEVATION"]


def test_confirmed_calibration_takes_precedence_over_scale_callout(tmp_path, monkeypatch):
    """
    On a lines-only SHX elevation sheet containing a 'SCALE 1:75 M' callout (78.74 px/m at 150 DPI),
    a user-confirmed ScaleCalibration (e.g. 120 px/m due to custom PDF plot scale) must take
    strict precedence over 'SCALE 1:75 M'.
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pid = "ELEV-CONFIRMED-CAL"

    # At 150 DPI (2.0833 px/pt), choose 120.0 px/m -> 57.6 pt/m (very different from 1:75 = 37.795 pt/m)
    true_pt_per_m = 57.6
    base_y_pt = 500.0
    elevs = [0.0, 3.0, 6.0]

    pdf_doc = pymupdf.open()
    p = pdf_doc.new_page(width=840, height=594)
    p.insert_text((320, 40), "FRONT ELEVATION", fontsize=14)
    p.insert_text((340, 560), "SCALE 1:75 M", fontsize=10)
    for em in elevs:
        y_pt = base_y_pt - em * true_pt_per_m
        p.draw_line((100, y_pt), (720, y_pt), color=(0, 0, 0), width=0.9)
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("confirmed_cal_vs_1_75.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]

        dpi_scale = 150.0 / 72.0
        cal_resp = client.post(
            f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/calibrate",
            json={
                "p1": {"x_px": 100.0, "y_px": base_y_pt * dpi_scale},
                "p2": {"x_px": 100.0, "y_px": (base_y_pt - 3.0 * true_pt_per_m) * dpi_scale},
                "known_distance": 3.0,
                "unit": "m",
                "confirmed": True,
                "notes": "Confirmed vertical story scale",
            },
        )
        assert cal_resp.status_code == 200, cal_resp.text

        ex = client.post(f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["levels_detected"] == 3
        lvls = sorted(body["document"]["detected_levels"], key=lambda l: l["elevation_m"])
        assert [round(l["elevation_m"], 2) for l in lvls] == [0.0, 3.0, 6.0]
        assert not any("scale callout" in w.lower() for w in body["warnings"])


def _build_dual_elevation_a5_shx_pdf(selectable_gf_only: bool = False) -> bytes:
    """
    Build a realistic dual-elevation A-5 sheet ('FRONT (SOUTH) & REAR (NORTH) ELEVATIONS')
    with building facades, window mullions, balcony railings, and pitched roofs intersecting
    the 2F/3F/RB horizontal datum bands, plus stroked SHX datum labels:
    NGL +0.00, GF +0.45, 2F +3.65, 3F +6.85, RB +9.65, APEX +11.25.
    """
    pdf_doc = pymupdf.open()
    p = pdf_doc.new_page(width=1120, height=640)
    p.insert_text((310, 602), "FRONT (SOUTH) & REAR (NORTH) ELEVATIONS", fontsize=14)
    p.insert_text((485, 622), "SCALE 1:75 M", fontsize=10)

    pt_per_m = 36.0
    base_ngl_y = 530.0
    specs = [
        (0.00, "NGL +0.00"),
        (0.45, "GF +0.45"),
        (3.65, "2F +3.65"),
        (6.85, "3F +6.85"),
        (9.65, "RB +9.65"),
        (11.25, "APEX +11.25"),
    ]

    # Draw two side-by-side 3-storey building facades with windows/mullions/rafters intersecting datum strips
    for bx0, bx1 in ((185.0, 445.0), (655.0, 915.0)):
        y_ngl = base_ngl_y
        y_rb = base_ngl_y - 9.65 * pt_per_m
        y_apex = base_ngl_y - 11.25 * pt_per_m
        p.draw_rect(pymupdf.Rect(bx0, y_rb, bx1, y_ngl), color=(0.1, 0.1, 0.1), width=1.1)
        # Pitched roof triangle + overhang fascia near RB/APEX
        mid_x = 0.5 * (bx0 + bx1)
        p.draw_line((bx0 - 14.0, y_rb + 4.0), (mid_x, y_apex), color=(0.1, 0.1, 0.1), width=1.0)
        p.draw_line((mid_x, y_apex), (bx1 + 14.0, y_rb + 4.0), color=(0.1, 0.1, 0.1), width=1.0)
        # Upper-storey window openings & vertical mullions intersecting 2F/3F/RB horizontal bands
        for floor_z in (3.65, 6.85):
            fy = base_ngl_y - floor_z * pt_per_m
            for wx in (bx0 + 28.0, bx0 + 110.0, bx0 + 190.0):
                p.draw_rect(pymupdf.Rect(wx, fy - 42.0, wx + 46.0, fy - 6.0), color=(0.15, 0.15, 0.15), width=0.8)
                p.draw_line((wx + 23.0, fy - 42.0), (wx + 23.0, fy - 6.0), color=(0.15, 0.15, 0.15), width=0.6)
                p.draw_line((wx, fy - 24.0), (wx + 46.0, fy - 24.0), color=(0.15, 0.15, 0.15), width=0.6)
            # Balcony railing balusters right above 2F/3F slab line
            for rx in range(int(bx0 + 18), int(bx1 - 18), 16):
                p.draw_line((float(rx), fy - 18.0), (float(rx), fy), color=(0.2, 0.2, 0.2), width=0.6)

    # Dashed datum lines across both elevations + stroked SHX labels in outer-left and center gutter
    sh = p.new_shape()
    for elev_raw, shx_txt in specs:
        y_pt = base_ngl_y - elev_raw * pt_per_m
        sh.draw_line((150.0, y_pt), (475.0, y_pt))
        sh.draw_line((620.0, y_pt), (950.0, y_pt))
        if selectable_gf_only and shx_txt.startswith("GF"):
            p.insert_text((40.0, y_pt - 3.0), shx_txt, fontsize=9.5)
        else:
            _draw_stroked_shx_label(p, 38.0, y_pt - 2.0, shx_txt, target_h_pt=9.0)
            # Also place center-gutter labels for the right elevation (around x=505/1120 ≈ 45%)
            _draw_stroked_shx_label(p, 505.0, y_pt - 2.0, shx_txt, target_h_pt=9.0)
    sh.finish(color=(0.1, 0.1, 0.1), width=0.8, dashes="[6 4]")
    sh.commit()
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()
    return pdf_bytes


def test_dual_elevation_a5_with_facade_clutter_extracts_all_4_structural_levels(tmp_path, monkeypatch):
    """
    Reproduces A-5 ('FRONT (SOUTH) & REAR (NORTH) ELEVATIONS') with dense building facade clutter
    (windows, mullions, balcony railings, roof rafters) and center-gutter + outer-margin SHX labels.
    Must extract all 4 structural levels (GF, 2F, 3F, RB -> 0.00, 3.20, 6.40, 9.20 m) and exclude NGL/APEX.
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pid = "ELEV-A5-DUAL-CLUTTER"
    pdf_bytes = _build_dual_elevation_a5_shx_pdf(selectable_gf_only=False)

    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("3_Storey_A5_elev.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]

        ex = client.post(f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["levels_detected"] == 4
        lvls = sorted(body["document"]["detected_levels"], key=lambda l: l["elevation_m"])
        names = [l["name"].upper() for l in lvls]
        assert names == ["GF", "2F", "3F", "RB"]
        assert [round(l["elevation_m"], 2) for l in lvls] == [0.0, 3.2, 6.4, 9.2]
        assert [round(l["story_height_m"], 2) if l["story_height_m"] is not None else None for l in lvls] == [
            None,
            3.2,
            3.2,
            2.8,
        ]
        assert any("0.45 m" in w and "NGL-to-GF offset" in w for w in body["warnings"])


def test_pytesseract_partial_gf_only_falls_back_per_datum_and_recovers_all_levels(tmp_path, monkeypatch):
    """
    Simulates Railway Linux production where pytesseract is installed but only decodes GF +0.45
    on one strip and returns empty/noise on 2F/3F/RB. Verifies:
      1) pytesseract receives tight, upscaled, white-padded binary cluster crops and retries --psm 7 -> --psm 6.
      2) Per-cluster/per-datum fallback to the zero-dep recognizer recovers 2F, 3F, and RB cleanly.
      3) Partial selectable-text extraction (GF selectable, 2F/3F/RB SHX) also recovers all 4 levels.
    """
    import sys
    import types

    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    seen_configs: list[str] = []
    seen_shapes: list[tuple[int, ...]] = []
    gf_emitted = {"count": 0}
    orig_prepare = detector._prepare_tesseract_cluster_image
    last_cluster_text = {"val": ""}

    def _spy_prepare(clean_bin, cluster_boxes, dilate_px=0):
        txt, _sc = detector._decode_glyph_strip_row(cluster_boxes, clean_bin)
        last_cluster_text["val"] = txt.upper()
        return orig_prepare(clean_bin, cluster_boxes, dilate_px=dilate_px)

    monkeypatch.setattr(detector, "_prepare_tesseract_cluster_image", _spy_prepare)

    class _FakeOutput:
        DICT = "dict"

    def _fake_image_to_data(img, config="", output_type=None):
        seen_configs.append(str(config))
        seen_shapes.append(tuple(img.shape))
        # Assert white quiet-zone padding (border pixel == 255) on preprocessed cluster crops
        assert int(img[0, 0]) == 255
        if last_cluster_text["val"].startswith("GF") and "--psm 7" in str(config):
            # Decode GF +0.45 via pytesseract, but fail all 2F/3F/RB clusters so fallback must recover them
            gf_emitted["count"] += 1
            return {
                "text": ["GF", "+0.45"],
                "block_num": [1, 1],
                "par_num": [1, 1],
                "line_num": [1, 1],
                "left": [20, 60],
                "top": [20, 20],
                "width": [30, 50],
                "height": [24, 24],
            }
        return {"text": [""], "block_num": [1], "par_num": [1], "line_num": [1], "left": [0], "top": [0], "width": [0], "height": [0]}

    fake_pt = types.ModuleType("pytesseract")
    fake_pt.Output = _FakeOutput
    fake_pt.get_tesseract_version = lambda: "5.3.0"
    fake_pt.image_to_data = _fake_image_to_data
    monkeypatch.setitem(sys.modules, "pytesseract", fake_pt)

    # Case A: All SHX labels with partial pytesseract failure (returns GF only, drops 2F/3F/RB)
    pid_a = "ELEV-A5-TESS-FALLBACK"
    pdf_a = _build_dual_elevation_a5_shx_pdf(selectable_gf_only=False)
    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid_a)).status_code == 200
        up = client.post(
            f"/api/projects/{pid_a}/pdf-imports",
            files={"file": ("a5_tess_fallback.pdf", pdf_a, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]
        ex = client.post(f"/api/projects/{pid_a}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["levels_detected"] == 4
        lvls = sorted(body["document"]["detected_levels"], key=lambda l: l["elevation_m"])
        assert [l["name"].upper() for l in lvls] == ["GF", "2F", "3F", "RB"]
        assert [round(l["elevation_m"], 2) for l in lvls] == [0.0, 3.2, 6.4, 9.2]
        assert any("--psm 7" in cfg for cfg in seen_configs)
        assert any("--psm 6" in cfg for cfg in seen_configs)
        assert all(sh[0] >= 44 for sh in seen_shapes)

    # Case B: Partial selectable PDF text (GF +0.45 selectable, 2F/3F/RB stroked SHX)
    pid_b = "ELEV-A5-PARTIAL-SELECTABLE"
    pdf_b = _build_dual_elevation_a5_shx_pdf(selectable_gf_only=True)
    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid_b)).status_code == 200
        up = client.post(
            f"/api/projects/{pid_b}/pdf-imports",
            files={"file": ("a5_partial_selectable.pdf", pdf_b, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]
        ex = client.post(f"/api/projects/{pid_b}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["levels_detected"] == 4
        lvls = sorted(body["document"]["detected_levels"], key=lambda l: l["elevation_m"])
        assert [l["name"].upper() for l in lvls] == ["GF", "2F", "3F", "RB"]
        assert [round(l["elevation_m"], 2) for l in lvls] == [0.0, 3.2, 6.4, 9.2]


def test_tesseract_misread_sf_on_3f_falls_back_to_zero_dep_and_extracts_all_4_levels(tmp_path, monkeypatch):
    """
    ENG-13 regression: when pytesseract misreads '3F +6.85' as 'SF +6.85 ~ oe' (contains a parseable
    elevation value '+6.85' but invalid non-floor text 'SF'), OCR must NOT treat the 3F datum as
    matched; it must reject the mangled read, fall back to zero-dep SHX recognition, and extract
    all 4 structural levels (GF=0.00, 2F=3.20, 3F=6.40, RB=9.20 m).
    """
    import sys
    import types

    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    orig_prepare = detector._prepare_tesseract_cluster_image
    last_cluster_text = {"val": ""}

    def _spy_prepare(clean_bin, cluster_boxes, dilate_px=0):
        txt, _sc = detector._decode_glyph_strip_row(cluster_boxes, clean_bin)
        last_cluster_text["val"] = txt.upper()
        return orig_prepare(clean_bin, cluster_boxes, dilate_px=dilate_px)

    monkeypatch.setattr(detector, "_prepare_tesseract_cluster_image", _spy_prepare)

    class _FakeOutput:
        DICT = "dict"

    def _fake_image_to_data(img, config="", output_type=None):
        val = last_cluster_text["val"]
        mapping = {
            "NGL": ["NGL", "+0.00"],
            "GF": ["GF", "+0.45"],
            "2F": ["2F", "+3.65"],
            "3F": ["SF", "+6.85", "~", "oe"],  # mangled Tesseract misread on 3F
            "RB": ["RB", "+9.65"],
            "APEX": ["APEX", "+11.25"],
        }
        for prefix, tokens in mapping.items():
            if val.startswith(prefix):
                n = len(tokens)
                return {
                    "text": tokens,
                    "block_num": [1] * n,
                    "par_num": [1] * n,
                    "line_num": [1] * n,
                    "left": [20 + 40 * i for i in range(n)],
                    "top": [20] * n,
                    "width": [30] * n,
                    "height": [24] * n,
                }
        return {"text": [""], "block_num": [1], "par_num": [1], "line_num": [1], "left": [0], "top": [0], "width": [0], "height": [0]}

    fake_pt = types.ModuleType("pytesseract")
    fake_pt.Output = _FakeOutput
    fake_pt.get_tesseract_version = lambda: "5.3.0"
    fake_pt.image_to_data = _fake_image_to_data
    monkeypatch.setitem(sys.modules, "pytesseract", fake_pt)

    pid = "ELEV-ENG13-SF-MISREAD"
    pdf_bytes = _build_dual_elevation_a5_shx_pdf(selectable_gf_only=False)
    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("a5_sf_misread.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]
        ex = client.post(f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["levels_detected"] == 4
        lvls = sorted(body["document"]["detected_levels"], key=lambda l: l["elevation_m"])
        assert [l["name"].upper() for l in lvls] == ["GF", "2F", "3F", "RB"]
        assert [round(l["elevation_m"], 2) for l in lvls] == [0.0, 3.2, 6.4, 9.2]


def test_partial_selectable_gf_and_rb_still_triggers_per_datum_ocr_for_shx_intermediate_floors(tmp_path, monkeypatch):
    """
    NEW-ENG-02 regression: when 2+ labels (GF, RB) are selectable PDF text and intermediate floors
    (2F, 3F) are stroked SHX paths, per-datum OCR fallback must still trigger for every unmatched
    datum cluster (instead of gating on len(all_structural_lines) < 2) and recover all 4 levels.
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page(width=820, height=640)
    page.insert_text((260, 602), "FRONT ELEVATION", fontsize=14)
    page.insert_text((360, 622), "SCALE 1:75 M", fontsize=10)

    pt_per_m = 36.0
    base_ngl_y = 530.0
    specs = [
        (0.00, "NGL +0.00", True),
        (0.45, "GF +0.45", True),
        (3.65, "2F +3.65", False),
        (6.85, "3F +6.85", False),
        (9.65, "RB +9.65", True),
        (11.25, "APEX +11.25", True),
    ]
    sh = page.new_shape()
    for elev_raw, label_txt, is_selectable in specs:
        y_pt = base_ngl_y - elev_raw * pt_per_m
        sh.draw_line((150.0, y_pt), (700.0, y_pt))
        if is_selectable:
            page.insert_text((38.0, y_pt - 3.0), label_txt, fontsize=9.5)
        else:
            _draw_stroked_shx_label(page, 38.0, y_pt - 2.0, label_txt, target_h_pt=9.0)
    sh.finish(color=(0.1, 0.1, 0.1), width=0.8, dashes="[6 4]")
    sh.commit()
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    ocr_calls: list[set[float] | None] = []

    def _spy_ocr(*args, **kwargs):
        ocr_calls.append(kwargs.get("target_coords"))
        # Force deterministic zero-dep path for fast, environment-independent verification
        return detector._recognize_datum_strips_zero_dep(
            args[0],
            args[1],
            args[2],
            args[3],
            kwargs["datum_clusters"],
            target_coords=kwargs.get("target_coords"),
        )

    monkeypatch.setattr(detector, "_run_optional_ocr_on_crop", _spy_ocr)

    pid = "ELEV-NEW-ENG-02-MIXED"
    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("mixed_selectable_shx.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]
        ex = client.post(f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert len(ocr_calls) == 1
        assert ocr_calls[0] is not None and len(ocr_calls[0]) == 2
        assert body["levels_detected"] == 4
        lvls = sorted(body["document"]["detected_levels"], key=lambda l: l["elevation_m"])
        assert [l["name"].upper() for l in lvls] == ["GF", "2F", "3F", "RB"]
        assert [round(l["elevation_m"], 2) for l in lvls] == [0.0, 3.2, 6.4, 9.2]


def test_partial_ocr_unmatched_datum_cap_limits_excessive_ocr_work(tmp_path, monkeypatch):
    """
    NEW-ENG-02 cap test: when selectable labels exist alongside > _MAX_PARTIAL_OCR_UNMATCHED_DATUMS
    unlabeled horizontal lines, per-datum OCR target_coords is capped to _MAX_PARTIAL_OCR_UNMATCHED_DATUMS.
    """
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    pdf_doc = pymupdf.open()
    page = pdf_doc.new_page(width=820, height=700)
    page.insert_text((260, 670), "FRONT ELEVATION", fontsize=14)
    page.insert_text((38.0, 600.0), "GF +0.00", fontsize=9.5)
    page.insert_text((38.0, 80.0), "RB +30.00", fontsize=9.5)

    sh = page.new_shape()
    sh.draw_line((150.0, 604.0), (700.0, 604.0))
    sh.draw_line((150.0, 84.0), (700.0, 84.0))
    # Add 18 unlabeled horizontal lines between GF and RB
    for idx in range(18):
        y_pt = 115.0 + idx * 25.0
        sh.draw_line((150.0, y_pt), (700.0, y_pt))
    sh.finish(color=(0.1, 0.1, 0.1), width=0.8)
    sh.commit()
    pdf_bytes = pdf_doc.tobytes()
    pdf_doc.close()

    captured_targets: list[set[float] | None] = []

    def _stub_ocr(*args, **kwargs):
        captured_targets.append(kwargs.get("target_coords"))
        return []

    monkeypatch.setattr(detector, "_run_optional_ocr_on_crop", _stub_ocr)

    pid = "ELEV-NEW-ENG-02-CAP"
    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("many_unmatched_lines.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]
        ex = client.post(f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        assert len(captured_targets) == 1
        assert captured_targets[0] is not None
        assert len(captured_targets[0]) == detector._MAX_PARTIAL_OCR_UNMATCHED_DATUMS


def test_scaled_datum_match_tolerance_prevents_tight_datum_masking(tmp_path, monkeypatch):
    """
    NEW-ENG-03 regression: tightly spaced datums (<30 px apart) must clamp unmatched-datum
    tolerance to 0.45 * min_adj_spacing so a matched datum never masks an adjacent unmatched datum.
    """
    import sys
    import types

    # Direct unit check of _datum_match_tolerance
    assert detector._datum_match_tolerance(100.0, [100.0, 120.0, 300.0], y_match_tol=40.0) == pytest.approx(9.0)
    assert detector._datum_match_tolerance(300.0, [100.0, 120.0, 300.0], y_match_tol=40.0) == pytest.approx(30.0)
    assert detector._datum_match_tolerance(300.0, [100.0, 120.0, 300.0], y_match_tol=22.0) == pytest.approx(22.0)

    # Integration check inside _run_optional_ocr_on_crop: datums at y=100 and y=122 (22 px apart -> tol=9.9 px).
    # External OCR returns only a label at cy=102 (20 px from y=122: < 30 px hardcoded, > 9.9 px scaled).
    # Zero-dep fallback MUST still be invoked for target_coords={122.0}.
    pdf_path = tmp_path / "dummy.pdf"
    png_path = tmp_path / "dummy.png"
    img = np.full((260, 420, 3), 255, dtype=np.uint8)
    cv2.imwrite(str(png_path), img)
    page_info = detector.PageInfo(
        page_number=1,
        width_pt=201.6,
        height_pt=124.8,
        width_px=420,
        height_px=260,
        dpi=150,
        classification="vector",
        image_filename="dummy.png",
        skew_deg=0.0,
    )
    datum_clusters = [
        {"coord": 100.0, "span": 300.0, "covered": 280.0},
        {"coord": 122.0, "span": 300.0, "covered": 280.0},
    ]

    class _FakeRapidOCR:
        def __call__(self, crop_img):
            # Only return a detection near y=100 (cy=102), leaving y=122 unmatched
            return [([[10.0, 4.0], [80.0, 4.0], [80.0, 16.0], [10.0, 16.0]], "GF +0.45", 0.92)], None

    fake_rapid = types.ModuleType("rapidocr_onnxruntime")
    fake_rapid.RapidOCR = _FakeRapidOCR
    monkeypatch.setitem(sys.modules, "rapidocr_onnxruntime", fake_rapid)

    # Force strip y0 so that y_local=10 maps to cy=102 on the y=100 strip only
    monkeypatch.setattr(
        detector,
        "_build_datum_strip_specs",
        lambda pi, b, dcs, target_coords=None: [(20.0, 97.0, 380.0, 108.0, 100.0)],
    )

    zero_dep_targets: list[set[float] | None] = []

    def _fake_zero_dep(*args, **kwargs):
        zero_dep_targets.append(kwargs.get("target_coords"))
        return [
            {
                "text": "NGL +0.00",
                "upper": "NGL +0.00",
                "block_upper": "NGL +0.00",
                "x0": 25.0,
                "y0": 116.0,
                "x1": 95.0,
                "y1": 124.0,
                "cx": 60.0,
                "cy": 120.0,
                "confidence": 0.85,
                "source": "ocr",
            }
        ]

    monkeypatch.setattr(detector, "_recognize_datum_strips_zero_dep", _fake_zero_dep)

    lines = detector._run_optional_ocr_on_crop(
        pdf_path,
        png_path,
        page_info,
        (20.0, 20.0, 400.0, 240.0),
        datum_clusters=datum_clusters,
        y_match_tol=36.0,
    )
    assert zero_dep_targets == [{122.0}]
    assert {ln["text"] for ln in lines} == {"GF +0.45", "NGL +0.00"}


def test_dedupe_ocr_lines_spatially_suppresses_lower_confidence_conflicting_reads():
    """
    NEW-ENG-04 regression: overlapping horizontal-band reads with conflicting text (e.g. '5F +6.85'
    vs '3F +6.85') must keep the higher-confidence read by IoU or center proximity, while preserving
    distinct non-overlapping detections on the same horizontal datum line.
    """
    # Overlapping bbox (high IoU) with lower-confidence misread appearing BEFORE higher-confidence read
    lines = [
        {
            "text": "5F +6.85",
            "upper": "5F +6.85",
            "x0": 38.0,
            "y0": 570.0,
            "x1": 108.0,
            "y1": 585.0,
            "cx": 73.0,
            "cy": 577.5,
            "confidence": 0.62,
        },
        {
            "text": "3F +6.85",
            "upper": "3F +6.85",
            "x0": 39.0,
            "y0": 570.0,
            "x1": 109.0,
            "y1": 585.0,
            "cx": 74.0,
            "cy": 577.5,
            "confidence": 0.91,
        },
        # Center-proximity conflict (no bbox provided, dx=6 <= 18, dy=3 <= 12)
        {
            "text": "8F +6.85",
            "upper": "8F +6.85",
            "cx": 1110.0,
            "cy": 576.0,
            "confidence": 0.55,
        },
        {
            "text": "3F +6.85",
            "upper": "3F +6.85",
            "cx": 1116.0,
            "cy": 579.0,
            "confidence": 0.89,
        },
        # Distinct non-overlapping elevation token on the same horizontal row must be preserved
        {
            "text": "+6.85",
            "upper": "+6.85",
            "x0": 420.0,
            "y0": 570.0,
            "x1": 465.0,
            "y1": 585.0,
            "cx": 442.5,
            "cy": 577.5,
            "confidence": 0.80,
        },
    ]

    deduped = detector._dedupe_ocr_lines(lines)
    assert len(deduped) == 3
    assert [(d["text"], round(d["cx"], 1)) for d in deduped] == [
        ("3F +6.85", 74.0),
        ("3F +6.85", 1116.0),
        ("+6.85", 442.5),
    ]
def test_floor_sequence_monotonicity_cross_verifies_shx_confusions_and_preserves_genuine_skips(tmp_path, monkeypatch):
    """
    NEW-ENG-01 unit test: non-monotonic OCR floor reads (2F -> 5F -> RB, 2F -> 8F -> RB, 2F -> ZF)
    cross-verify against _recognize_datum_strips_zero_dep() and prefer the monotonic label,
    while preserving a genuinely skipped floor (e.g. 3F -> 5F) when zero-dep agrees.
    """
    page_info = detector.PageInfo(
        page_number=1,
        width_pt=600.0,
        height_pt=400.0,
        width_px=1250,
        height_px=833,
        dpi=150,
        classification="vector",
        image_filename="dummy.png",
        skew_deg=0.0,
    )
    datum_clusters = [
        {"coord": 700.0, "span": 800.0, "covered": 700.0},
        {"coord": 550.0, "span": 800.0, "covered": 700.0},
        {"coord": 400.0, "span": 800.0, "covered": 700.0},
        {"coord": 250.0, "span": 800.0, "covered": 700.0},
    ]
    ocr_lines = [
        {"text": "GF +0.45", "upper": "GF +0.45", "cx": 120.0, "cy": 692.0, "x0": 80.0, "y0": 684.0, "x1": 160.0, "y1": 700.0, "confidence": 0.90},
        {"text": "2F +3.65", "upper": "2F +3.65", "cx": 120.0, "cy": 542.0, "x0": 80.0, "y0": 534.0, "x1": 160.0, "y1": 550.0, "confidence": 0.90},
        {"text": "8F +6.85", "upper": "8F +6.85", "cx": 120.0, "cy": 392.0, "x0": 80.0, "y0": 384.0, "x1": 160.0, "y1": 400.0, "confidence": 0.85},
        {"text": "RB +9.65", "upper": "RB +9.65", "cx": 120.0, "cy": 242.0, "x0": 80.0, "y0": 234.0, "x1": 160.0, "y1": 250.0, "confidence": 0.90},
    ]

    called_targets: list[set[float] | None] = []

    def _fake_zero_dep_3f(*args, **kwargs):
        called_targets.append(kwargs.get("target_coords"))
        return [
            {
                "text": "3F +6.85",
                "upper": "3F +6.85",
                "block_upper": "3F +6.85",
                "cx": 120.0,
                "cy": 392.0,
                "x0": 80.0,
                "y0": 384.0,
                "x1": 160.0,
                "y1": 400.0,
                "confidence": 0.78,
                "source": "ocr",
            }
        ]

    monkeypatch.setattr(detector, "_recognize_datum_strips_zero_dep", _fake_zero_dep_3f)
    verified = detector._cross_verify_ocr_floor_sequence(
        ocr_lines,
        pdf_path=tmp_path / "dummy.pdf",
        png_path=tmp_path / "dummy.png",
        page_info=page_info,
        bounds=(20.0, 20.0, 1200.0, 800.0),
        datum_clusters=datum_clusters,
        y_match_tol=30.0,
    )
    assert len(called_targets) == 1 and called_targets[0] is not None and 400.0 in called_targets[0]
    assert [ln["text"] for ln in verified] == ["GF +0.45", "2F +3.65", "3F +6.85", "RB +9.65"]

    # When zero-dep agrees with the skipped floor (e.g. genuine 5F with no 4F), preserve 5F
    ocr_lines_skip = [
        {"text": "2F +3.65", "upper": "2F +3.65", "cx": 120.0, "cy": 692.0, "x0": 80.0, "y0": 684.0, "x1": 160.0, "y1": 700.0, "confidence": 0.90},
        {"text": "3F +6.85", "upper": "3F +6.85", "cx": 120.0, "cy": 542.0, "x0": 80.0, "y0": 534.0, "x1": 160.0, "y1": 550.0, "confidence": 0.90},
        {"text": "5F +10.05", "upper": "5F +10.05", "cx": 120.0, "cy": 392.0, "x0": 80.0, "y0": 384.0, "x1": 160.0, "y1": 400.0, "confidence": 0.85},
    ]
    monkeypatch.setattr(
        detector,
        "_recognize_datum_strips_zero_dep",
        lambda *a, **kw: [
            {
                "text": "5F +10.05",
                "upper": "5F +10.05",
                "block_upper": "5F +10.05",
                "cx": 120.0,
                "cy": 392.0,
                "x0": 80.0,
                "y0": 384.0,
                "x1": 160.0,
                "y1": 400.0,
                "confidence": 0.80,
                "source": "ocr",
            }
        ],
    )
    verified_skip = detector._cross_verify_ocr_floor_sequence(
        ocr_lines_skip,
        pdf_path=tmp_path / "dummy.pdf",
        png_path=tmp_path / "dummy.png",
        page_info=page_info,
        bounds=(20.0, 20.0, 1200.0, 800.0),
        datum_clusters=datum_clusters,
        y_match_tol=30.0,
    )
    assert [ln["text"] for ln in verified_skip] == ["2F +3.65", "3F +6.85", "5F +10.05"]


def test_extract_floor_ordinal_excludes_basement_and_mezzanine_labels():
    """Cycle 2 fix 1: basement and mezzanine labels must not return positive above-ground ordinals."""
    for label in (
        "1ST BASEMENT",
        "2ND BASEMENT",
        "SUB-BASEMENT 1F",
        "1ST MEZZANINE",
        "2F MEZZANINE",
        "MEZZANINE 2F",
        "2F MEZZ",
        "MZ 2F",
    ):
        assert detector._extract_floor_ordinal(label) is None
    assert detector._extract_floor_ordinal("GF +0.45") == 1
    assert detector._extract_floor_ordinal("2F +3.65") == 2
    assert detector._extract_floor_ordinal("3RD FLOOR") == 3


def test_cross_verify_skips_dead_end_zero_dep_for_isolated_numbered_datum(tmp_path, monkeypatch):
    """Cycle 2 fix 2: isolated 3F/5F/8F with no numbered neighbors must not trigger a dead-end zero-dep render."""
    page_info = detector.PageInfo(
        page_number=1,
        width_pt=600.0,
        height_pt=400.0,
        width_px=1250,
        height_px=833,
        dpi=150,
        classification="vector",
        image_filename="dummy.png",
        skew_deg=0.0,
    )
    datum_clusters = [
        {"coord": 400.0, "span": 800.0, "covered": 700.0},
        {"coord": 250.0, "span": 800.0, "covered": 700.0},
    ]
    ocr_lines = [
        {"text": "5F +6.85", "upper": "5F +6.85", "cx": 120.0, "cy": 392.0, "confidence": 0.85},
        {"text": "RB +9.65", "upper": "RB +9.65", "cx": 120.0, "cy": 242.0, "confidence": 0.90},
    ]

    called = {"count": 0}

    def _fail_if_called(*args, **kwargs):
        called["count"] += 1
        return []

    monkeypatch.setattr(detector, "_recognize_datum_strips_zero_dep", _fail_if_called)
    out = detector._cross_verify_ocr_floor_sequence(
        ocr_lines,
        pdf_path=tmp_path / "dummy.pdf",
        png_path=tmp_path / "dummy.png",
        page_info=page_info,
        bounds=(20.0, 20.0, 1200.0, 800.0),
        datum_clusters=datum_clusters,
        y_match_tol=30.0,
    )
    assert called["count"] == 0
    assert [ln["text"] for ln in out] == ["5F +6.85", "RB +9.65"]


def test_dedupe_ocr_lines_and_iou_handle_explicit_none_bbox_and_confidence():
    """Cycle 2 fix 3: explicit None values for confidence or bbox coordinates must not raise TypeError."""
    a = {"text": "5F +6.85", "upper": "5F +6.85", "x0": None, "y0": None, "x1": None, "y1": None, "cx": 100.0, "cy": 500.0, "confidence": None}
    b = {"text": "3F +6.85", "upper": "3F +6.85", "x0": 60.0, "y0": 492.0, "x1": 140.0, "y1": 508.0, "cx": 102.0, "cy": 501.0, "confidence": 0.90}
    assert detector._ocr_box_iou(a, b) == 0.0
    deduped = detector._dedupe_ocr_lines([a, b])
    assert len(deduped) == 1
    assert deduped[0]["text"] == "3F +6.85"


def test_dedupe_ocr_lines_prefers_valid_datum_label_over_higher_confidence_fragment():
    """Valid datum label must not be suppressed by a higher-confidence numeric fragment in the same box."""
    fragment = {
        "text": "+6.85",
        "upper": "+6.85",
        "x0": 80.0,
        "y0": 492.0,
        "x1": 160.0,
        "y1": 508.0,
        "cx": 120.0,
        "cy": 500.0,
        "confidence": 0.94,
    }
    valid_label = {
        "text": "3F +6.85",
        "upper": "3F +6.85",
        "x0": 78.0,
        "y0": 491.0,
        "x1": 162.0,
        "y1": 509.0,
        "cx": 120.0,
        "cy": 500.0,
        "confidence": 0.89,
    }
    deduped = detector._dedupe_ocr_lines([fragment, valid_label])
    assert len(deduped) == 1
    assert deduped[0]["text"] == "3F +6.85"


def test_tesseract_misread_5f_on_3f_end_to_end_monotonicity_recovers_3f(tmp_path, monkeypatch):
    """
    Windows-safe end-to-end NEW-ENG-01 regression: mocked pytesseract returns syntactically valid
    '5F +6.85' for the 3F strip, exercising extract-levels -> _tesseract_read_cluster ->
    _cross_verify_ocr_floor_sequence -> zero-dep Hershey fallback to recover ['GF', '2F', '3F', 'RB'].
    """
    import sys
    import types

    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "projects")
    orig_prepare = detector._prepare_tesseract_cluster_image
    last_cluster_text = {"val": ""}

    def _spy_prepare(clean_bin, cluster_boxes, dilate_px=0):
        txt, _sc = detector._decode_glyph_strip_row(cluster_boxes, clean_bin)
        last_cluster_text["val"] = txt.upper()
        return orig_prepare(clean_bin, cluster_boxes, dilate_px=dilate_px)

    monkeypatch.setattr(detector, "_prepare_tesseract_cluster_image", _spy_prepare)

    class _FakeOutput:
        DICT = "dict"

    def _fake_image_to_data(img, config="", output_type=None):
        val = last_cluster_text["val"]
        mapping = {
            "NGL": ["NGL", "+0.00"],
            "GF": ["GF", "+0.45"],
            "2F": ["2F", "+3.65"],
            "3F": ["5F", "+6.85"],  # syntactically valid Tesseract 5.3.0 misread on 3F
            "RB": ["RB", "+9.65"],
            "APEX": ["APEX", "+11.25"],
        }
        for prefix, tokens in mapping.items():
            if val.startswith(prefix):
                n = len(tokens)
                return {
                    "text": tokens,
                    "conf": ["91"] * n,
                    "block_num": [1] * n,
                    "par_num": [1] * n,
                    "line_num": [1] * n,
                    "left": [20 + 40 * i for i in range(n)],
                    "top": [20] * n,
                    "width": [30] * n,
                    "height": [24] * n,
                }
        return {"text": [""], "conf": ["-1"], "block_num": [1], "par_num": [1], "line_num": [1], "left": [0], "top": [0], "width": [0], "height": [0]}

    fake_pt = types.ModuleType("pytesseract")
    fake_pt.Output = _FakeOutput
    fake_pt.get_tesseract_version = lambda: "5.3.0"
    fake_pt.image_to_data = _fake_image_to_data
    monkeypatch.setitem(sys.modules, "pytesseract", fake_pt)

    pid = "ELEV-ENG13-5F-MISREAD"
    pdf_bytes = _build_dual_elevation_a5_shx_pdf(selectable_gf_only=False)
    with TestClient(app) as client:
        assert client.post("/api/projects", json=_make_sample_project(pid)).status_code == 200
        up = client.post(
            f"/api/projects/{pid}/pdf-imports",
            files={"file": ("a5_5f_misread.pdf", pdf_bytes, "application/pdf")},
        )
        assert up.status_code == 200, up.text
        doc_id = up.json()["doc_id"]
        ex = client.post(f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/extract-levels")
        assert ex.status_code == 200, ex.text
        body = ex.json()
        assert body["levels_detected"] == 4
        lvls = sorted(body["document"]["detected_levels"], key=lambda l: l["elevation_m"])
        assert [l["name"].upper() for l in lvls] == ["GF", "2F", "3F", "RB"]
        assert [round(l["elevation_m"], 2) for l in lvls] == [0.0, 3.2, 6.4, 9.2]
