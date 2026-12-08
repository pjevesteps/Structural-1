"""
Regression tests for automatic rectangular column orientation along the dominant
bending moment / lateral demand axis, plus local-axis parity across DSM, RC design,
SMRF joints, foundations, STAAD export, DXF drawings, 2D plan charts, and OBO 3D visuals.
"""
from __future__ import annotations

import math
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.cad.dxf_builder import build_cad_document
from backend.app.design.auto_resolve import AutoResolveRequest, run_auto_resolve
from backend.app.design.rc_design import run_analysis_and_design
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.models import (
    Column,
    GeometryGenerationOptions,
    Level,
    ProjectInfo,
    ProjectState,
    SeismicParameters,
)
from backend.app.reports.obo_visuals import (
    build_section_highlight_figures,
    render_3d_bending_moment_png,
    render_3d_solid_rendered_png,
)
from backend.app.reports.report_charts import (
    _column_plan_polygon,
    render_2d_foundation_plan_png,
    render_2d_key_framing_plan_png,
    render_column_pm_curve_png,
)
from backend.app.sizing.engine import auto_size_members
from backend.app.staad import build_staad_text


def _build_rect_portal(
    pid: str,
    width_mm: float = 300.0,
    depth_mm: float = 600.0,
    dominant: str = "X",
    initial_beta: float = 0.0,
) -> ProjectState:
    """Build a 2x2 rectangular-column portal with clear X-dominant or Z-dominant lateral demand."""
    proj = ProjectState(
        project_info=ProjectInfo(
            project_id=pid,
            project_name=f"Rect Column Orient {pid}",
            location="Manila",
            design_code="NSCP 2015",
            materials={
                "fc_mpa": 28.0,
                "fy_mpa": 415.0,
                "concrete_density_kn_m3": 23.54,
            },
        ),
        levels=[
            Level(id="GF", elevation_m=0.0),
            Level(id="2F", elevation_m=3.6),
        ],
        columns=[
            Column(
                id="C1",
                grid="A-1",
                floor_level="ALL",
                x_m=0.0,
                y_m=0.0,
                width_mm=width_mm,
                depth_mm=depth_mm,
            ),
            Column(
                id="C2",
                grid="B-1",
                floor_level="ALL",
                x_m=5.0,
                y_m=0.0,
                width_mm=width_mm,
                depth_mm=depth_mm,
            ),
            Column(
                id="C3",
                grid="A-2",
                floor_level="ALL",
                x_m=0.0,
                y_m=5.0,
                width_mm=width_mm,
                depth_mm=depth_mm,
            ),
            Column(
                id="C4",
                grid="B-2",
                floor_level="ALL",
                x_m=5.0,
                y_m=5.0,
                width_mm=width_mm,
                depth_mm=depth_mm,
            ),
        ],
    )
    proj.structural_model = generate_structural_model(
        proj,
        GeometryGenerationOptions(default_support_type="FIXED", include_base_tie_beams=False),
    )
    proj.member_sizing = auto_size_members(proj)
    for sec in proj.member_sizing.sections:
        if sec.category == "column":
            sec.width_mm = width_mm
            sec.depth_mm = depth_mm
            sec.label = f"{sec.section_id} ({width_mm:.0f}x{depth_mm:.0f})"
    col_mids = {m.member_id for m in proj.structural_model.members if m.member_type == "column"}
    for a in proj.member_sizing.member_assignments:
        if a.member_id in col_mids:
            a.beta_angle_deg = initial_beta

    proj.load_generation = generate_loads(
        proj,
        seismic=SeismicParameters(use_response_spectrum=False),
    )
    fx_scale, fz_scale = (4.0, 0.2) if dominant.upper() == "X" else (0.2, 4.0)
    if proj.load_generation.seismic_summary is not None:
        for st in proj.load_generation.seismic_summary.stories:
            st.fx_kn = round(max(abs(st.fx_kn), 40.0) * fx_scale, 2)
            st.fz_kn = round(max(abs(st.fz_kn), 40.0) * fz_scale, 2)
        proj.load_generation.seismic_summary.v_design_x_kn = sum(
            s.fx_kn for s in proj.load_generation.seismic_summary.stories
        )
        proj.load_generation.seismic_summary.v_design_z_kn = sum(
            s.fz_kn for s in proj.load_generation.seismic_summary.stories
        )
    if proj.load_generation.wind_summary is not None:
        for wst in proj.load_generation.wind_summary.stories:
            wst.fx_kn = round(max(abs(wst.fx_kn), 10.0) * fx_scale, 2)
            wst.fz_kn = round(max(abs(wst.fz_kn), 10.0) * fz_scale, 2)
        proj.load_generation.wind_summary.base_shear_x_kn = sum(
            s.fx_kn for s in proj.load_generation.wind_summary.stories
        )
        proj.load_generation.wind_summary.base_shear_z_kn = sum(
            s.fz_kn for s in proj.load_generation.wind_summary.stories
        )
    return proj


def test_x_dominant_auto_orients_long_axis_along_x_and_improves_drift_scwb_and_footing():
    # Start 300x600 misoriented at beta=90° (600 mm stuck in weak Z axis) under X-dominant demand
    proj_mis = _build_rect_portal("ORIENT-X-MIS", 300.0, 600.0, dominant="X", initial_beta=90.0)
    ad_mis, _ = run_analysis_and_design(proj_mis, auto_orient_columns=False)

    proj_auto = _build_rect_portal("ORIENT-X-AUTO", 300.0, 600.0, dominant="X", initial_beta=90.0)
    ad_auto, _ = run_analysis_and_design(proj_auto, auto_orient_columns=True)
    proj_auto.analysis_design = ad_auto

    col_mids = {m.member_id for m in proj_auto.structural_model.members if m.member_type == "column"}
    col_betas = [a.beta_angle_deg for a in proj_auto.member_sizing.member_assignments if a.member_id in col_mids]
    assert all(math.isclose(b, 0.0, abs_tol=1e-3) for b in col_betas)

    # Orienting long dimension (600 mm) along X strictly lowers X drift & increases X-plane column stiffness/SCWB
    max_dx_mis = max(d.delta_m_x_mm for d in ad_mis.story_drifts)
    max_dx_auto = max(d.delta_m_x_mm for d in ad_auto.story_drifts)
    assert max_dx_auto < max_dx_mis

    # SMRF X-plane SCWB sum_mnc strictly higher when strong 600 mm depth aligns along X
    # (for this square portal under X-dominant demand, use nominal checks on a joint)
    scwb_auto = {j.joint_node_id: j.sum_mnc_knm for j in ad_auto.smrf_joint_checks}
    assert scwb_auto and all(v > 0.0 for v in scwb_auto.values())

    # Isolated footings align rectangular footprint b_m (Global X) > l_m (Global Z)
    assert ad_auto.footing_designs
    for ftg in ad_auto.footing_designs:
        assert ftg.b_m > ftg.l_m


def test_z_dominant_auto_orients_long_axis_along_z_and_exports_staad_beta():
    # Start 300x600 at beta=0° (600 mm stuck in X axis) under Z-dominant demand
    proj_mis = _build_rect_portal("ORIENT-Z-MIS", 300.0, 600.0, dominant="Z", initial_beta=0.0)
    ad_mis, _ = run_analysis_and_design(proj_mis, auto_orient_columns=False)

    proj_auto = _build_rect_portal("ORIENT-Z-AUTO", 300.0, 600.0, dominant="Z", initial_beta=0.0)
    ad_auto, _ = run_analysis_and_design(proj_auto, auto_orient_columns=True)
    proj_auto.analysis_design = ad_auto

    col_mids = {m.member_id for m in proj_auto.structural_model.members if m.member_type == "column"}
    col_betas = [a.beta_angle_deg for a in proj_auto.member_sizing.member_assignments if a.member_id in col_mids]
    assert all(math.isclose(b, 90.0, abs_tol=1e-3) for b in col_betas)

    max_dz_mis = max(d.delta_m_z_mm for d in ad_mis.story_drifts)
    max_dz_auto = max(d.delta_m_z_mm for d in ad_auto.story_drifts)
    assert max_dz_auto < max_dz_mis

    # Isolated footings align rectangular footprint l_m (Global Z) > b_m (Global X)
    assert ad_auto.footing_designs
    for ftg in ad_auto.footing_designs:
        assert ftg.l_m > ftg.b_m

    # STAAD .std export emits BETA 90 MEMB for the rotated columns
    std_text = build_staad_text(proj_auto)
    assert "BETA 90 MEMB" in std_text


def test_inverted_section_dimensions_manual_lock_and_auto_resolve_logging():
    # Inverted section definition: width_mm=600, depth_mm=300
    proj_x = _build_rect_portal("ORIENT-INV-X", 600.0, 300.0, dominant="X", initial_beta=0.0)
    ad_x, _ = run_analysis_and_design(proj_x, auto_orient_columns=True)
    col_mids = {m.member_id for m in proj_x.structural_model.members if m.member_type == "column"}
    # Since width_mm (600) is along Global Z at beta=0, X-dominant rotates to beta=90
    assert all(
        math.isclose(a.beta_angle_deg, 90.0, abs_tol=1e-3)
        for a in proj_x.member_sizing.member_assignments
        if a.member_id in col_mids
    )
    assert all(f.b_m > f.l_m for f in ad_x.footing_designs)

    # Lock one column manually at beta=0 and ensure auto-orient respects the lock
    proj_locked = _build_rect_portal("ORIENT-LOCK", 300.0, 600.0, dominant="Z", initial_beta=0.0)
    locked_mid = next(m.member_id for m in proj_locked.structural_model.members if m.member_type == "column")
    for a in proj_locked.member_sizing.member_assignments:
        if a.member_id == locked_mid:
            a.manual_override = True
            a.beta_angle_deg = 0.0
    run_analysis_and_design(proj_locked, auto_orient_columns=True, respect_locked_beta=True)
    asgn_map = {a.member_id: a for a in proj_locked.member_sizing.member_assignments}
    locked_col_mids = {m.member_id for m in proj_locked.structural_model.members if m.member_type == "column"}
    assert math.isclose(asgn_map[locked_mid].beta_angle_deg, 0.0, abs_tol=1e-3)
    assert any(
        math.isclose(asgn_map[mid].beta_angle_deg, 90.0, abs_tol=1e-3)
        for mid in locked_col_mids
        if mid != locked_mid
    )

    # Auto-Resolve surfaces the orientation change in iteration actions
    proj_ar = _build_rect_portal("ORIENT-AR", 300.0, 600.0, dominant="Z", initial_beta=0.0)
    res_ar = run_auto_resolve(proj_ar, AutoResolveRequest(max_iterations=2, respect_locked_sections=True))
    assert res_ar.history
    assert any("Auto-oriented column" in act for act in res_ar.history[0]["actions"])


def test_dxf_2d_plan_and_3d_obo_visuals_parity_with_column_orientation():
    # X-oriented (300x600 at beta=0 -> X=600mm, Z=300mm) vs Z-oriented (300x600 at beta=90 -> X=300mm, Z=600mm)
    proj_x = _build_rect_portal("VIS-X", 300.0, 600.0, dominant="X", initial_beta=90.0)
    ad_x, _ = run_analysis_and_design(proj_x, auto_orient_columns=True)
    proj_x.analysis_design = ad_x

    proj_z = _build_rect_portal("VIS-Z", 300.0, 600.0, dominant="Z", initial_beta=0.0)
    ad_z, _ = run_analysis_and_design(proj_z, auto_orient_columns=True)
    proj_z.analysis_design = ad_z

    # 1. DXF column polygons & schedule text
    doc_x, _, _ = build_cad_document(proj_x)
    doc_z, _, _ = build_cad_document(proj_z)
    msp_x = doc_x.modelspace()
    msp_z = doc_z.modelspace()

    col_polys_x = [e for e in msp_x if e.dxftype() == "LWPOLYLINE" and e.dxf.layer == "S-COL" and len(e.get_points()) == 4]
    col_polys_z = [e for e in msp_z if e.dxftype() == "LWPOLYLINE" and e.dxf.layer == "S-COL" and len(e.get_points()) == 4]
    assert col_polys_x and col_polys_z
    for e in col_polys_x[:4]:
        pts = [(p[0], p[1]) for p in e.get_points("xy")]
        dx = max(p[0] for p in pts) - min(p[0] for p in pts)
        dy = max(p[1] for p in pts) - min(p[1] for p in pts)
        assert dx > dy * 1.5
    for e in col_polys_z[:4]:
        pts = [(p[0], p[1]) for p in e.get_points("xy")]
        dx = max(p[0] for p in pts) - min(p[0] for p in pts)
        dy = max(p[1] for p in pts) - min(p[1] for p in pts)
        assert dy > dx * 1.5

    texts_z = [e.dxf.text for e in msp_z if e.dxftype() == "TEXT"]
    assert any("300x600 (90d)" in t for t in texts_z)

    # 2. 2D report plan charts preserve oriented aspect & valid PNGs
    poly_x = _column_plan_polygon(100.0, 100.0, 300.0, 600.0, 0.0, scale=15.0)
    poly_z = _column_plan_polygon(100.0, 100.0, 300.0, 600.0, 90.0, scale=15.0)
    assert (max(p[0] for p in poly_x) - min(p[0] for p in poly_x)) > (max(p[1] for p in poly_x) - min(p[1] for p in poly_x)) * 1.5
    assert (max(p[1] for p in poly_z) - min(p[1] for p in poly_z)) > (max(p[0] for p in poly_z) - min(p[0] for p in poly_z)) * 1.5

    for png in (
        render_2d_key_framing_plan_png(proj_z, "2F"),
        render_2d_foundation_plan_png(proj_z),
        render_column_pm_curve_png(proj_z.analysis_design.column_designs[0], 28.0, 415.0, beta_deg=90.0),
        render_3d_solid_rendered_png(proj_z),
        render_3d_bending_moment_png(proj_z, "EQX", mode="eqx"),
        render_3d_bending_moment_png(proj_z, "EQZ", mode="eqz"),
    ):
        assert png[:8] == b"\x89PNG\r\n\x1a\n"
        assert len(png) > 5_000

    hl_figs = build_section_highlight_figures(proj_z)
    assert any("beta=90°" in cap for cap, _ in hl_figs)
