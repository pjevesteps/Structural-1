from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pymupdf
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
