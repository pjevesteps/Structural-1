"""Regression tests for full-system read-only audit fixes (Batches 1-3)."""
from __future__ import annotations

import math
from pathlib import Path
import sys

import cv2
import ezdxf
import numpy as np
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.design.auto_resolve import AutoResolveRequest, run_auto_resolve
from backend.app.design.foundation_suite import design_combined_footings
from backend.app.design.rc_design import run_analysis_and_design
from backend.app.design.response_spectrum import build_rsa_unit_loads
from backend.app.design.retaining_wall import design_retaining_wall
from backend.app.design.secondary_elements import design_strap_footing
from backend.app.design.smrf_joints import evaluate_smrf_joints
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.main import app
from backend.app.models import (
    AnalyticalNode,
    DesignParameters,
    ProjectState,
    RetainingWallInput,
    SupportReactionEnvelope,
)
from backend.app.pdf_importer.cad_importer import _parse_dxf_document
from backend.app.pdf_importer.detector import detect_raster_elements
from backend.app.pdf_importer.router import _handle_error as _handle_pdf_error
from backend.app.pdf_importer.schemas import ExtractionOptions, PageInfo, PlanRegion, PointPx
from backend.app.sizing.engine import auto_size_members


def _sample_project_state() -> ProjectState:
    import json

    raw = json.loads((ROOT / "backend" / "sample_project.json").read_text(encoding="utf-8"))
    proj = ProjectState.model_validate(raw)
    proj.structural_model = generate_structural_model(proj)
    proj.member_sizing = auto_size_members(proj)
    proj.load_generation = generate_loads(proj)
    return proj


# ---------------------------------------------------------------------------
# Batch 1: Security & API Hygiene
# ---------------------------------------------------------------------------

def test_viewer_blocked_across_all_mutating_api_endpoints(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "rbac_vol"))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "audit-secret-key-0123456789abcdef")
    monkeypatch.setenv("BETA_USERS", "vuser:vpass")
    monkeypatch.delenv("AUTH_ROLES", raising=False)

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        assert client.post("/api/auth/login", json={"username": "vuser", "password": "vpass"}).status_code == 200
        assert client.get("/api/projects").status_code == 200

        for method, url in [
            ("POST", "/api/projects"),
            ("POST", "/api/projects/P1/design/run"),
            ("POST", "/api/projects/P1/design/auto-resolve"),
            ("PATCH", "/api/projects/P1/design/override-member"),
            ("PUT", "/api/projects/P1/design/soil-parameters"),
            ("DELETE", "/api/projects/P1/geometry/members/1"),
            ("POST", "/api/projects/P1/sizing/auto-size"),
            ("POST", "/api/projects/P1/loads/generate"),
        ]:
            res = client.request(method, url, **({"json": {}} if method != "DELETE" else {}))
            assert res.status_code == 403, f"Expected 403 for viewer {method} {url}, got {res.status_code}"


def test_pdf_importer_500_error_does_not_leak_internal_details():
    exc = _handle_pdf_error(RuntimeError("sensitive /internal/secret/path failure"))
    assert exc.status_code == 500
    assert "/internal/secret/path" not in exc.detail


# ---------------------------------------------------------------------------
# Batch 2: Engineering & Solver Fixes
# ---------------------------------------------------------------------------

def test_smrf_joints_excludes_moment_released_beams():
    proj = _sample_project_state()
    ad, _ = run_analysis_and_design(proj)

    # Pick an elevated primary beam connected to a column joint and release its start moment
    node_by_id = {n.node_id: n for n in proj.structural_model.nodes}
    col_nodes = {
        nid
        for m in proj.structural_model.members
        if m.member_type == "column"
        for nid in (m.start_node, m.end_node)
    }
    target_beam = next(
        m
        for m in proj.structural_model.members
        if m.member_type == "primary_beam"
        and m.start_node in col_nodes
        and not node_by_id[m.start_node].is_support
    )
    joint_nid = target_beam.start_node

    before_joints = {j.joint_node_id: j for j in evaluate_smrf_joints(proj, ad.beam_designs, ad.column_designs, ad.params)}
    assert joint_nid in before_joints
    mnb_before = before_joints[joint_nid].sum_mnb_knm

    # Mark start moment release on MemberSectionAssignment (where releases actually live)
    asgn = next(a for a in proj.member_sizing.member_assignments if a.member_id == target_beam.member_id)
    asgn.release_start_moment = True

    after_joints = {j.joint_node_id: j for j in evaluate_smrf_joints(proj, ad.beam_designs, ad.column_designs, ad.params)}
    if joint_nid in after_joints:
        assert after_joints[joint_nid].sum_mnb_knm < mnb_before


def test_rsa_unit_loads_handles_directional_restraint_without_keyerror():
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=3.0, z_m=0.0, floor_level="2F", is_support=False)
    n2 = AnalyticalNode(node_id=2, x_m=4.0, y_m=3.0, z_m=0.0, floor_level="2F", is_support=False)
    node_idx = {1: 0, 2: 1}
    # Node 1 free in X (0) only (restrained in Z=2); Node 2 free in both X (6) and Z (8)
    free_dofs = [0, 1, 3, 4, 5, 6, 7, 8, 9, 10, 11]
    from types import SimpleNamespace
    seismic_summary = SimpleNamespace(
        stories=[SimpleNamespace(floor_level="2F", elevation_m=3.0, weight_kn=500.0)]
    )
    res = build_rsa_unit_loads(free_dofs, [n1, n2], node_idx, seismic_summary)
    assert res is not None
    rhs_x, rhs_z, dofs_x, dofs_z, _ = res
    assert len(dofs_x[0]) == 2
    assert len(dofs_z[0]) == 1
    assert math.isclose(float(np.sum(rhs_x[:, 0])), 1.0, rel_tol=1e-6)
    assert math.isclose(float(np.sum(rhs_z[:, 0])), 1.0, rel_tol=1e-6)


def test_combined_footing_thickens_for_flexure_when_shear_and_bearing_pass():
    proj = _sample_project_state()
    sup_nodes = [n for n in proj.structural_model.nodes if n.is_support]
    assert len(sup_nodes) >= 2
    n1, n2 = sup_nodes[0], sup_nodes[1]
    n1.x_m, n1.z_m = 0.0, 0.0
    n2.x_m, n2.z_m = 40.0, 0.0
    proj.merged_footing_groups = [[n1.node_id, n2.node_id]]

    rxns = [
        SupportReactionEnvelope(
            node_id=n.node_id,
            grid_ref=n.grid_ref,
            floor_level=n.floor_level,
            max_asd_fy_kn=200.0,
            min_asd_fy_kn=150.0,
            max_lrfd_pu_kn=300.0,
            max_lrfd_mux_knm=0.0,
            max_lrfd_muz_knm=0.0,
            max_lrfd_v_kn=0.0,
        )
        for n in (n1, n2)
    ]
    params = DesignParameters(soil_bearing_qa_kpa=300.0)
    res = design_combined_footings(proj, rxns, params)
    assert len(res) == 1
    assert res[0].status == "PASS"
    assert res[0].thickness_mm > 400.0
    assert res[0].bearing_dcr <= 1.0
    assert res[0].one_way_shear_dcr <= 1.0
    assert res[0].punching_shear_dcr <= 1.0


def test_combined_footing_fails_when_flexurally_crushed_or_under_reinforced():
    proj = _sample_project_state()
    sup_nodes = [n for n in proj.structural_model.nodes if n.is_support]
    assert len(sup_nodes) >= 2
    n1, n2 = sup_nodes[0], sup_nodes[1]
    proj.merged_footing_groups = [[n1.node_id, n2.node_id]]

    # Extreme loads to trigger flexural crushing / steel shortfall even at max thickness
    rxns = [
        SupportReactionEnvelope(
            node_id=n1.node_id,
            grid_ref=n1.grid_ref,
            floor_level=n1.floor_level,
            max_asd_fy_kn=12000.0,
            min_asd_fy_kn=8000.0,
            max_lrfd_pu_kn=22000.0,
            max_lrfd_mux_knm=0.0,
            max_lrfd_muz_knm=0.0,
            max_lrfd_v_kn=0.0,
        ),
        SupportReactionEnvelope(
            node_id=n2.node_id,
            grid_ref=n2.grid_ref,
            floor_level=n2.floor_level,
            max_asd_fy_kn=12000.0,
            min_asd_fy_kn=8000.0,
            max_lrfd_pu_kn=22000.0,
            max_lrfd_mux_knm=0.0,
            max_lrfd_muz_knm=0.0,
            max_lrfd_v_kn=0.0,
        ),
    ]
    params = DesignParameters(soil_bearing_qa_kpa=1500.0)
    res = design_combined_footings(proj, rxns, params)
    assert len(res) == 1
    assert res[0].status == "FAIL"


def test_strap_footing_uses_actual_column_width_and_verifies_shear_capacity():
    proj = _sample_project_state()
    ad, _ = run_analysis_and_design(proj)
    proj.analysis_design = ad

    sup_nodes = [n for n in proj.structural_model.nodes if n.is_support]
    n_ext, n_int = sup_nodes[0], sup_nodes[1]

    # Change exterior column section width to 800x800 and verify eccentricity reflects actual column width
    ext_col = next(
        m
        for m in proj.structural_model.members
        if m.member_type == "column" and (m.start_node == n_ext.node_id or m.end_node == n_ext.node_id)
    )
    asgn = next(a for a in proj.member_sizing.member_assignments if a.member_id == ext_col.member_id)
    sec = next(s for s in proj.member_sizing.sections if s.section_id == asgn.section_id)
    sec.width_mm = 300.0
    sec.depth_mm = 300.0
    sf_small = design_strap_footing(proj, n_ext.node_id, n_int.node_id, "SF-S")

    sec.width_mm = 800.0
    sec.depth_mm = 800.0
    sf_large = design_strap_footing(proj, n_ext.node_id, n_int.node_id, "SF-L")
    assert sf_large.eccentricity_m <= sf_small.eccentricity_m

    # Extreme exterior load so clamped 10mm @ 75mm o.c. stirrups cannot meet Vu -> must FAIL
    for r in proj.analysis_design.support_reactions:
        if r.node_id == n_ext.node_id:
            r.max_asd_fy_kn = 2500.0
            r.max_lrfd_pu_kn = 4200.0
    sf_heavy = design_strap_footing(proj, n_ext.node_id, n_int.node_id, "SF-H")
    assert sf_heavy.status == "FAIL"


def test_retaining_wall_groundwater_overturning_centroid_and_submerged_passive():
    proj = _sample_project_state()
    inp_dry = RetainingWallInput(
        wall_id="RW-DRY",
        retained_height_m=3.0,
        stem_thickness_mm=300.0,
        base_width_m=2.4,
        toe_width_m=0.6,
        base_thickness_mm=350.0,
        water_table_height_m=0.0,
    )
    inp_wet = inp_dry.model_copy(update={"wall_id": "RW-WET", "water_table_height_m": 2.0})
    d_dry = design_retaining_wall(proj, inp_dry)
    d_wet = design_retaining_wall(proj, inp_wet)
    # Groundwater must reduce both overturning and sliding factors of safety
    assert d_wet.fs_overturning < d_dry.fs_overturning
    assert d_wet.fs_sliding < d_dry.fs_sliding

    # Analytically verify two-layer dry+submerged centroid (vs buggy h_total/3) and submerged toe passive
    h_stem = inp_wet.retained_height_m
    t_base = inp_wet.base_thickness_mm / 1000.0
    t_stem = inp_wet.stem_thickness_mm / 1000.0
    h_total = h_stem + t_base
    b_base = inp_wet.base_width_m
    b_toe = min(inp_wet.toe_width_m, max(0.0, b_base - t_stem))
    b_heel = max(0.0, b_base - b_toe - t_stem)
    gamma_s = inp_wet.soil_unit_weight_kn_m3
    gamma_w = 9.81
    hw = min(inp_wet.water_table_height_m, h_total)
    gamma_sub = max(6.0, gamma_s - gamma_w)
    gamma_c = proj.member_sizing.material.density_kn_m3
    phi_rad = math.radians(inp_wet.friction_angle_deg)
    ka = (1.0 - math.sin(phi_rad)) / (1.0 + math.sin(phi_rad))
    k0 = 1.0 - math.sin(phi_rad)
    k_lat = k0 if inp_wet.is_restrained_top else ka
    kp = (1.0 + math.sin(phi_rad)) / (1.0 - math.sin(phi_rad))

    h_dry = h_total - hw
    p1 = k_lat * gamma_s * h_dry
    p2 = p1 + k_lat * gamma_sub * hw
    p_soil = 0.5 * p1 * h_dry + 0.5 * (p1 + p2) * hw
    p_water = 0.5 * gamma_w * (hw ** 2)
    p_surch = k_lat * inp_wet.surcharge_kpa * h_total
    m_soil_ot = (
        0.5 * p1 * h_dry * (hw + h_dry / 3.0)
        + p1 * hw * (0.5 * hw)
        + 0.5 * (p2 - p1) * hw * (hw / 3.0)
    )
    m_ot_expected = m_soil_ot + p_water * (hw / 3.0) + p_surch * (0.5 * h_total)
    m_ot_buggy = p_soil * (h_total / 3.0) + p_water * (hw / 3.0) + p_surch * (0.5 * h_total)

    w_stem = t_stem * h_stem * gamma_c
    w_base = b_base * t_base * gamma_c
    w_soil = b_heel * h_stem * gamma_s
    u_base = 0.5 * gamma_w * hw * b_base
    m_res = (
        w_stem * (b_toe + 0.5 * t_stem)
        + w_base * (0.5 * b_base)
        + w_soil * (b_toe + t_stem + 0.5 * b_heel)
        - u_base * (2.0 / 3.0) * b_base
    )
    expected_fs_ot = m_res / m_ot_expected
    buggy_fs_ot = m_res / m_ot_buggy
    assert d_wet.fs_overturning == pytest.approx(round(expected_fs_ot, 2), abs=0.01)
    assert abs(d_wet.fs_overturning - round(buggy_fs_ot, 2)) >= 0.02

    mu_base = math.tan(math.radians(2.0 * inp_wet.friction_angle_deg / 3.0))
    v_eff = (w_stem + w_base + w_soil) - u_base
    h_toe_embed = t_base + (0.35 if inp_wet.is_restrained_top else 0.15)
    p_pass_sub = 0.5 * (0.5 * kp * gamma_sub * (h_toe_embed ** 2))
    p_pass_dry_buggy = 0.5 * (0.5 * kp * gamma_s * (h_toe_embed ** 2))
    base_thrust_ratio = 0.65 if inp_wet.is_restrained_top else 1.0
    p_static = p_soil + p_water + p_surch
    expected_fs_sl = (mu_base * v_eff + p_pass_sub) / (base_thrust_ratio * p_static)
    buggy_fs_sl = (mu_base * v_eff + p_pass_dry_buggy) / (base_thrust_ratio * p_static)
    assert d_wet.fs_sliding == pytest.approx(round(expected_fs_sl, 2), abs=0.01)
    assert d_wet.fs_sliding <= round(buggy_fs_sl, 2) - 0.01


def test_auto_resolve_surfaces_role_guard_notes_and_foundation_fail_counts():
    proj = _sample_project_state()
    # Deliberately assign a beam section to a column to trigger sanitize_member_section_roles
    col_m = next(m for m in proj.structural_model.members if m.member_type == "column")
    beam_sec = next(s for s in proj.member_sizing.sections if s.category != "column")
    asgn = next(a for a in proj.member_sizing.member_assignments if a.member_id == col_m.member_id)
    asgn.section_id = beam_sec.section_id

    res = run_auto_resolve(proj, AutoResolveRequest(max_iterations=1, enforce_scwb=False))
    assert res.history
    entry0 = res.history[0]
    assert "fail_combined_footings" in entry0
    assert "fail_mat" in entry0
    assert any("Role-mismatch guard repaired" in act for act in entry0["actions"])


# ---------------------------------------------------------------------------
# Batch 3: Module 2 Importer Fixes
# ---------------------------------------------------------------------------

def test_raster_detector_handles_empty_region_and_uses_pixels_per_meter(tmp_path):
    # Create a clean 400x400 white image with one vertical and one horizontal dark grid line
    img = np.full((400, 400), 255, dtype=np.uint8)
    cv2.line(img, (150, 30), (150, 370), 0, 2)
    cv2.line(img, (30, 250), (370, 250), 0, 2)
    png_path = tmp_path / "page_001.png"
    cv2.imwrite(str(png_path), img)

    page_info = PageInfo(
        page_number=1,
        width_pt=400.0,
        height_pt=400.0,
        width_px=400,
        height_px=400,
        dpi=200,
        classification="scanned",
        image_filename="page_001.png",
    )

    # 1. Out-of-bounds empty crop must not crash OpenCV
    bad_region = PlanRegion(
        region_id="reg-oob",
        page_number=1,
        name="OOB",
        x_px=500.0,
        y_px=500.0,
        width_px=100.0,
        height_px=100.0,
    )
    out_oob = detect_raster_elements(png_path, page_info, region=bad_region)
    assert out_oob.grids == []
    assert out_oob.columns == []

    # 2. With pixels_per_meter + origin_px (no ScaleCalibration), coord_m must be populated
    opts = ExtractionOptions(detect_grids=True, detect_columns=False, min_span_ratio=0.5, border_margin_ratio=0.02)
    out_scaled = detect_raster_elements(
        png_path,
        page_info,
        calibration=None,
        options=opts,
        pixels_per_meter=50.0,
        origin_px=PointPx(x_px=50.0, y_px=350.0),
    )
    assert len(out_scaled.grids) >= 2
    assert all(g.coord_m is not None for g in out_scaled.grids)


def test_cad_importer_explodes_insert_blocks_and_parses_legacy_polyline_arc_hatch():
    doc = ezdxf.new("R2010")
    msp = doc.modelspace()

    # Create a block with a column LWPOLYLINE on layer "0" and insert it on layer "S-COLS"
    blk = doc.blocks.new(name="COL_400")
    blk.add_lwpolyline([(0, 0), (400, 0), (400, 400), (0, 400)], close=True, dxfattribs={"layer": "0"})
    msp.add_blockref("COL_400", (1000, 2000), dxfattribs={"layer": "S-COLS"})

    # Add legacy 2D POLYLINE, ARC, and HATCH with EdgePath
    msp.add_polyline2d([(0, 0), (5000, 0)], dxfattribs={"layer": "S-GRID"})
    msp.add_arc(center=(2500, 2500), radius=500, start_angle=0, end_angle=90, dxfattribs={"layer": "A-WALL"})
    hatch = msp.add_hatch(dxfattribs={"layer": "S-COLS"})
    ep = hatch.paths.add_edge_path()
    ep.add_line((2000, 2000), (2400, 2000))
    ep.add_line((2400, 2000), (2400, 2400))
    ep.add_line((2400, 2400), (2000, 2400))
    ep.add_line((2000, 2400), (2000, 2000))

    hatch_arc = msp.add_hatch(dxfattribs={"layer": "S-COLS-ROUND"})
    ep_arc = hatch_arc.paths.add_edge_path()
    ep_arc.add_arc(center=(4000, 4000), radius=300, start_angle=0, end_angle=360)

    bounds, lines_m, polys_m, circles_m, texts_m, cad_layers = _parse_dxf_document(doc, u2m=0.001)
    assert len(lines_m) >= 1  # legacy 2D polyline 2-pt segment
    # Exploded INSERT column + ARC + EdgePath HATCH (linear and curved ArcEdge)
    assert any(pl["layer"] == "S-COLS" and not pl["hatched"] for pl in polys_m)
    assert any(pl["layer"] == "S-COLS" and pl["hatched"] for pl in polys_m)
    assert any(pl["layer"] == "S-COLS-ROUND" and pl["hatched"] and pl["closed"] and len(pl["pts"]) >= 3 for pl in polys_m)
    assert any(pl["layer"] == "A-WALL" for pl in polys_m)
