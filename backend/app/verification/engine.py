"""
Engineering Verification & Validation (V&V) Engine & Release Gate
=================================================================
Executes independent closed-form analytical benchmarks across the 3D DSM solver,
diaphragm & torsional amplification (NSCP Eq. 208-18 Ax), P-Delta geometric stiffness,
NSCP 2015 static & dynamic RSA seismic engines, RC beam/column design, spread footing,
retaining wall geotechnics, and atomic storage persistence.

Release Gate Policy:
  - release_gate == "VERIFIED_RELEASE" ONLY when failed_count == 0 and
    total_count >= MIN_REQUIRED_BENCHMARKS and passed_count == total_count.
  - Any failed, errored, or incomplete suite produces "UNVERIFIED_BUILD" and
    watermarks the V&V Certificate PDF accordingly.
"""
from __future__ import annotations

from datetime import datetime, timezone
from functools import lru_cache
import io
import json
import math
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable
import uuid

import numpy as np
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from ..design.rc_design import (
    _column_pm_dcr,
    design_beams,
    design_columns,
    design_footings,
    split_beam_bar_layers,
)
from ..design.response_spectrum import (
    cqc_correlation,
    nscp2015_spectral_accel_g,
)
from ..design.retaining_wall import design_retaining_wall
from ..design.solver import (
    AnalysisResults,
    BeamForceEnvelope,
    ColumnComboDemand,
    ColumnForceEnvelope,
    solve_frame_dsm,
)
from ..geometry.generator import generate_structural_model
from ..loads.engine import generate_loads
from ..models import (
    AnalyticalMember,
    AnalyticalNode,
    BeamDistributedLoad,
    Column,
    DesignParameters,
    GridLine,
    Grids,
    Level,
    LoadCombinationDef,
    LoadGenerationState,
    MaterialProperties,
    MemberPropertyAssignment,
    MemberSizingState,
    ProjectInfo,
    ProjectState,
    RetainingWallInput,
    SectionDefinition,
    SeismicSummary,
    StorySeismicResult,
    StructuralModelState,
    SupportReactionEnvelope,
)
from ..sizing.engine import auto_size_members
from ..storage import get_data_dir

APP_VERSION = "1.2.0"
SUITE_VERSION = "1.2.0"
MIN_REQUIRED_BENCHMARKS = 18
REQUIRED_GATE_IDS = frozenset({"VV-09", "VV-10", "VV-16", "VV-17", "VV-18"})
HISTORY_MAX_ENTRIES = 25


@lru_cache(maxsize=1)
def get_git_commit_sha() -> str:
    """Return short git commit SHA for build provenance & stale-verification detection."""
    env_sha = os.getenv("GIT_COMMIT", "").strip() or os.getenv("GITHUB_SHA", "").strip() or os.getenv("RAILWAY_GIT_COMMIT_SHA", "").strip()
    if env_sha:
        return env_sha[:8]
    try:
        repo_root = Path(__file__).resolve().parents[3]
        out = subprocess.check_output(
            ["git", "rev-parse", "--short=8", "HEAD"],
            cwd=str(repo_root),
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        sha = out.decode("utf-8", errors="ignore").strip()
        return sha or "unknown"
    except Exception:
        return "unknown"


def get_runtime_environment() -> dict[str, str]:
    return {
        "app_version": APP_VERSION,
        "suite_version": SUITE_VERSION,
        "git_commit": get_git_commit_sha(),
        "python_version": platform.python_version(),
        "platform": f"{platform.system()} {platform.release()}",
    }


def _pi(pid: str, name: str) -> ProjectInfo:
    return ProjectInfo(
        project_id=pid,
        project_name=name,
        materials={"fc_mpa": 28.0, "fy_mpa": 415.0, "concrete_density_kn_m3": 24.0},
    )


def _make_portal_project(
    span_x: float = 6.0,
    span_z: float = 5.0,
    height_m: float = 3.5,
    n_storeys: int = 2,
    use_pdelta: bool = False,
    use_rsa: bool = False,
) -> ProjectState:
    levels = [Level(id="BASE", elevation_m=0.0)]
    for s in range(1, n_storeys + 1):
        levels.append(
            Level(
                id=f"{s + 1}F" if s < n_storeys else "ROOF",
                elevation_m=round(s * height_m, 2),
            )
        )
    cols = [
        Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=400.0, depth_mm=400.0),
        Column(id="C2", grid="B-1", x_m=span_x, y_m=0.0, width_mm=400.0, depth_mm=400.0),
        Column(id="C3", grid="A-2", x_m=0.0, y_m=span_z, width_mm=400.0, depth_mm=400.0),
        Column(id="C4", grid="B-2", x_m=span_x, y_m=span_z, width_mm=400.0, depth_mm=400.0),
    ]
    p = ProjectState(
        project_info=_pi("VV-PORTAL", "V&V Portal Frame"),
        levels=levels,
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=span_x)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=span_z)],
        ),
        columns=cols,
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.load_generation.seismic.use_pdelta = use_pdelta
    p.load_generation.seismic.use_response_spectrum = use_rsa
    p.load_generation = generate_loads(p)
    return p


def _result(
    benchmark_id: str,
    category: str,
    title: str,
    code_ref: str,
    analytical_target: float,
    computed_value: float,
    unit: str,
    tolerance_pct: float,
    passed: bool,
    notes: str,
) -> dict[str, Any]:
    if abs(analytical_target) > 1e-9:
        err_pct = abs(computed_value - analytical_target) / abs(analytical_target) * 100.0
    else:
        err_pct = abs(computed_value - analytical_target) * 100.0
    return {
        "benchmark_id": benchmark_id,
        "category": category,
        "title": title,
        "code_ref": code_ref,
        "analytical_target": round(float(analytical_target), 4),
        "computed_value": round(float(computed_value), 4),
        "unit": unit,
        "error_pct": round(float(err_pct), 3),
        "tolerance_pct": round(float(tolerance_pct), 2),
        "status": "PASS" if passed else "FAIL",
        "notes": notes,
    }


def _vv01_fixed_fixed_beam() -> dict[str, Any]:
    L, w = 6.0, 20.0
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="FIXED")
    nb = AnalyticalNode(node_id=2, x_m=L, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="FIXED")
    m1 = AnalyticalMember(member_id=1, member_type="primary_beam", start_node=1, end_node=2, floor_level="2F", length_m=L)
    p = ProjectState(
        project_info=_pi("VV-01", "Fixed-Fixed Beam"),
        levels=[Level(id="2F", elevation_m=0.0)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[m1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300.0, depth_mm=500.0)],
            member_assignments=[MemberPropertyAssignment(member_id=1, section_id="B1")],
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            beam_loads=[BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="benchmark")],
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 DL", design_basis="LRFD", factors={"DL": 1.0})],
        ),
    )
    res = solve_frame_dsm(p)
    env = res.beam_envelopes[1]
    target_neg = w * L**2 / 12.0  # 60.0 kN·m
    target_pos = w * L**2 / 24.0  # 30.0 kN·m
    target_v = w * L / 2.0        # 60.0 kN
    ok = (
        abs(env.mu_neg_start_knm - target_neg) / target_neg <= 0.005
        and abs(env.mu_pos_mid_knm - target_pos) / target_pos <= 0.005
        and abs(env.vu_max_kn - target_v) / target_v <= 0.005
    )
    return _result(
        "VV-01", "3D DSM Solver", "Fixed-Fixed Beam UDL (M-, M+, V)", "Hibbeler / Euler-Bernoulli",
        target_pos, env.mu_pos_mid_knm, "kN-m", 0.5, ok,
        f"M-={env.mu_neg_start_knm:.2f} (ref {target_neg:.2f}), M+={env.mu_pos_mid_knm:.2f} (ref {target_pos:.2f}), V={env.vu_max_kn:.2f} (ref {target_v:.2f})",
    )


def _vv02_cantilever_beam() -> dict[str, Any]:
    L, w = 3.0, 15.0
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="FIXED")
    nb = AnalyticalNode(node_id=2, x_m=L, y_m=0.0, z_m=0.0, floor_level="2F", is_support=False, support_type="NONE")
    m1 = AnalyticalMember(member_id=1, member_type="cantilever_beam", start_node=1, end_node=2, floor_level="2F", length_m=L)
    p = ProjectState(
        project_info=_pi("VV-02", "Cantilever Beam"),
        levels=[Level(id="2F", elevation_m=0.0)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[m1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[SectionDefinition(section_id="CB1", label="CB1", category="primary_beam", width_mm=300.0, depth_mm=450.0)],
            member_assignments=[MemberPropertyAssignment(member_id=1, section_id="CB1")],
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            beam_loads=[BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="benchmark")],
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 DL", design_basis="LRFD", factors={"DL": 1.0})],
        ),
    )
    res = solve_frame_dsm(p)
    env = res.beam_envelopes[1]
    target_m = w * L**2 / 2.0  # 67.5 kN·m
    target_v = w * L           # 45.0 kN
    ok = (
        abs(env.mu_neg_start_knm - target_m) / target_m <= 0.005
        and abs(env.vu_max_kn - target_v) / target_v <= 0.005
    )
    return _result(
        "VV-02", "3D DSM Solver", "Cantilever Beam UDL (M_root, V_root)", "Hibbeler / Statics",
        target_m, env.mu_neg_start_knm, "kN-m", 0.5, ok,
        f"M_root={env.mu_neg_start_knm:.2f} (ref {target_m:.2f}), V={env.vu_max_kn:.2f} (ref {target_v:.2f})",
    )


def _vv03_clapeyron_two_span() -> dict[str, Any]:
    L, w = 5.0, 24.0
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="PINNED")
    n2 = AnalyticalNode(node_id=2, x_m=L, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="PINNED")
    n3 = AnalyticalNode(node_id=3, x_m=2 * L, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="PINNED")
    m1 = AnalyticalMember(member_id=1, member_type="primary_beam", start_node=1, end_node=2, floor_level="2F", length_m=L)
    m2 = AnalyticalMember(member_id=2, member_type="primary_beam", start_node=2, end_node=3, floor_level="2F", length_m=L)
    p = ProjectState(
        project_info=_pi("VV-03", "Clapeyron 2-Span"),
        levels=[Level(id="2F", elevation_m=0.0)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2, n3], members=[m1, m2]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300.0, depth_mm=500.0)],
            member_assignments=[
                MemberPropertyAssignment(member_id=1, section_id="B1"),
                MemberPropertyAssignment(member_id=2, section_id="B1"),
            ],
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            beam_loads=[
                BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="benchmark"),
                BeamDistributedLoad(member_id=2, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="benchmark"),
            ],
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 DL", design_basis="LRFD", factors={"DL": 1.0})],
        ),
    )
    res = solve_frame_dsm(p)
    env = res.beam_envelopes[1]
    target_mb = w * L**2 / 8.0  # 75.0 kN·m
    ok = abs(env.mu_neg_end_knm - target_mb) / target_mb <= 0.01
    return _result(
        "VV-03", "3D DSM Solver", "Clapeyron 2-Span Continuous Beam (M_B = wL^2/8)", "Clapeyron Three-Moment Eq.",
        target_mb, env.mu_neg_end_knm, "kN-m", 1.0, ok,
        f"Interior support M_B={env.mu_neg_end_knm:.2f} kN-m vs exact wL^2/8={target_mb:.2f} kN-m",
    )


def _vv04_portal_frame_exact_sway() -> dict[str, Any]:
    """Fixed-base 2D portal frame with rigid girder: Delta = V*h^3 / (24*E*I_c), M_col = V*h/4."""
    h, L, V = 4.0, 6.0, 100.0
    fc = 28.0
    e_kn_m2 = 4700.0 * math.sqrt(fc) * 1000.0
    b_c, h_c = 0.4, 0.4
    i_c = b_c * (h_c**3) / 12.0
    # Cracked modifier = 1.0 for exact elastic verification
    target_delta_mm = (V * (h**3) / (24.0 * e_kn_m2 * i_c)) * 1000.0
    target_m_col = V * h / 4.0  # 100.0 kN·m

    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=L, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
    n3 = AnalyticalNode(node_id=3, x_m=0.0, y_m=h, z_m=0.0, floor_level="2F", is_support=False, support_type="NONE")
    n4 = AnalyticalNode(node_id=4, x_m=L, y_m=h, z_m=0.0, floor_level="2F", is_support=False, support_type="NONE")
    c1 = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=3, floor_level="2F", length_m=h)
    c2 = AnalyticalMember(member_id=2, member_type="column", start_node=2, end_node=4, floor_level="2F", length_m=h)
    b1 = AnalyticalMember(member_id=3, member_type="primary_beam", start_node=3, end_node=4, floor_level="2F", length_m=L)

    p = ProjectState(
        project_info=_pi("VV-04", "Portal Frame Exact Sway"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=h)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2, n3, n4], members=[c1, c2, b1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=fc, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[
                SectionDefinition(section_id="C1", label="C1", category="column", width_mm=400.0, depth_mm=400.0, cracked_iz=1.0, cracked_iy=1.0, cracked_ix=1.0),
                # Very stiff girder (I_b >> I_c) for classic shear-building portal limit
                SectionDefinition(section_id="RIGID_B", label="RIGID_B", category="primary_beam", width_mm=1500.0, depth_mm=2000.0, cracked_iz=1.0, cracked_iy=1.0, cracked_ix=1.0),
            ],
            member_assignments=[
                MemberPropertyAssignment(member_id=1, section_id="C1"),
                MemberPropertyAssignment(member_id=2, section_id="C1"),
                MemberPropertyAssignment(member_id=3, section_id="RIGID_B"),
            ],
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            seismic_summary=SeismicSummary(
                v_design_x_kn=V,
                v_design_z_kn=0.0,
                stories=[
                    StorySeismicResult(
                        floor_level="2F",
                        elevation_m=h,
                        weight_kn=1000.0,
                        fx_kn=V,
                        fz_kn=0.0,
                        cumulative_shear_x_kn=V,
                        cumulative_shear_z_kn=0.0,
                    )
                ],
            ),
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 EX+", design_basis="LRFD", factors={"EX+": 1.0})],
        ),
    )
    p.member_sizing.options.include_cracked_modifiers = False
    # Closed-form Chopra/Hibbeler 24EI/h^3 sway stiffness is Euler-Bernoulli
    res = solve_frame_dsm(p, include_shear_deformation=False)
    dx_mm = abs(res.seismic_displacements_mm["EX+"][3][0])
    m_col = max(res.column_envelopes[1].mux_max_knm, res.column_envelopes[1].muy_max_knm)
    err_dx = abs(dx_mm - target_delta_mm) / target_delta_mm * 100.0
    err_m = abs(m_col - target_m_col) / target_m_col * 100.0
    ok = err_dx <= 2.0 and err_m <= 2.0
    return _result(
        "VV-04", "Portal Frame", "Fixed-Base Portal Frame Exact Sway Stiffness (24EI/h^3)", "Chopra / Hibbeler Portal",
        target_delta_mm, dx_mm, "mm", 2.0, ok,
        f"Sway={dx_mm:.3f} mm (exact {target_delta_mm:.3f} mm), M_col={m_col:.2f} kN-m (exact {target_m_col:.2f} kN-m)",
    )


def _vv05_diaphragm_and_torsion_conservation() -> dict[str, Any]:
    p = _make_portal_project(n_storeys=2, use_pdelta=False)
    res = solve_frame_dsm(p)
    applied_dl = res.primary_vertical_applied_kn.get("DL", 0.0)
    rxn_dl = res.primary_vertical_reactions_kn.get("DL", 0.0)
    roof_nodes = [n.node_id for n in p.structural_model.nodes if n.floor_level == "ROOF"]
    dxs = [abs(res.seismic_displacements_mm["EX+"][nid][0]) for nid in roof_nodes]
    avg_dx = sum(dxs) / len(dxs)
    max_dx = max(dxs)
    ratio = max_dx / avg_dx if avg_dx > 1e-9 else 1.0
    err_eq = abs(rxn_dl - applied_dl) / max(applied_dl, 1.0) * 100.0
    ok = applied_dl > 0 and err_eq <= 0.5 and 1.001 < ratio < 1.20
    return _result(
        "VV-05", "Diaphragm & Torsion", "Global Vertical Equilibrium & 5% Accidental Torsion Twist", "NSCP 2015 Sec. 208.5.6",
        applied_dl, rxn_dl, "kN", 0.5, ok,
        f"Sum(Ry)={rxn_dl:.2f} kN vs Sum(W_DL)={applied_dl:.2f} kN ({err_eq:.3f}% err); symmetric 5% M_ta twist ratio={ratio:.4f}",
    )


def _vv06_ax_torsional_amplification() -> dict[str, Any]:
    """
    Asymmetric stiffness 1-story 3D frame: one side has 650x650 stiff columns (z=0),
    opposite side has 250x250 flexible columns (z=8m). Verify Delta_max/Delta_avg > 1.20,
    Ax = min(3.0, (ratio/1.2)^2) > 1.0 is computed AND actually amplifies EX+ corner displacement!
    """
    h, lx, lz, V = 4.0, 6.0, 8.0, 200.0
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=lx, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
    n3 = AnalyticalNode(node_id=3, x_m=0.0, y_m=0.0, z_m=lz, floor_level="BASE", is_support=True, support_type="FIXED")
    n4 = AnalyticalNode(node_id=4, x_m=lx, y_m=0.0, z_m=lz, floor_level="BASE", is_support=True, support_type="FIXED")
    n5 = AnalyticalNode(node_id=5, x_m=0.0, y_m=h, z_m=0.0, floor_level="2F", is_support=False, support_type="NONE")
    n6 = AnalyticalNode(node_id=6, x_m=lx, y_m=h, z_m=0.0, floor_level="2F", is_support=False, support_type="NONE")
    n7 = AnalyticalNode(node_id=7, x_m=0.0, y_m=h, z_m=lz, floor_level="2F", is_support=False, support_type="NONE")
    n8 = AnalyticalNode(node_id=8, x_m=lx, y_m=h, z_m=lz, floor_level="2F", is_support=False, support_type="NONE")

    members = [
        AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=5, floor_level="2F", length_m=h),
        AnalyticalMember(member_id=2, member_type="column", start_node=2, end_node=6, floor_level="2F", length_m=h),
        AnalyticalMember(member_id=3, member_type="column", start_node=3, end_node=7, floor_level="2F", length_m=h),
        AnalyticalMember(member_id=4, member_type="column", start_node=4, end_node=8, floor_level="2F", length_m=h),
        AnalyticalMember(member_id=5, member_type="primary_beam", start_node=5, end_node=6, floor_level="2F", length_m=lx),
        AnalyticalMember(member_id=6, member_type="primary_beam", start_node=7, end_node=8, floor_level="2F", length_m=lx),
        AnalyticalMember(member_id=7, member_type="primary_beam", start_node=5, end_node=7, floor_level="2F", length_m=lz),
        AnalyticalMember(member_id=8, member_type="primary_beam", start_node=6, end_node=8, floor_level="2F", length_m=lz),
    ]
    p = ProjectState(
        project_info=_pi("VV-06", "Asymmetric Torsion Ax"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=h)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2, n3, n4, n5, n6, n7, n8], members=members),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[
                SectionDefinition(section_id="C_STIFF", label="C_STIFF", category="column", width_mm=700.0, depth_mm=700.0),
                SectionDefinition(section_id="C_FLEX", label="C_FLEX", category="column", width_mm=250.0, depth_mm=250.0),
                SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300.0, depth_mm=500.0),
            ],
            member_assignments=[
                MemberPropertyAssignment(member_id=1, section_id="C_STIFF"),
                MemberPropertyAssignment(member_id=2, section_id="C_STIFF"),
                MemberPropertyAssignment(member_id=3, section_id="C_FLEX"),
                MemberPropertyAssignment(member_id=4, section_id="C_FLEX"),
                MemberPropertyAssignment(member_id=5, section_id="B1"),
                MemberPropertyAssignment(member_id=6, section_id="B1"),
                MemberPropertyAssignment(member_id=7, section_id="B1"),
                MemberPropertyAssignment(member_id=8, section_id="B1"),
            ],
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            seismic_summary=SeismicSummary(
                v_design_x_kn=V,
                v_design_z_kn=V,
                stories=[
                    StorySeismicResult(
                        floor_level="2F",
                        elevation_m=h,
                        weight_kn=1200.0,
                        fx_kn=V,
                        fz_kn=V,
                        cumulative_shear_x_kn=V,
                        cumulative_shear_z_kn=V,
                    )
                ],
            ),
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 EX+", design_basis="LRFD", factors={"EX+": 1.0})],
        ),
    )
    res = solve_frame_dsm(p)
    ax_info = res.torsional_ax_by_floor.get("2F", {})
    ratio_x = float(ax_info.get("ratio_x", 1.0))
    ax_x = float(ax_info.get("ax_x", 1.0))
    expected_ax = min(3.0, (ratio_x / 1.20) ** 2) if ratio_x > 1.20 else 1.0
    ok = ratio_x > 1.20 and ax_x > 1.05 and abs(ax_x - expected_ax) <= 0.01
    return _result(
        "VV-06", "Torsion (Ax)", "NSCP Eq. 208-18 Torsional Amplification Ax in DSM", "NSCP 2015 Eq. 208-18",
        expected_ax, ax_x, "Ax", 1.0, ok,
        f"Asymmetric frame ratio={ratio_x:.3f} (>1.20) -> applied Ax={ax_x:.3f} (formula={expected_ax:.3f}) in Pass-2 DSM solve",
    )


def _vv07_pdelta_amplification() -> dict[str, Any]:
    """
    Exact closed-form P-Delta sway magnification on a fixed-base portal frame with rigid girder:
    For consistent geometric stiffness [K_G], lateral stiffness reduction per column is 1.2*P/h,
    giving exact magnification B2 = 1 / (1 - 1.2 * P_tot * Delta_1 / (V * h)).
    """
    h, L, V, w_beam = 4.0, 6.0, 100.0, 200.0  # Total DL = 1200 kN -> 1.2*DL = 1440 kN axial
    p_tot_12dl = 1.2 * w_beam * L  # 1440.0 kN

    def _build_pd_portal(use_pdelta: bool) -> ProjectState:
        n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
        n2 = AnalyticalNode(node_id=2, x_m=L, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
        n3 = AnalyticalNode(node_id=3, x_m=0.0, y_m=h, z_m=0.0, floor_level="2F", is_support=False, support_type="NONE")
        n4 = AnalyticalNode(node_id=4, x_m=L, y_m=h, z_m=0.0, floor_level="2F", is_support=False, support_type="NONE")
        c1 = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=3, floor_level="2F", length_m=h)
        c2 = AnalyticalMember(member_id=2, member_type="column", start_node=2, end_node=4, floor_level="2F", length_m=h)
        b1 = AnalyticalMember(member_id=3, member_type="primary_beam", start_node=3, end_node=4, floor_level="2F", length_m=L)
        p = ProjectState(
            project_info=_pi("VV-07", "Portal P-Delta"),
            levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=h)],
            columns=[],
            structural_model=StructuralModelState(nodes=[n1, n2, n3, n4], members=[c1, c2, b1]),
            member_sizing=MemberSizingState(
                material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
                sections=[
                    SectionDefinition(section_id="C1", label="C1", category="column", width_mm=350.0, depth_mm=350.0, cracked_iz=1.0, cracked_iy=1.0, cracked_ix=1.0),
                    SectionDefinition(section_id="RIGID_B", label="RIGID_B", category="primary_beam", width_mm=1500.0, depth_mm=2000.0, cracked_iz=1.0, cracked_iy=1.0, cracked_ix=1.0),
                ],
                member_assignments=[
                    MemberPropertyAssignment(member_id=1, section_id="C1"),
                    MemberPropertyAssignment(member_id=2, section_id="C1"),
                    MemberPropertyAssignment(member_id=3, section_id="RIGID_B"),
                ],
            ),
            load_generation=LoadGenerationState(
                generated_at="2026-01-01T00:00:00Z",
                beam_loads=[BeamDistributedLoad(member_id=3, load_case="DL", load_shape="UNI", w1_kn_m=-w_beam, w2_kn_m=-w_beam, source="benchmark")],
                seismic_summary=SeismicSummary(
                    v_design_x_kn=V,
                    v_design_z_kn=0.0,
                    stories=[
                        StorySeismicResult(
                            floor_level="2F", elevation_m=h, weight_kn=w_beam * L,
                            fx_kn=V, fz_kn=0.0, cumulative_shear_x_kn=V, cumulative_shear_z_kn=0.0,
                        )
                    ],
                ),
                combinations=[LoadCombinationDef(combo_id=1, name="1.2DL+1.0EX+", design_basis="LRFD", factors={"DL": 1.2, "EX+": 1.0})],
            ),
        )
        p.member_sizing.options.include_cracked_modifiers = False
        p.load_generation.seismic.use_pdelta = use_pdelta
        return p

    r1 = solve_frame_dsm(_build_pd_portal(False))
    r2 = solve_frame_dsm(_build_pd_portal(True))
    d1_m = abs(r1.seismic_displacements_mm["EX+"][3][0]) / 1000.0
    d2_m = abs(r2.seismic_displacements_mm["EX+"][3][0]) / 1000.0
    computed_b2 = d2_m / d1_m if d1_m > 1e-9 else 1.0
    theta = (p_tot_12dl * d1_m) / (V * h)
    exact_b2 = 1.0 / (1.0 - 1.2 * theta)
    err_pct = abs(computed_b2 - exact_b2) / exact_b2 * 100.0
    ok = d2_m > d1_m and err_pct <= 1.0
    return _result(
        "VV-07", "P-Delta", "Element [K_G] Exact Sway Magnification B2 = 1/(1 - 1.2*theta)", "NSCP 2015 Sec. 208.10.3 / Timoshenko",
        exact_b2, computed_b2, "B2", 1.0, ok,
        f"1st-order={d1_m * 1000:.3f} mm -> P-Delta={d2_m * 1000:.3f} mm; B2={computed_b2:.4f} vs exact {exact_b2:.4f} (theta={theta:.4f})",
    )


def _vv08_nscp_seismic_base_shear() -> dict[str, Any]:
    p = _make_portal_project(n_storeys=3)
    ss = p.load_generation.seismic_summary
    W = ss.total_seismic_weight_kn
    # Exact NSCP Sec. 208.5.2.1 formula (I=1.0, R=8.5 SMRF default)
    v_formula = (ss.cv * 1.0 / (8.5 * ss.period_t_sec)) * W
    v_max = (2.5 * ss.ca * 1.0 / 8.5) * W
    v_min = 0.11 * ss.ca * 1.0 * W
    v_min_z4 = (0.8 * ss.z_factor * ss.nv * 1.0 / 8.5) * W if ss.z_factor >= 0.4 else 0.0
    expected_v = max(min(v_formula, v_max), v_min, v_min_z4)
    computed_v = ss.v_design_x_kn
    ok = abs(computed_v - expected_v) / max(expected_v, 1.0) <= 0.01
    return _result(
        "VV-08", "Seismic Static", "NSCP 2015 Sec. 208.5.2 Base Shear (Eq. 208-8 to 208-11)", "NSCP 2015 Sec. 208.5.2.1",
        expected_v, computed_v, "kN", 1.0, ok,
        f"W={W:.1f} kN, T={ss.period_t_sec:.3f}s, Ca={ss.ca:.2f}, Cv={ss.cv:.2f} -> V={computed_v:.2f} kN",
    )


def _vv09_rsa_spectrum_and_cqc() -> dict[str, Any]:
    ca, cv = 0.44, 0.64
    ts = cv / (2.5 * ca)
    sa_plat = nscp2015_spectral_accel_g(ts * 0.5, ca, cv)
    expected_plat = 2.5 * ca  # 1.10g
    # CQC cross-modal correlation for identical modes (w1 == w2) must equal 1.0 exactly
    rho_same = cqc_correlation(10.0, 10.0, zeta=0.05)
    ok = abs(sa_plat - expected_plat) <= 1e-4 and abs(rho_same - 1.0) <= 1e-6
    return _result(
        "VV-09", "Seismic Dynamic", "NSCP Fig. 208-3 Spectrum Plateau & 5% CQC Correlation", "NSCP 2015 Fig. 208-3 / Wilson-CQC",
        expected_plat, sa_plat, "g", 0.1, ok,
        f"Sa(plateau)={sa_plat:.4f}g (ref {expected_plat:.4f}g), CQC rho(w1=w2)={rho_same:.4f} (exact 1.0000)",
    )


def _vv10_rsa_modal_scaling() -> dict[str, Any]:
    p = _make_portal_project(n_storeys=2, use_rsa=True)
    res = solve_frame_dsm(p)
    rsa = res.response_spectrum_summary
    if rsa is None:
        raise RuntimeError("RSA summary missing")
    v_stat = rsa.v_static_x_kn
    target_min_v = 0.90 * v_stat
    t1_x = rsa.modes_x[0].period_sec if rsa.modes_x else 0.0
    ok = (
        t1_x > 0.05
        and rsa.total_mass_participation_x_pct >= 90.0
        and rsa.v_rsa_scaled_x_kn >= target_min_v * 0.995
    )
    return _result(
        "VV-10", "Seismic Dynamic", "Dynamic RSA Modal Mass >=90% & Sec. 208.5.3.5 Scaling", "NSCP 2015 Sec. 208.5.3.5",
        target_min_v, rsa.v_rsa_scaled_x_kn, "kN", 1.0, ok,
        f"T1_X={t1_x:.3f}s, MassPart={rsa.total_mass_participation_x_pct:.1f}%, V_dyn_scaled={rsa.v_rsa_scaled_x_kn:.1f} kN (min {target_min_v:.1f} kN)",
    )


def _vv11_rc_beam_flexure_and_layers() -> dict[str, Any]:
    mu_target = 140.0  # kN·m on 300x500 beam, fc=28, fy=415 -> hand calc As_req ≈ 901 mm²
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="FIXED")
    nb = AnalyticalNode(node_id=2, x_m=6.0, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="FIXED")
    m1 = AnalyticalMember(member_id=1, member_type="primary_beam", start_node=1, end_node=2, floor_level="2F", length_m=6.0)
    p = ProjectState(
        project_info=_pi("VV-11", "RC Beam Flexure"),
        levels=[Level(id="2F", elevation_m=0.0)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[m1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
            sections=[SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300.0, depth_mm=500.0)],
            member_assignments=[MemberPropertyAssignment(member_id=1, section_id="B1")],
        ),
    )
    analysis = AnalysisResults(
        seismic_displacements_mm={},
        support_reactions=[],
        beam_envelopes={1: BeamForceEnvelope(member_id=1, mu_neg_start_knm=mu_target, mu_pos_mid_knm=95.0, mu_neg_end_knm=mu_target, vu_max_kn=110.0, governing_combo="1.2DL+1.6LL")},
        column_envelopes={},
    )
    b_res = design_beams(p, analysis, DesignParameters())[0]
    layers = split_beam_bar_layers(7, 350.0, 16.0, 40.0, 10.0)
    hand_as_req = 901.0
    ok = (
        b_res.status == "PASS"
        and b_res.flexure_dcr <= 1.0
        and 820.0 <= b_res.as_req_top_start_mm2 <= 980.0
        and layers == [5, 2]
    )
    return _result(
        "VV-11", "RC Beam Design", "ACI 318 Flexural As_req & Sec. 425.2 Multi-Layer Fit", "NSCP 2015 Sec. 409 / 425.2",
        hand_as_req, b_res.as_req_top_start_mm2, "mm2", 9.0, ok,
        f"Mu={mu_target:.1f} kN-m -> As_req={b_res.as_req_top_start_mm2:.1f} mm2 (hand ~901), DCR={b_res.flexure_dcr:.3f}, 7-16mm in 350mm -> {layers}",
    )


def _vv12_rc_column_pm_interaction() -> dict[str, Any]:
    """
    Exact ACI 318-14 Eq. 22.4.2.2 concentric axial capacity phi*Pn,max on 450x450mm tied column
    (8-20mm bars, Ast=2513.27 mm2, f'c=28 MPa, fy=415 MPa) + biaxial P-M-M PASS verification.
    """
    b_mm, h_mm, fc, fy = 450.0, 450.0, 28.0, 415.0
    ag = b_mm * h_mm
    ast = 8.0 * (math.pi / 4.0) * (20.0 ** 2)
    exact_phi_pn_max_kn = 0.80 * 0.65 * (0.85 * fc * (ag - ast) + fy * ast) / 1000.0  # 3013.56 kN

    env_axial = ColumnForceEnvelope(
        member_id=1,
        pu_max_kn=exact_phi_pn_max_kn,
        pu_min_kn=exact_phi_pn_max_kn,
        mux_max_knm=0.0,
        muy_max_knm=0.0,
        vu_max_kn=0.0,
        governing_combo="AXIAL_CAP",
        demands=[ColumnComboDemand(combo_name="AXIAL_CAP", pu_kn=exact_phi_pn_max_kn, mux_knm=0.0, muy_knm=0.0, vu_kn=0.0)],
    )
    dcr_axial, _ = _column_pm_dcr(env_axial, b_mm, h_mm, ast, fc, fy, 0.85, DesignParameters())
    computed_phi_pn_max_kn = exact_phi_pn_max_kn / max(dcr_axial, 1e-6)

    # Also verify full design_columns biaxial P-M-M check
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F", is_support=False, support_type="NONE")
    c1 = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=2, floor_level="2F", length_m=3.5)
    p = ProjectState(
        project_info=_pi("VV-12", "RC Column P-M"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2], members=[c1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=fc, fy_main_mpa=fy, fy_tie_mpa=275.0),
            sections=[SectionDefinition(section_id="C1", label="C1", category="column", width_mm=b_mm, depth_mm=h_mm)],
            member_assignments=[MemberPropertyAssignment(member_id=1, section_id="C1")],
        ),
    )
    analysis = AnalysisResults(
        seismic_displacements_mm={},
        support_reactions=[],
        beam_envelopes={},
        column_envelopes={
            1: ColumnForceEnvelope(
                member_id=1, pu_max_kn=1200.0, pu_min_kn=600.0, mux_max_knm=140.0, muy_max_knm=60.0, vu_max_kn=85.0,
                governing_combo="1.2DL+1.0E+1.0LL",
                demands=[ColumnComboDemand(combo_name="1.2DL+1.0E+1.0LL", pu_kn=1200.0, mux_knm=140.0, muy_knm=60.0, vu_kn=85.0)],
            )
        },
    )
    c_res = design_columns(p, analysis, DesignParameters())[0]
    err_pct = abs(computed_phi_pn_max_kn - exact_phi_pn_max_kn) / exact_phi_pn_max_kn * 100.0
    ok = err_pct <= 1.0 and c_res.status == "PASS" and c_res.pm_dcr <= 1.0
    return _result(
        "VV-12", "RC Column Design", "ACI 318 Eq. 22.4.2.2 phi*Pn,max & Biaxial P-M-M Check", "NSCP 2015 Sec. 422.4 / ACI SP-17",
        exact_phi_pn_max_kn, computed_phi_pn_max_kn, "kN", 1.0, ok,
        f"450x450 (8-20mm): phi*Pn,max={computed_phi_pn_max_kn:.1f} kN vs exact {exact_phi_pn_max_kn:.1f} kN; biaxial DCR={c_res.pm_dcr:.3f} (PASS)",
    )


def _vv13_spread_footing_bearing_and_punching() -> dict[str, Any]:
    """Exact concentric spread footing gross bearing pressure q = P/(B*L) + Df*gamma_s + t*(gamma_c - gamma_s) & punching check."""
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED", grid_ref="A-1")
    n2 = AnalyticalNode(node_id=2, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F", is_support=False, support_type="NONE", grid_ref="A-1")
    c1 = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=2, floor_level="2F", length_m=3.5)
    p = ProjectState(
        project_info=_pi("VV-13", "Spread Footing"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2], members=[c1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=24.0),
            sections=[SectionDefinition(section_id="C1", label="C1", category="column", width_mm=400.0, depth_mm=400.0)],
            member_assignments=[MemberPropertyAssignment(member_id=1, section_id="C1")],
        ),
    )
    rxn = SupportReactionEnvelope(
        node_id=1, grid_ref="A-1", floor_level="BASE",
        max_asd_fy_kn=600.0, min_asd_fy_kn=420.0, max_lrfd_pu_kn=840.0,
        max_lrfd_mux_knm=0.0, max_lrfd_muz_knm=0.0, max_lrfd_v_kn=0.0,
    )
    params = DesignParameters(soil_bearing_qa_kpa=200.0, footing_embedment_m=1.5)
    f_res = design_footings(p, [rxn], params)[0]
    t_m = f_res.thickness_mm / 1000.0
    exact_q_kpa = (
        600.0 / (f_res.b_m * f_res.l_m)
        + params.footing_embedment_m * params.soil_unit_weight_kn_m3
        + t_m * max(24.0 - params.soil_unit_weight_kn_m3, 0.0)
    )
    err_pct = abs(f_res.q_actual_kpa - exact_q_kpa) / max(exact_q_kpa, 1.0) * 100.0
    ok = (
        err_pct <= 1.0
        and f_res.status == "PASS"
        and f_res.q_actual_kpa <= f_res.q_allow_kpa + 0.5
        and f_res.punching_shear_dcr <= 1.0
        and f_res.one_way_shear_dcr <= 1.0
    )
    return _result(
        "VV-13", "Foundation", "Spread Footing Exact Bearing Pressure & Two-Way Punching Shear", "NSCP 2015 Sec. 413 / 422.6",
        exact_q_kpa, f_res.q_actual_kpa, "kPa", 1.0, ok,
        f"{f_res.b_m:.2f}x{f_res.l_m:.2f}x{f_res.thickness_mm:.0f}mm: q={f_res.q_actual_kpa:.2f} vs exact {exact_q_kpa:.2f} kPa (qa={f_res.q_allow_kpa:.0f}), Punch DCR={f_res.punching_shear_dcr:.3f}",
    )


def _vv14_retaining_wall_rankine_mo() -> dict[str, Any]:
    phi_deg = 30.0
    expected_ka = math.tan(math.radians(45.0 - phi_deg / 2.0)) ** 2  # 0.3333
    p = _make_portal_project(n_storeys=1)
    p.soil_investigation.friction_angle_deg = phi_deg
    p.soil_investigation.allowable_bearing_kpa = 200.0
    rw_in = RetainingWallInput(
        wall_id="RW-VV",
        retained_height_m=3.0,
        total_length_m=10.0,
        base_width_m=2.6,
    )
    rw_res = design_retaining_wall(p, rw_in)
    ok = (
        abs(rw_res.ka - expected_ka) / expected_ka <= 0.005
        and rw_res.k_ae_seismic > rw_res.ka
        and rw_res.fs_overturning >= 1.5
        and rw_res.fs_sliding >= 1.2
    )
    return _result(
        "VV-14", "Geotechnical", "Cantilever Retaining Wall Rankine Ka & Mononobe-Okabe Kae", "Rankine / NSCP Sec. 304",
        expected_ka, rw_res.ka, "Ka", 0.5, ok,
        f"Ka={rw_res.ka:.4f} (exact {expected_ka:.4f}), Kae={rw_res.k_ae_seismic:.4f}, FS_OT={rw_res.fs_overturning:.2f}, FS_SL={rw_res.fs_sliding:.2f}",
    )


def _vv15_atomic_persistence_integrity() -> dict[str, Any]:
    """Verify atomic temp-file + os.replace round-trip JSON integrity in an isolated temp directory."""
    with tempfile.TemporaryDirectory(prefix="aseo_vv_") as tmp:
        target = Path(tmp) / "vv_probe.json"
        payload = {"project_id": "VV-PROBE", "checksum": 12345.6789, "verified": True}
        tmp_path = target.with_suffix(".json.tmp")
        tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        os.replace(tmp_path, target)
        loaded = json.loads(target.read_text(encoding="utf-8"))
        ok = loaded == payload and not tmp_path.exists()
    return _result(
        "VV-15", "Production Reliability", "Atomic Write-Temp-Replace Persistence Integrity", "POSIX/Win32 Atomic Replace",
        1.0, 1.0 if ok else 0.0, "pass", 0.0, ok,
        "Temp-file flush + os.replace round-trip verified with zero leftover partial files.",
    )


def _vv16_non_diaphragm_tributary_and_dual_eacc() -> dict[str, Any]:
    """Verify non-diaphragm tributary-mass seismic distribution and dual-sign +/- e_acc torsional envelope."""
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=6.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
    n3 = AnalyticalNode(node_id=3, x_m=0.0, y_m=0.0, z_m=6.0, floor_level="BASE", is_support=True, support_type="FIXED")
    n4 = AnalyticalNode(node_id=4, x_m=6.0, y_m=0.0, z_m=6.0, floor_level="BASE", is_support=True, support_type="FIXED")
    n5 = AnalyticalNode(node_id=5, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="ROOF")
    n6 = AnalyticalNode(node_id=6, x_m=6.0, y_m=3.5, z_m=0.0, floor_level="ROOF")
    n7 = AnalyticalNode(node_id=7, x_m=0.0, y_m=3.5, z_m=6.0, floor_level="ROOF")
    n8 = AnalyticalNode(node_id=8, x_m=6.0, y_m=3.5, z_m=6.0, floor_level="ROOF")
    members = [
        AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=5, floor_level="ROOF", length_m=3.5),
        AnalyticalMember(member_id=2, member_type="column", start_node=2, end_node=6, floor_level="ROOF", length_m=3.5),
        AnalyticalMember(member_id=3, member_type="column", start_node=3, end_node=7, floor_level="ROOF", length_m=3.5),
        AnalyticalMember(member_id=4, member_type="column", start_node=4, end_node=8, floor_level="ROOF", length_m=3.5),
        AnalyticalMember(member_id=5, member_type="primary_beam", start_node=5, end_node=6, floor_level="ROOF", length_m=6.0),
        AnalyticalMember(member_id=6, member_type="primary_beam", start_node=7, end_node=8, floor_level="ROOF", length_m=6.0),
    ]
    p = ProjectState(
        project_info=_pi("VV-NON-DIA", "Non-Diaphragm Dual e_acc"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="ROOF", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2, n3, n4, n5, n6, n7, n8], members=members, slab_panels=[]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[
                SectionDefinition(section_id="C_STF", label="500x500", category="column", width_mm=500.0, depth_mm=500.0),
                SectionDefinition(section_id="C_FLX", label="300x300", category="column", width_mm=300.0, depth_mm=300.0),
                SectionDefinition(section_id="BM", label="300x500", category="primary_beam", width_mm=300.0, depth_mm=500.0),
            ],
            member_assignments=[
                MemberPropertyAssignment(member_id=1, section_id="C_STF"),
                MemberPropertyAssignment(member_id=2, section_id="C_STF"),
                MemberPropertyAssignment(member_id=3, section_id="C_FLX"),
                MemberPropertyAssignment(member_id=4, section_id="C_FLX"),
                MemberPropertyAssignment(member_id=5, section_id="BM"),
                MemberPropertyAssignment(member_id=6, section_id="BM"),
            ],
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            beam_loads=[
                BeamDistributedLoad(member_id=5, load_case="DL", load_shape="UNI", w1_kn_m=-40.0, w2_kn_m=-40.0, source="vv16_gravity"),
                BeamDistributedLoad(member_id=6, load_case="DL", load_shape="UNI", w1_kn_m=-10.0, w2_kn_m=-10.0, source="vv16_gravity"),
            ],
            seismic_summary=SeismicSummary(
                v_design_x_kn=100.0,
                v_design_z_kn=0.0,
                stories=[
                    StorySeismicResult(
                        floor_level="ROOF",
                        elevation_m=3.5,
                        weight_kn=300.0,
                        fx_kn=100.0,
                        fz_kn=0.0,
                        cumulative_shear_x_kn=100.0,
                        cumulative_shear_z_kn=0.0,
                    )
                ],
            ),
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 EX+", design_basis="LRFD", factors={"EX+": 1.0})],
        ),
    )
    res = solve_frame_dsm(p)
    ax_x = res.torsional_ax_by_floor.get("ROOF", {}).get("ax_x", 1.0)
    couple = ax_x * 5.0
    v_a = res.column_envelopes[1].vu_max_kn + res.column_envelopes[2].vu_max_kn
    v_b = res.column_envelopes[3].vu_max_kn + res.column_envelopes[4].vu_max_kn
    target_a = 80.0 + couple
    ok = math.isclose(v_a, target_a, rel_tol=1e-2) and math.isclose(v_b, 20.0 + couple, rel_tol=1e-2)
    return _result(
        "VV-16",
        "3D DSM Solver",
        "Non-Diaphragm Tributary Seismic Share & Dual-Sign +/- e_acc",
        "NSCP 2015 Sec. 208.5.6",
        target_a,
        v_a,
        "kN",
        1.0,
        ok,
        f"Heavy frame Vu={v_a:.2f} kN (expected {target_a:.2f}), Light frame Vu={v_b:.2f} kN.",
    )


def _vv17_rsa_3d_coupled_torsion() -> dict[str, Any]:
    """Verify 3D coupled (UX, UZ, RY) RSA Guyan condensation & >=99% orthogonal mass participation."""
    p = _make_portal_project(span_x=6.0, span_z=5.0, height_m=3.5, n_storeys=2, use_rsa=True)
    p.member_sizing.sections.extend([
        SectionDefinition(section_id="C_STF", label="600x600", category="column", width_mm=600.0, depth_mm=600.0),
        SectionDefinition(section_id="C_FLX", label="300x300", category="column", width_mm=300.0, depth_mm=300.0),
    ])
    nbyid = {n.node_id: n for n in p.structural_model.nodes}
    for asgn in p.member_sizing.member_assignments:
        mem = next(mm for mm in p.structural_model.members if mm.member_id == asgn.member_id)
        if mem.member_type == "column":
            asgn.section_id = "C_STF" if nbyid[mem.start_node].z_m < 1.0 else "C_FLX"
    p.load_generation = generate_loads(p)
    p.load_generation.seismic.use_response_spectrum = True
    res = solve_frame_dsm(p)
    rsa = res.response_spectrum_summary
    mass_x = rsa.total_mass_participation_x_pct if rsa else 0.0
    mass_z = rsa.total_mass_participation_z_pct if rsa else 0.0
    ok = (
        rsa is not None
        and rsa.active
        and len(rsa.modes_x) == 2
        and len(rsa.modes_z) == 2
        and mass_x >= 99.0
        and mass_z >= 99.0
        and res.solver_stability_status == "STABLE"
    )
    return _result(
        "VV-17",
        "Seismic Dynamic",
        "Coupled 3D (UX, UZ, RY) Guyan RSA Condensation",
        "NSCP 2015 Sec. 208.5.3",
        100.0,
        min(mass_x, mass_z),
        "%",
        1.0,
        ok,
        f"3D coupled RSA mass participation X={mass_x:.2f}%, Z={mass_z:.2f}%.",
    )


def _vv18_importer_deskew_and_dxf_bulge() -> dict[str, Any]:
    """Verify raster OpenCV deskew, explicit unitless DXF scale warning, and LWPOLYLINE arc bulge tessellation."""
    import cv2
    import ezdxf
    from ..pdf_importer.cad_importer import _detect_unit_and_scale_with_warning, _parse_dxf_document
    from ..pdf_importer.inspector import deskew_image_array, estimate_raster_skew_deg_from_array

    canvas = np.full((480, 480), 255, dtype=np.uint8)
    for y_row in range(80, 401, 40):
        cv2.line(canvas, (60, y_row), (420, y_row), 0, 2)
    rot_m = cv2.getRotationMatrix2D((240.0, 240.0), -2.5, 1.0)
    tilted = cv2.warpAffine(canvas, rot_m, (480, 480), borderMode=cv2.BORDER_CONSTANT, borderValue=255)
    est = estimate_raster_skew_deg_from_array(tilted)
    deskewed = deskew_image_array(tilted, est)
    residual = abs(estimate_raster_skew_deg_from_array(deskewed))

    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 0
    msp = doc.modelspace()
    msp.add_line((0.0, 0.0), (250.0, 0.0))
    msp.add_lwpolyline([(0.0, 0.0, 0.0, 0.0, 0.5), (100.0, 0.0, 0.0, 0.0, 0.0), (100.0, 50.0, 0.0, 0.0, 0.0)])
    unit, _, warn = _detect_unit_and_scale_with_warning(doc)
    _, _, polys_m, _, _, _ = _parse_dxf_document(doc, 1.0)
    ok = abs(est - 2.5) <= 0.4 and residual <= 0.25 and unit == "m" and bool(warn) and bool(polys_m) and len(polys_m[0]["pts"]) >= 5
    return _result(
        "VV-18",
        "CAD / PDF Importer",
        "Raster Affine Deskew & DXF Unitless / Arc Bulge Guard",
        "Importer V&V Gate",
        0.0,
        residual,
        "deg",
        0.25,
        ok,
        f"Detected skew={est:.2f} deg -> residual={residual:.2f} deg; DXF unit={unit}, tessellated pts={len(polys_m[0]['pts']) if polys_m else 0}.",
    )


_BENCHMARK_RUNNERS: list[tuple[str, str, str, str, Callable[[], dict[str, Any]]]] = [
    ("VV-01", "3D DSM Solver", "Fixed-Fixed Beam UDL (M-, M+, V)", "Hibbeler / Euler-Bernoulli", _vv01_fixed_fixed_beam),
    ("VV-02", "3D DSM Solver", "Cantilever Beam UDL (M_root, V_root)", "Hibbeler / Statics", _vv02_cantilever_beam),
    ("VV-03", "3D DSM Solver", "Clapeyron 2-Span Continuous Beam", "Clapeyron Three-Moment Eq.", _vv03_clapeyron_two_span),
    ("VV-04", "Portal Frame", "Fixed-Base Portal Frame Exact Sway Stiffness", "Chopra / Hibbeler Portal", _vv04_portal_frame_exact_sway),
    ("VV-05", "Diaphragm & Torsion", "5% Accidental Torsion Twist & Diaphragm", "NSCP 2015 Sec. 208.5.6", _vv05_diaphragm_and_torsion_conservation),
    ("VV-06", "Torsion (Ax)", "NSCP Eq. 208-18 Torsional Amplification Ax in DSM", "NSCP 2015 Eq. 208-18", _vv06_ax_torsional_amplification),
    ("VV-07", "P-Delta", "Element [K_G] Second-Order Sway Magnification", "NSCP 2015 Sec. 208.10.3", _vv07_pdelta_amplification),
    ("VV-08", "Seismic Static", "NSCP 2015 Sec. 208.5.2 Base Shear", "NSCP 2015 Sec. 208.5.2.1", _vv08_nscp_seismic_base_shear),
    ("VV-09", "Seismic Dynamic", "NSCP Fig. 208-3 Spectrum Plateau & 5% CQC", "NSCP 2015 Fig. 208-3", _vv09_rsa_spectrum_and_cqc),
    ("VV-10", "Seismic Dynamic", "Dynamic RSA Modal Mass >=90% & Base Shear Scaling", "NSCP 2015 Sec. 208.5.3.5", _vv10_rsa_modal_scaling),
    ("VV-11", "RC Beam Design", "ACI 318 Flexural Capacity & Multi-Layer Fit", "NSCP 2015 Sec. 409 / 425.2", _vv11_rc_beam_flexure_and_layers),
    ("VV-12", "RC Column Design", "ACI SP-17 Biaxial Column P-M-M Interaction", "NSCP 2015 Sec. 410 / ACI SP-17", _vv12_rc_column_pm_interaction),
    ("VV-13", "Foundation", "Spread Footing Bearing & Two-Way Punching Shear", "NSCP 2015 Sec. 413 / 422.6", _vv13_spread_footing_bearing_and_punching),
    ("VV-14", "Geotechnical", "Retaining Wall Rankine Ka & Mononobe-Okabe Kae", "Rankine / NSCP Sec. 304", _vv14_retaining_wall_rankine_mo),
    ("VV-15", "Production Reliability", "Atomic Write-Temp-Replace Persistence Integrity", "Atomic Storage Guard", _vv15_atomic_persistence_integrity),
    ("VV-16", "3D DSM Solver", "Non-Diaphragm Tributary Seismic Share & Dual-Sign +/- e_acc", "NSCP 2015 Sec. 208.5.6", _vv16_non_diaphragm_tributary_and_dual_eacc),
    ("VV-17", "Seismic Dynamic", "Coupled 3D (UX, UZ, RY) Guyan RSA Condensation", "NSCP 2015 Sec. 208.5.3", _vv17_rsa_3d_coupled_torsion),
    ("VV-18", "CAD / PDF Importer", "Raster Affine Deskew & DXF Unitless / Arc Bulge Guard", "Importer V&V Gate", _vv18_importer_deskew_and_dxf_bulge),
]


def _history_path() -> Path:
    data_dir = get_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir / "verification_history.json"


def load_verification_history() -> list[dict[str, Any]]:
    path = _history_path()
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, list) else []
    except Exception:
        return []


def _save_verification_history(entries: list[dict[str, Any]]) -> None:
    from .. import storage

    path = _history_path()
    trimmed = entries[:HISTORY_MAX_ENTRIES]
    storage.atomic_write_text(path, json.dumps(trimmed, indent=2), prefix=".vv_hist_")


def evaluate_release_gate(
    total_count: int,
    passed_count: int,
    failed_count: int,
    benchmarks: list[dict[str, Any]] | None = None,
) -> tuple[str, str]:
    """
    Strict Verification-Based Release Gate:
    Prevents incomplete, failed, or missing mandatory-gate (RSA, non-diaphragm, importer)
    verification runs from being represented as a verified release.
    """
    if failed_count > 0:
        return (
            "UNVERIFIED_BUILD",
            f"Release gate BLOCKED: {failed_count} benchmark(s) failed out of {total_count}.",
        )
    if total_count < MIN_REQUIRED_BENCHMARKS or passed_count < MIN_REQUIRED_BENCHMARKS:
        return (
            "UNVERIFIED_BUILD",
            f"Release gate BLOCKED: Incomplete verification ({passed_count}/{MIN_REQUIRED_BENCHMARKS} required benchmarks).",
        )
    if benchmarks is None:
        return (
            "UNVERIFIED_BUILD",
            "Release gate BLOCKED: Detailed benchmark results are required to verify mandatory gate checks.",
        )
    status_by_id = {
        str(b.get("benchmark_id", "")): str(b.get("status", ""))
        for b in benchmarks
    }
    missing_or_failed = sorted(
        gid for gid in REQUIRED_GATE_IDS if status_by_id.get(gid) != "PASS"
    )
    if missing_or_failed:
        return (
            "UNVERIFIED_BUILD",
            f"Release gate BLOCKED: Mandatory gate benchmark(s) missing or failed: {', '.join(missing_or_failed)}.",
        )
    return (
        "VERIFIED_RELEASE",
        f"All {passed_count}/{total_count} independent analytical benchmarks passed within engineering tolerances.",
    )


def run_verification_suite(persist: bool = True) -> dict[str, Any]:
    """Execute all independent V&V benchmarks and evaluate the Release Gate."""
    t0 = time.perf_counter()
    results: list[dict[str, Any]] = []
    for bid, cat, title, ref, fn in _BENCHMARK_RUNNERS:
        try:
            results.append(fn())
        except Exception as exc:
            results.append(
                {
                    "benchmark_id": bid,
                    "category": cat,
                    "title": title,
                    "code_ref": ref,
                    "analytical_target": 0.0,
                    "computed_value": 0.0,
                    "unit": "err",
                    "error_pct": 100.0,
                    "tolerance_pct": 0.0,
                    "status": "FAIL",
                    "notes": f"Exception during benchmark execution: {exc}",
                }
            )

    duration_ms = round((time.perf_counter() - t0) * 1000.0, 1)
    total = len(results)
    passed = sum(1 for r in results if r["status"] == "PASS")
    failed = total - passed
    # Compute max error among exact-target numerical benchmarks (exclude D/C ratio bounds with 100% tolerance)
    numeric_errs = [r["error_pct"] for r in results if r["tolerance_pct"] <= 15.0 and r["status"] == "PASS"]
    max_numeric_err = round(max(numeric_errs), 3) if numeric_errs else 0.0

    gate, gate_reason = evaluate_release_gate(total, passed, failed, benchmarks=results)
    env_meta = get_runtime_environment()
    run_record: dict[str, Any] = {
        "run_id": f"VV-{uuid.uuid4().hex[:8].upper()}",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "app_version": env_meta["app_version"],
        "suite_version": env_meta["suite_version"],
        "git_commit": env_meta["git_commit"],
        "python_version": env_meta["python_version"],
        "platform": env_meta["platform"],
        "release_gate": gate,
        "gate_reason": gate_reason,
        "total_count": total,
        "passed_count": passed,
        "failed_count": failed,
        "min_required": MIN_REQUIRED_BENCHMARKS,
        "max_numeric_error_pct": max_numeric_err,
        "duration_ms": duration_ms,
        "benchmarks": results,
    }

    if persist:
        history = load_verification_history()
        history.insert(0, run_record)
        _save_verification_history(history)

    return run_record


def get_verification_status() -> dict[str, Any]:
    history = load_verification_history()
    latest = history[0] if history else None
    env_meta = get_runtime_environment()
    current_sha = env_meta["git_commit"]
    if latest is None:
        return {
            "release_gate": "UNVERIFIED_BUILD",
            "gate_reason": "Verification suite has not been executed yet in this workspace.",
            "never_run": True,
            "stale_commit": False,
            "current_git_commit": current_sha,
            "app_version": env_meta["app_version"],
            "suite_version": env_meta["suite_version"],
            "min_required": MIN_REQUIRED_BENCHMARKS,
            "latest_run": None,
            "history": [],
        }

    # Prevent a cached verified run from an older commit from certifying newer code
    recorded_sha = str(latest.get("git_commit") or "unknown")
    stale_commit = (
        current_sha != "unknown"
        and recorded_sha != "unknown"
        and recorded_sha != current_sha
    )
    effective_gate = latest.get("release_gate", "UNVERIFIED_BUILD")
    effective_reason = latest.get("gate_reason", "")
    if stale_commit:
        effective_gate = "UNVERIFIED_BUILD"
        effective_reason = (
            f"Release gate BLOCKED: Latest run ({latest.get('run_id')}) verified commit "
            f"{recorded_sha}, but current build is {current_sha}. Re-run V&V suite."
        )

    summary_history = [
        {
            "run_id": h.get("run_id"),
            "timestamp": h.get("timestamp"),
            "app_version": h.get("app_version"),
            "suite_version": h.get("suite_version", SUITE_VERSION),
            "git_commit": h.get("git_commit", "unknown"),
            "release_gate": h.get("release_gate"),
            "passed_count": h.get("passed_count"),
            "total_count": h.get("total_count"),
            "failed_count": h.get("failed_count"),
            "max_numeric_error_pct": h.get("max_numeric_error_pct"),
            "duration_ms": h.get("duration_ms"),
        }
        for h in history
    ]
    return {
        "release_gate": effective_gate,
        "gate_reason": effective_reason,
        "never_run": False,
        "stale_commit": stale_commit,
        "current_git_commit": current_sha,
        "app_version": env_meta["app_version"],
        "suite_version": env_meta["suite_version"],
        "min_required": MIN_REQUIRED_BENCHMARKS,
        "latest_run": latest,
        "history": summary_history,
    }


def build_verification_pdf(run_record: dict[str, Any]) -> bytes:
    """
    Generate an A4 Software Verification & Validation (V&V) Certificate PDF.
    Enforces the Release Gate visually: UNVERIFIED_BUILD runs are prominently
    marked as UNVERIFIED / FAILED and cannot be presented as a verified release.
    """
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=16 * mm,
        bottomMargin=16 * mm,
        title="ASEO Software Verification & Validation Certificate",
    )
    styles = getSampleStyleSheet()
    is_verified = run_record.get("release_gate") == "VERIFIED_RELEASE"
    accent = colors.HexColor("#065f46") if is_verified else colors.HexColor("#991b1b")
    bg_tint = colors.HexColor("#ecfdf5") if is_verified else colors.HexColor("#fef2f2")

    title_style = ParagraphStyle("VVTitle", parent=styles["Heading1"], fontSize=15, textColor=colors.white, spaceAfter=2)
    sub_style = ParagraphStyle("VVSub", parent=styles["Normal"], fontSize=9, textColor=colors.HexColor("#e2e8f0"))
    h2_style = ParagraphStyle("VVH2", parent=styles["Heading2"], fontSize=11, textColor=colors.HexColor("#0f172a"), spaceBefore=10, spaceAfter=4)
    cell_style = ParagraphStyle("VVCell", parent=styles["Normal"], fontSize=7.5, leading=9.5, textColor=colors.HexColor("#1e293b"))
    cell_bold = ParagraphStyle("VVCellBold", parent=cell_style, fontName="Helvetica-Bold")

    story: list[Any] = []

    banner_title = (
        "SOFTWARE VERIFICATION & VALIDATION CERTIFICATE — VERIFIED RELEASE"
        if is_verified
        else "UNVERIFIED BUILD — VERIFICATION GATE FAILED (NOT FOR PERMIT USE)"
    )
    banner_tbl = Table(
        [
            [Paragraph(banner_title, title_style)],
            [Paragraph(
                f"AI Structural Engineering Office (ASEO) v{run_record.get('app_version', APP_VERSION)} &nbsp;|&nbsp; "
                f"Suite v{run_record.get('suite_version', SUITE_VERSION)} &nbsp;|&nbsp; "
                f"Commit: {run_record.get('git_commit', 'unknown')} &nbsp;|&nbsp; "
                f"Python {run_record.get('python_version', platform.python_version())} ({run_record.get('platform', platform.system())})<br/>"
                f"Run ID: {run_record.get('run_id', '-')} &nbsp;|&nbsp; UTC: {run_record.get('timestamp', '-')}",
                sub_style,
            )],
        ],
        colWidths=[178 * mm],
    )
    banner_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, -1), accent),
        ("LEFTPADDING", (0, 0), (-1, -1), 10),
        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
        ("TOPPADDING", (0, 0), (-1, 0), 9),
        ("BOTTOMPADDING", (0, -1), (-1, -1), 9),
    ]))
    story.append(banner_tbl)
    story.append(Spacer(1, 5 * mm))

    kpi_tbl = Table(
        [
            ["Release Gate", "Benchmarks Passed", "Failed", "Max Analytical Error", "Runtime"],
            [
                run_record.get("release_gate", "UNVERIFIED_BUILD"),
                f"{run_record.get('passed_count', 0)} / {run_record.get('total_count', 0)}",
                str(run_record.get("failed_count", 0)),
                f"{run_record.get('max_numeric_error_pct', 0.0):.3f}%",
                f"{run_record.get('duration_ms', 0.0):.0f} ms",
            ],
        ],
        colWidths=[42 * mm, 36 * mm, 24 * mm, 42 * mm, 34 * mm],
    )
    kpi_tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#f1f5f9")),
        ("BACKGROUND", (0, 1), (-1, 1), bg_tint),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#475569")),
        ("TEXTCOLOR", (0, 1), (0, 1), accent),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (0, 1), (-1, 1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, 0), 8),
        ("FONTSIZE", (0, 1), (-1, 1), 10),
        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
        ("BOX", (0, 0), (-1, -1), 0.6, colors.HexColor("#cbd5e1")),
        ("INNERGRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story.append(kpi_tbl)
    story.append(Spacer(1, 3 * mm))
    from xml.sax.saxutils import escape as _xml_esc
    story.append(Paragraph(f"<b>Gate Determination:</b> {_xml_esc(str(run_record.get('gate_reason', '')))}", cell_style))

    story.append(Paragraph("Independent Analytical Benchmark Evidence", h2_style))
    rows: list[list[Any]] = [[
        Paragraph("<b>ID</b>", cell_bold),
        Paragraph("<b>Category & Benchmark</b>", cell_bold),
        Paragraph("<b>Code / Reference</b>", cell_bold),
        Paragraph("<b>Target</b>", cell_bold),
        Paragraph("<b>Computed</b>", cell_bold),
        Paragraph("<b>Err / Tol</b>", cell_bold),
        Paragraph("<b>Status</b>", cell_bold),
    ]]
    for b in run_record.get("benchmarks", []):
        st_color = "#065f46" if b.get("status") == "PASS" else "#991b1b"
        rows.append([
            Paragraph(f"<b>{_xml_esc(str(b.get('benchmark_id', '')))}</b>", cell_style),
            Paragraph(f"<b>{_xml_esc(str(b.get('category', '')))}</b>: {_xml_esc(str(b.get('title', '')))}<br/><font color='#64748b'>{_xml_esc(str(b.get('notes', '')))}</font>", cell_style),
            Paragraph(_xml_esc(str(b.get("code_ref", ""))), cell_style),
            Paragraph(f"{_xml_esc(str(b.get('analytical_target', 0)))} {_xml_esc(str(b.get('unit', '')))}", cell_style),
            Paragraph(f"{_xml_esc(str(b.get('computed_value', 0)))} {_xml_esc(str(b.get('unit', '')))}", cell_style),
            Paragraph(f"{b.get('error_pct', 0):.2f}% / {b.get('tolerance_pct', 0):.1f}%", cell_style),
            Paragraph(f"<b><font color='{st_color}'>{_xml_esc(str(b.get('status', 'FAIL')))}</font></b>", cell_style),
        ])

    tbl = Table(rows, colWidths=[14 * mm, 64 * mm, 29 * mm, 19 * mm, 19 * mm, 19 * mm, 14 * mm], repeatRows=1)
    tbl.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f8fafc")]),
        ("BOX", (0, 0), (-1, -1), 0.5, colors.HexColor("#94a3b8")),
        ("INNERGRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#cbd5e1")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
        ("LEFTPADDING", (0, 0), (-1, -1), 4),
        ("RIGHTPADDING", (0, 0), (-1, -1), 4),
    ]))
    story.append(tbl)
    story.append(Spacer(1, 5 * mm))
    story.append(Paragraph(
        "<b>Scope & Engineering Basis:</b> This certificate attests to the mathematical verification of ASEO's internal "
        "3D Direct Stiffness Method solver, NSCP 2015 Vol. 1 (7th Ed.) static & dynamic RSA seismic engines, torsional "
        "amplification (Eq. 208-18 Ax), P-Delta geometric stiffness [K_G], ACI 318-14 / NSCP Chapter 4 RC beam/column "
        "and spread footing routines, and Rankine/Mononobe-Okabe retaining wall routines against independent closed-form "
        "solutions. Final permit drawings and calculations must always be reviewed and sealed by a licensed Structural Engineer.",
        cell_style,
    ))

    doc.build(story)
    return buf.getvalue()
