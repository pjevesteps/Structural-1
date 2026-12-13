"""Sprint 2 regression tests for Module 02 (P0-7, P1-4, P1-5)."""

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
from backend.app.cad.dwg_converter import detect_dwg_converter
from backend.app.geometry.generator import generate_structural_model
from backend.app.main import app
from backend.app.models import (
    Column,
    GridLine,
    Grids,
    Level,
    OmittedBeamOverride,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
)
from backend.app.pdf_importer import service as pdf_service
from backend.app.pdf_importer.detector import _detect_dark_columns_raster_200dpi_numpy
from backend.app.pdf_importer.schemas import ExtractionOptions, PageInfo


client: TestClient


@pytest.fixture(scope="module", autouse=True)
def _managed_test_client():
    global client
    with TestClient(app) as tc:
        client = tc
        yield


def _make_pdf_bytes(num_pages: int = 1, draw_dark_square: bool = False) -> bytes:
    doc = pymupdf.open()
    for i in range(num_pages):
        page = doc.new_page(width=612, height=792)
        page.insert_text((72, 72), f"FLOOR PLAN SHEET A-{i + 1}", fontsize=14)
        page.draw_line((100, 120), (100, 620), color=(0, 0, 0), width=1.0)
        page.draw_line((350, 120), (350, 620), color=(0, 0, 0), width=1.0)
        page.draw_line((80, 200), (420, 200), color=(0, 0, 0), width=1.0)
        page.draw_line((80, 450), (420, 450), color=(0, 0, 0), width=1.0)
        if draw_dark_square:
            rect = pymupdf.Rect(213, 313, 237, 337)
            page.draw_rect(rect, color=(0, 0, 0), fill=(0, 0, 0))
    data = doc.tobytes()
    doc.close()
    return data


def _create_temp_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pid: str = "SPRINT2-TEST") -> str:
    proj_dir = tmp_path / "projects"
    proj_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(storage, "DATA_DIR", proj_dir)
    payload = {
        "project_info": {
            "project_id": pid,
            "project_name": "Sprint 2 Test Building",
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
# P0-7: DELETE import, ASEO_MAX_IMPORT_PAGES & rollback, OpenCV 200 DPI detector
# ---------------------------------------------------------------------------

def test_delete_import_endpoint_removes_doc_and_404s_second_time(tmp_path, monkeypatch):
    pid = _create_temp_project(tmp_path, monkeypatch, "S2-DEL-01")
    pdf_bytes = _make_pdf_bytes(1)
    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("plan.pdf", pdf_bytes, "application/pdf")},
    )
    assert up.status_code in (200, 201), up.text
    doc_id = up.json()["doc_id"]
    doc_dir = pdf_service._doc_dir(pid, doc_id)
    assert doc_dir.exists()

    delete_resp = client.delete(f"/api/projects/{pid}/pdf-imports/{doc_id}")
    assert delete_resp.status_code == 200, delete_resp.text
    assert delete_resp.json()["deleted"] is True
    assert not doc_dir.exists()

    assert client.delete(f"/api/projects/{pid}/pdf-imports/{doc_id}").status_code == 404
    assert client.get(f"/api/projects/{pid}/pdf-imports/{doc_id}").status_code == 404


def test_max_import_pages_env_enforced_on_upload_and_append_preserves_original(tmp_path, monkeypatch):
    pid = _create_temp_project(tmp_path, monkeypatch, "S2-MAXPG-01")
    monkeypatch.setenv("ASEO_MAX_IMPORT_PAGES", "2")

    too_many = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("big.pdf", _make_pdf_bytes(3), "application/pdf")},
    )
    assert too_many.status_code in (400, 413), too_many.text

    ok = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("one.pdf", _make_pdf_bytes(1), "application/pdf")},
    )
    assert ok.status_code in (200, 201), ok.text
    doc_id = ok.json()["doc_id"]

    bad_append = client.post(
        f"/api/projects/{pid}/pdf-imports?append=true&doc_id={doc_id}",
        files={"file": ("two.pdf", _make_pdf_bytes(2), "application/pdf")},
    )
    assert bad_append.status_code in (400, 413), bad_append.text

    orig_pdf = pdf_service._doc_dir(pid, doc_id) / "original.pdf"
    assert orig_pdf.exists()
    with pymupdf.open(str(orig_pdf)) as check_doc:
        assert check_doc.page_count == 1
    assert not (pdf_service._doc_dir(pid, doc_id) / "original_merged.tmp.pdf").exists()

    state_resp = client.get(f"/api/projects/{pid}/pdf-imports/{doc_id}")
    assert state_resp.status_code == 200
    assert state_resp.json()["page_count"] == 1


def test_cv2_200dpi_dark_column_detection_finds_filled_square(tmp_path):
    pdf_path = tmp_path / "dark_col.pdf"
    pdf_path.write_bytes(_make_pdf_bytes(1, draw_dark_square=True))

    page_w_px = int(round(612 * (150.0 / 72.0)))
    page_h_px = int(round(792 * (150.0 / 72.0)))
    page_info = PageInfo(
        page_number=1,
        width_pt=612.0,
        height_pt=792.0,
        width_px=page_w_px,
        height_px=page_h_px,
        dpi=150,
        classification="vector",
        image_filename="page_001.png",
    )
    opts = ExtractionOptions()

    cols = _detect_dark_columns_raster_200dpi_numpy(
        pdf_path=pdf_path,
        page_info=page_info,
        bounds=(0.0, 0.0, float(page_w_px), float(page_h_px)),
        effective_ppm=100.0,
        text_boxes=[],
        opts=opts,
        title_block_y=float(page_h_px),
        margin_ratio=0.02,
    )
    assert len(cols) >= 1
    expected_x = 225.0 * (150.0 / 72.0)
    expected_y = 325.0 * (150.0 / 72.0)
    assert any(abs(((c["x0"] + c["x1"]) / 2.0) - expected_x) < 15 and abs(((c["y0"] + c["y1"]) / 2.0) - expected_y) < 15 for c in cols)


# ---------------------------------------------------------------------------
# P1-4: Capabilities endpoint, DWG direction check, DXF ATTRIB/SOLID/CIRCLE, Binary DXF
# ---------------------------------------------------------------------------

def test_capabilities_endpoint_returns_dwg_and_max_pages(tmp_path, monkeypatch):
    pid = _create_temp_project(tmp_path, monkeypatch, "S2-CAP-01")
    monkeypatch.setenv("ASEO_MAX_IMPORT_PAGES", "25")
    resp = client.get(f"/api/projects/{pid}/pdf-imports/capabilities")
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert "dwg_import_available" in body
    assert "dwg_converter_backend" in body
    assert "dwg_install_hint" in body
    assert body["max_import_pages"] == 25


def test_dwg_converter_direction_distinguishes_import_and_export(monkeypatch):
    import backend.app.cad.dwg_converter as dwg_mod

    monkeypatch.setattr(dwg_mod, "_find_oda_executable", lambda: None)
    monkeypatch.setattr(dwg_mod, "_find_autocad_core_console", lambda: None)
    monkeypatch.setattr(
        dwg_mod.shutil,
        "which",
        lambda name: "/usr/bin/dxf2dwg" if name == "dxf2dwg" else None,
    )
    exp_info = detect_dwg_converter(direction="export")
    imp_info = detect_dwg_converter(direction="import")
    assert exp_info["available"] is True
    assert exp_info["backend"] == "libredwg"
    assert imp_info["available"] is False

    monkeypatch.setattr(
        dwg_mod.shutil,
        "which",
        lambda name: "/usr/bin/dwg2dxf" if name == "dwg2dxf" else None,
    )
    imp_info_ok = detect_dwg_converter(direction="import")
    assert imp_info_ok["available"] is True
    assert imp_info_ok["backend"] == "libredwg"


def test_dxf_import_extracts_attrib_bubbles_solid_and_circle_columns(tmp_path, monkeypatch):
    pid = _create_temp_project(tmp_path, monkeypatch, "S2-DXF-01")
    dxf_doc = ezdxf.new("R2010")
    dxf_doc.header["$INSUNITS"] = 4  # mm
    msp = dxf_doc.modelspace()

    msp.add_line((0, -1000), (0, 6000), dxfattribs={"layer": "GRID"})
    msp.add_line((6000, -1000), (6000, 6000), dxfattribs={"layer": "GRID"})
    msp.add_line((-1000, 0), (7000, 0), dxfattribs={"layer": "GRID"})
    msp.add_line((-1000, 5000), (7000, 5000), dxfattribs={"layer": "GRID"})

    blk = dxf_doc.blocks.new(name="GRID_BUBBLE")
    blk.add_circle((0, 0), radius=250)
    blk.add_attdef("TAG", insert=(0, 0))

    for tag, pt in [("A", (0, 6300)), ("B", (6000, 6300)), ("1", (-1300, 0)), ("2", (-1300, 5000))]:
        ins = msp.add_blockref("GRID_BUBBLE", insert=pt, dxfattribs={"layer": "GRID"})
        ins.add_attrib("TAG", tag, insert=pt, dxfattribs={"layer": "GRID"})

    msp.add_solid(
        [(-200, -200), (200, -200), (-200, 200), (200, 200)],
        dxfattribs={"layer": "S-COLS"},
    )
    msp.add_circle((6000, 5000), radius=250, dxfattribs={"layer": "S-COLS"})

    buf = io.StringIO()
    dxf_doc.write(buf)
    dxf_bytes = buf.getvalue().encode("utf-8")

    resp = client.post(
        f"/api/projects/{pid}/pdf-imports/upload-cad",
        files={"file": ("framing.dxf", dxf_bytes, "application/dxf")},
    )
    assert resp.status_code in (200, 201), resp.text
    data = resp.json()

    grid_labels = {g["label"] for g in data["grid_candidates"]}
    assert {"A", "B", "1", "2"}.issubset(grid_labels), f"Got grid labels: {grid_labels}"

    cols = data["column_candidates"]
    assert len(cols) >= 2, f"Expected >=2 columns (SOLID + CIRCLE), got {len(cols)}"
    widths = sorted(round(c["width_mm"]) for c in cols)
    assert any(abs(w - 400) <= 5 for w in widths), f"Missing 400mm SOLID col in {widths}"
    assert any(abs(w - 500) <= 5 for w in widths), f"Missing 500mm CIRCLE col in {widths}"


def test_binary_dxf_update_cad_layers_succeeds_and_preserves_unit(tmp_path, monkeypatch):
    pid = _create_temp_project(tmp_path, monkeypatch, "S2-BINDXF-01")
    dxf_doc = ezdxf.new("R2010")
    dxf_doc.header["$INSUNITS"] = 6  # meters
    msp = dxf_doc.modelspace()
    msp.add_line((0, 0), (0, 6), dxfattribs={"layer": "GRID"})
    msp.add_line((6, 0), (6, 6), dxfattribs={"layer": "GRID"})
    msp.add_line((0, 0), (6, 0), dxfattribs={"layer": "GRID"})
    msp.add_line((0, 6), (6, 6), dxfattribs={"layer": "GRID"})
    msp.add_lwpolyline(
        [(-0.2, -0.2), (0.2, -0.2), (0.2, 0.2), (-0.2, 0.2)],
        close=True,
        dxfattribs={"layer": "S-COLS"},
    )

    bin_path = tmp_path / "plan_bin.dxf"
    dxf_doc.saveas(bin_path, fmt="bin")

    up = client.post(
        f"/api/projects/{pid}/pdf-imports/upload-cad",
        files={"file": ("plan_bin.dxf", bin_path.read_bytes(), "application/dxf")},
    )
    assert up.status_code in (200, 201), up.text
    doc = up.json()
    assert doc["detected_cad_unit"] == "m"

    upd = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc['doc_id']}/cad-layers",
        json={"selected_layers": ["GRID", "S-COLS"]},
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["detected_cad_unit"] == "m"


# ---------------------------------------------------------------------------
# P1-5: Cross-scale Master Grid, dry_run transfer, replace_geometry reset, planted columns
# ---------------------------------------------------------------------------

def test_cross_scale_master_grid_projects_through_meters(tmp_path, monkeypatch):
    pid = _create_temp_project(tmp_path, monkeypatch, "S2-XSCALE-01")
    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("two_scales.pdf", _make_pdf_bytes(2), "application/pdf")},
    )
    assert up.status_code in (200, 201), up.text
    doc_id = up.json()["doc_id"]

    # Page 1 at 50 px/m (1:100), Page 2 at 100 px/m (1:50)
    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/calibrate",
        json={"p1": {"x_px": 100, "y_px": 100}, "p2": {"x_px": 400, "y_px": 100}, "known_distance": 6.0, "unit": "m"},
    ).status_code == 200
    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/confirm-calibration",
    ).status_code == 200
    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/2/calibrate",
        json={"p1": {"x_px": 100, "y_px": 100}, "p2": {"x_px": 700, "y_px": 100}, "known_distance": 6.0, "unit": "m"},
    ).status_code == 200
    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/2/confirm-calibration",
    ).status_code == 200

    reg1 = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/regions",
        json={
            "page_number": 1,
            "name": "GF",
            "region_type": "plan",
            "floor_level": "GF",
            "x_px": 50,
            "y_px": 50,
            "width_px": 700,
            "height_px": 700,
        },
    ).json()["regions"][-1]["region_id"]

    reg2 = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/regions",
        json={
            "page_number": 2,
            "name": "2F",
            "region_type": "plan",
            "floor_level": "2F",
            "x_px": 50,
            "y_px": 50,
            "width_px": 900,
            "height_px": 900,
        },
    ).json()["regions"][-1]["region_id"]

    for label, x_px in [("A", 100.0), ("B", 400.0)]:
        assert client.post(
            f"/api/projects/{pid}/pdf-imports/{doc_id}/elements/manual-grid",
            json={
                "page_number": 1,
                "region_id": reg1,
                "element_type": "grid_x",
                "label": label,
                "p1": {"x_px": x_px, "y_px": 80.0},
                "p2": {"x_px": x_px, "y_px": 600.0},
            },
        ).status_code == 200

    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/elements/manual-grid",
        json={
            "page_number": 1,
            "region_id": reg1,
            "element_type": "grid_y",
            "label": "1",
            "p1": {"x_px": 80.0, "y_px": 200.0},
            "p2": {"x_px": 600.0, "y_px": 200.0},
        },
    ).status_code == 200

    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/master-grid",
        json={"source_region_id": reg1},
    ).status_code == 200

    stamp_resp = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/regions/{reg2}/stamp-master-grid",
        json={"anchor_px": {"x_px": 120.0, "y_px": 200.0}, "clear_existing_grids": True},
    )
    assert stamp_resp.status_code == 200, stamp_resp.text
    stamped = [
        g for g in stamp_resp.json()["grid_candidates"]
        if g["region_id"] == reg2 and g["axis"] == "x"
    ]
    by_label = {g["label"]: g for g in stamped}
    assert "A" in by_label and "B" in by_label
    dx_px = abs(by_label["B"]["x1_px"] - by_label["A"]["x1_px"])
    assert abs(dx_px - 600.0) < 2.0, f"Expected 600 px spacing on 2x scale page, got {dx_px}"


def test_transfer_dry_run_and_replace_geometry_resets_stale_omitted_beams(tmp_path, monkeypatch):
    pid = _create_temp_project(tmp_path, monkeypatch, "S2-DRYRUN-01")
    proj = storage.load_project(pid)
    stale_override = OmittedBeamOverride(
        floor_level="2F",
        start_xyz_m=[0.0, 3.2, 0.0],
        end_xyz_m=[6.0, 3.2, 0.0],
    )
    proj.structural_model.omitted_beams = [stale_override]
    storage.save_project(proj)

    up = client.post(
        f"/api/projects/{pid}/pdf-imports",
        files={"file": ("dry.pdf", _make_pdf_bytes(1), "application/pdf")},
    )
    doc_id = up.json()["doc_id"]

    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/calibrate",
        json={"p1": {"x_px": 100, "y_px": 100}, "p2": {"x_px": 400, "y_px": 100}, "known_distance": 6.0, "unit": "m"},
    ).status_code == 200
    assert client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/pages/1/confirm-calibration",
    ).status_code == 200
    for axis, label, p1, p2 in [
        ("grid_x", "A", {"x_px": 100, "y_px": 100}, {"x_px": 100, "y_px": 400}),
        ("grid_x", "B", {"x_px": 400, "y_px": 100}, {"x_px": 400, "y_px": 400}),
        ("grid_y", "1", {"x_px": 100, "y_px": 100}, {"x_px": 400, "y_px": 100}),
        ("grid_y", "2", {"x_px": 100, "y_px": 400}, {"x_px": 400, "y_px": 400}),
    ]:
        client.post(
            f"/api/projects/{pid}/pdf-imports/{doc_id}/elements/manual-grid",
            json={"page_number": 1, "element_type": axis, "label": label, "p1": p1, "p2": p2},
        )
    client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/candidates/columns",
        json={"page_number": 1, "x_px": 100, "y_px": 100, "grid": "A-1", "width_mm": 400, "depth_mm": 400, "status": "approved"},
    )
    client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/candidates/beams",
        json={"page_number": 1, "x1_px": 100, "y1_px": 100, "x2_px": 400, "y2_px": 400, "member_type": "primary_beam", "status": "approved"},
    )
    client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/chb-walls",
        json={
            "page_number": 1,
            "start_px": {"x_px": 100, "y_px": 100},
            "end_px": {"x_px": 400, "y_px": 100},
            "thickness_mm": 150,
            "height_m": 2.8,
            "plastered": True,
            "label": "150mm CHB",
        },
    )

    dry = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/transfer",
        json={"page_number": 1, "merge_mode": "replace_geometry", "dry_run": True},
    )
    assert dry.status_code == 200, dry.text
    dry_body = dry.json()
    assert dry_body["dry_run"] is True
    assert dry_body["diff_summary"] is not None
    assert dry_body["diff_summary"]["columns"]["after"] >= 1
    assert len(storage.load_project(pid).structural_model.omitted_beams) == 1

    real = client.post(
        f"/api/projects/{pid}/pdf-imports/{doc_id}/transfer",
        json={"page_number": 1, "merge_mode": "replace_geometry", "dry_run": False},
    )
    assert real.status_code == 200, real.text
    real_body = real.json()
    assert real_body["dry_run"] is False
    assert storage.load_project(pid).structural_model.omitted_beams == []
    last_rec = real_body["document"]["transfers"][-1]
    assert last_rec["beams_count"] >= 1
    assert last_rec["chb_walls_count"] >= 1


def test_planted_elevated_column_emits_warning_without_floating_support():
    proj = ProjectState(
        project_info=ProjectInfo(
            project_id="S2-PLANTED-01",
            project_name="Planted Column Check",
            location="Baguio City",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=24.0),
        ),
        levels=[
            Level(id="GF", elevation_m=0.0),
            Level(id="2F", elevation_m=3.2),
            Level(id="RF", elevation_m=6.4),
        ],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=5.0)],
        ),
        columns=[
            # Normal grade-supported column spanning GF -> 2F -> RF
            Column(id="C1-GF", grid="A-1", floor_level="GF", x_m=0.0, y_m=0.0, width_mm=400, depth_mm=400),
            Column(id="C1-2F", grid="A-1", floor_level="2F", x_m=0.0, y_m=0.0, width_mm=400, depth_mm=400),
            # Planted column starting at elevated level 2F (no column below at GF)
            Column(id="C2-2F", grid="B-2", floor_level="2F", x_m=6.0, y_m=5.0, width_mm=400, depth_mm=400),
        ],
    )
    geom = generate_structural_model(proj)

    gf_base = [n for n in geom.nodes if n.grid_ref == "A-1" and abs(n.y_m - 0.0) < 1e-3]
    planted_base = [n for n in geom.nodes if n.grid_ref == "B-2" and abs(n.y_m - 3.2) < 1e-3]
    assert len(gf_base) == 1 and gf_base[0].is_support is True
    assert len(planted_base) == 1 and planted_base[0].is_support is False

    planted_warnings = [
        iss for iss in geom.validation_issues
        if iss.code == "PLANTED_COLUMN_AT_ELEVATED_LEVEL" and iss.severity == "warning"
    ]
    assert len(planted_warnings) == 1
