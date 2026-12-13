from __future__ import annotations

import math
from typing import Callable

from backend.app.design.bar_callouts import BarGroupSpec, layout_beam_bar_rows, parse_bar_groups
from backend.app.design.foundation_suite import design_combined_footings
from backend.app.design.rc_design import (
    _column_pm_envelope_points,
    design_beams,
    design_columns,
    design_footings,
)
from backend.app.design.response_spectrum import (
    cqc_combine_matrix,
    cqc_correlation,
    nscp2015_spectral_accel_g,
    solve_condensed_modal_rsa,
)
from backend.app.design.retaining_wall import _select_rebar_callout, design_retaining_wall
from backend.app.design.solver import (
    AnalysisResults,
    BeamForceEnvelope,
    ColumnComboDemand,
    ColumnForceEnvelope,
    solve_frame_dsm,
)
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.models import (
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
    StructuralModelState,
    SupportReactionEnvelope,
)
from backend.app.sizing.engine import auto_size_members

from .common import BenchmarkResult, MetricResult, compare_metric, summarize_benchmark_status

import numpy as np


def _pi(pid: str, name: str, fc: float = 28.0, fy: float = 415.0) -> ProjectInfo:
    return ProjectInfo(
        project_id=pid,
        project_name=name,
        materials={"fc_mpa": fc, "fy_mpa": fy, "concrete_density_kn_m3": 24.0},
    )


def _rect_props(b_mm: float = 300.0, h_mm: float = 500.0, fc_mpa: float = 28.0) -> tuple[float, float]:
    mat = MaterialProperties(fc_mpa=fc_mpa, fy_main_mpa=415.0, density_kn_m3=1e-6)
    e_kn_m2 = mat.ec_kn_m2
    iz = (b_mm / 1000.0) * ((h_mm / 1000.0) ** 3) / 12.0
    return e_kn_m2, iz


def _run_beam_project(
    pid: str,
    spans_m: list[float],
    support_types: list[str],
    loads: list[BeamDistributedLoad],
    b_mm: float = 300.0,
    h_mm: float = 500.0,
    fc_mpa: float = 28.0,
) -> tuple[ProjectState, AnalysisResults]:
    from backend.app.models import SizingOptions

    nodes: list[AnalyticalNode] = []
    members: list[AnalyticalMember] = []
    asgn: list[MemberPropertyAssignment] = []
    x = 0.0
    for idx, st in enumerate(support_types, start=1):
        nodes.append(
            AnalyticalNode(
                node_id=idx,
                x_m=round(x, 6),
                y_m=0.0,
                z_m=0.0,
                floor_level="2F",
                is_support=(st != "NONE"),
                support_type=st,  # type: ignore[arg-type]
            )
        )
        if idx <= len(spans_m):
            L = spans_m[idx - 1]
            members.append(
                AnalyticalMember(
                    member_id=idx,
                    member_type="primary_beam",
                    start_node=idx,
                    end_node=idx + 1,
                    floor_level="2F",
                    length_m=L,
                )
            )
            asgn.append(MemberPropertyAssignment(member_id=idx, section_id="B1"))
            x += L

    p = ProjectState(
        project_info=_pi(pid, pid, fc=fc_mpa),
        levels=[Level(id="2F", elevation_m=0.0)],
        columns=[],
        structural_model=StructuralModelState(nodes=nodes, members=members),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=fc_mpa, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=b_mm, depth_mm=h_mm)],
            member_assignments=asgn,
            options=SizingOptions(include_cracked_modifiers=False),
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            beam_loads=loads,
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 DL", design_basis="LRFD", factors={"DL": 1.0})],
        ),
    )
    # Textbook closed-form beam benchmarks compare against Euler-Bernoulli theory
    return p, solve_frame_dsm(p, include_shear_deformation=False)


def _res_to_dict(res_metrics: list[MetricResult], model_id: str, name: str, category: str, notes: list[str] | None = None) -> BenchmarkResult:
    status, max_abs = summarize_benchmark_status(res_metrics)
    return BenchmarkResult(
        model_id=model_id,
        tier=1,
        name=name,
        category=category,
        status=status,
        max_abs_diff_pct=max_abs,
        metrics=res_metrics,
        notes=notes or [],
    )


# ---------------------------------------------------------------------------
# 12 Analytical Beam Models (T1-01 .. T1-12)
# ---------------------------------------------------------------------------

def _t1_01() -> BenchmarkResult:
    L, w = 4.0, 15.0
    p, res = _run_beam_project(
        "T1-01",
        [L],
        ["FIXED", "NONE"],
        [BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="t1")],
    )
    e_mod, iz = _rect_props()
    env = res.beam_envelopes[1]
    rxn = res.support_reactions[0]
    disp_tip = abs(res.case_displacements_mm["DL"][2][1])
    metrics = [
        compare_metric("Support Moment M-", w * L * L / 2.0, env.mu_neg_start_knm, "kN·m", 0.1),
        compare_metric("Support Shear V", w * L, env.vu_max_kn, "kN", 0.1),
        compare_metric("Support Reaction Ry", w * L, rxn.max_lrfd_pu_kn, "kN", 0.1),
        compare_metric("Tip Deflection |dy|", (w * (L ** 4) / (8.0 * e_mod * iz)) * 1000.0, disp_tip, "mm", 0.1),
    ]
    return _res_to_dict(metrics, "T1-01", "Cantilever Beam — Full UDL", "Analytical Beams")


def _t1_02() -> BenchmarkResult:
    from backend.app.models import SizingOptions, StoryWindResult, WindSummary

    # Vertical cantilever under lateral tip load WX+ = P -> M_base = P*H, V = P, disp = P*H^3/(3*EI)
    H, P = 4.0, 25.0
    b_mm, h_mm = 300.0, 400.0
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=0.0, y_m=H, z_m=0.0, floor_level="2F")
    c1 = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=2, floor_level="GF", length_m=H)
    p = ProjectState(
        project_info=_pi("T1-02", "Cantilever Tip Load"),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=H)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2], members=[c1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[SectionDefinition(section_id="C1", label="C1", category="column", width_mm=b_mm, depth_mm=h_mm)],
            member_assignments=[MemberPropertyAssignment(member_id=1, section_id="C1")],
            options=SizingOptions(include_cracked_modifiers=False),
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 WX+", design_basis="LRFD", factors={"WX+": 1.0})],
        ),
    )
    p.load_generation.wind_summary = WindSummary(
        base_shear_x_kn=P,
        stories=[StoryWindResult(floor_level="2F", elevation_m=H, kz=1.0, qz_kpa=1.0, fx_kn=P, fz_kn=0.0)],
    )
    # Textbook cantilever tip deflection P*H^3/(3*E*I) is Euler-Bernoulli
    res = solve_frame_dsm(p, include_shear_deformation=False)
    e_mod, iz = _rect_props(b_mm=b_mm, h_mm=h_mm)
    col = res.column_envelopes[1]
    disp_top = abs(res.case_displacements_mm["WX+"][2][0])
    metrics = [
        compare_metric("Base Moment Mux", P * H, col.mux_max_knm, "kN·m", 0.1),
        compare_metric("Base Shear Vu", P, col.vu_max_kn, "kN", 0.1),
        compare_metric("Tip Sway dx", (P * (H ** 3) / (3.0 * e_mod * iz)) * 1000.0, disp_top, "mm", 0.1),
    ]
    return _res_to_dict(metrics, "T1-02", "Cantilever Column — Tip Point Load", "Analytical Beams")


def _t1_03() -> BenchmarkResult:
    L, w = 6.0, 20.0
    _, res = _run_beam_project(
        "T1-03",
        [L],
        ["PINNED", "PINNED"],
        [BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="t1")],
    )
    env = res.beam_envelopes[1]
    rxn = {r.node_id: r for r in res.support_reactions}
    metrics = [
        compare_metric("Midspan Moment M+", w * L * L / 8.0, env.mu_pos_mid_knm, "kN·m", 0.1),
        compare_metric("End Shear V", w * L / 2.0, env.vu_max_kn, "kN", 0.1),
        compare_metric("Left Reaction Ry1", w * L / 2.0, rxn[1].max_lrfd_pu_kn, "kN", 0.1),
        compare_metric("Right Reaction Ry2", w * L / 2.0, rxn[2].max_lrfd_pu_kn, "kN", 0.1),
    ]
    return _res_to_dict(metrics, "T1-03", "Simply Supported Beam — Full UDL", "Analytical Beams")


def _t1_04() -> BenchmarkResult:
    L, w = 6.0, 20.0
    _, res = _run_beam_project(
        "T1-04",
        [L],
        ["FIXED", "FIXED"],
        [BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="t1")],
    )
    env = res.beam_envelopes[1]
    metrics = [
        compare_metric("End Moment M- Start", w * L * L / 12.0, env.mu_neg_start_knm, "kN·m", 0.1),
        compare_metric("End Moment M- End", w * L * L / 12.0, env.mu_neg_end_knm, "kN·m", 0.1),
        compare_metric("Midspan Moment M+", w * L * L / 24.0, env.mu_pos_mid_knm, "kN·m", 0.1),
        compare_metric("Support Shear V", w * L / 2.0, env.vu_max_kn, "kN", 0.1),
    ]
    return _res_to_dict(metrics, "T1-04", "Fixed-Fixed Beam — Full UDL", "Analytical Beams")


def _t1_05() -> BenchmarkResult:
    L, w = 5.0, 24.0
    _, res = _run_beam_project(
        "T1-05",
        [L],
        ["FIXED", "PINNED"],
        [BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="t1")],
    )
    env = res.beam_envelopes[1]
    rxn = {r.node_id: r for r in res.support_reactions}
    metrics = [
        compare_metric("Fixed Support Moment M-", w * L * L / 8.0, env.mu_neg_start_knm, "kN·m", 0.1),
        compare_metric("Positive Span Moment M+", 9.0 * w * L * L / 128.0, env.mu_pos_mid_knm, "kN·m", 0.1),
        compare_metric("Fixed Support Shear V", 5.0 * w * L / 8.0, env.vu_max_kn, "kN", 0.1),
        compare_metric("Pinned Prop Reaction R2", 3.0 * w * L / 8.0, rxn[2].max_lrfd_pu_kn, "kN", 0.1),
    ]
    return _res_to_dict(metrics, "T1-05", "Propped Cantilever Beam — Full UDL", "Analytical Beams")


def _t1_06() -> BenchmarkResult:
    L, w = 6.0, 18.0
    _, res = _run_beam_project(
        "T1-06",
        [L, L],
        ["PINNED", "PINNED", "PINNED"],
        [
            BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="t1"),
            BeamDistributedLoad(member_id=2, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="t1"),
        ],
    )
    e1 = res.beam_envelopes[1]
    rxn = {r.node_id: r for r in res.support_reactions}
    metrics = [
        compare_metric("Interior Support Moment M_B", w * L * L / 8.0, e1.mu_neg_end_knm, "kN·m", 0.1),
        compare_metric("Max Positive Span Moment M+", 9.0 * w * L * L / 128.0, e1.mu_pos_mid_knm, "kN·m", 0.1),
        compare_metric("Exterior Reaction R_A", 3.0 * w * L / 8.0, rxn[1].max_lrfd_pu_kn, "kN", 0.1),
        compare_metric("Interior Reaction R_B", 10.0 * w * L / 8.0, rxn[2].max_lrfd_pu_kn, "kN", 0.1),
    ]
    return _res_to_dict(metrics, "T1-06", "2-Span Continuous Beam — Equal UDL", "Analytical Beams")


def _t1_07() -> BenchmarkResult:
    L, w = 5.0, 20.0
    _, res = _run_beam_project(
        "T1-07",
        [L, L, L],
        ["PINNED", "PINNED", "PINNED", "PINNED"],
        [
            BeamDistributedLoad(member_id=i, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="t1")
            for i in (1, 2, 3)
        ],
    )
    e1 = res.beam_envelopes[1]
    e2 = res.beam_envelopes[2]
    rxn = {r.node_id: r for r in res.support_reactions}
    metrics = [
        compare_metric("Interior Support Moment M_B", 0.10 * w * L * L, e1.mu_neg_end_knm, "kN·m", 0.1),
        compare_metric("End Span M+", 0.08 * w * L * L, e1.mu_pos_mid_knm, "kN·m", 0.1),
        compare_metric("Center Span M+", 0.025 * w * L * L, e2.mu_pos_mid_knm, "kN·m", 0.1),
        compare_metric("Exterior Reaction R_A", 0.40 * w * L, rxn[1].max_lrfd_pu_kn, "kN", 0.1),
        compare_metric("Interior Reaction R_B", 1.10 * w * L, rxn[2].max_lrfd_pu_kn, "kN", 0.1),
    ]
    return _res_to_dict(metrics, "T1-07", "3-Span Continuous Beam — Equal UDL", "Analytical Beams")


def _t1_08() -> BenchmarkResult:
    L, w = 5.0, 22.0
    _, res = _run_beam_project(
        "T1-08",
        [L, L, L, L],
        ["PINNED", "PINNED", "PINNED", "PINNED", "PINNED"],
        [
            BeamDistributedLoad(member_id=i, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="t1")
            for i in (1, 2, 3, 4)
        ],
    )
    e1 = res.beam_envelopes[1]
    e2 = res.beam_envelopes[2]
    rxn = {r.node_id: r for r in res.support_reactions}
    metrics = [
        compare_metric("First Interior Support M_B", (3.0 / 28.0) * w * L * L, e1.mu_neg_end_knm, "kN·m", 0.1),
        compare_metric("Center Support M_C", (1.0 / 14.0) * w * L * L, e2.mu_neg_end_knm, "kN·m", 0.1),
        compare_metric("Exterior Reaction R_A", (11.0 / 28.0) * w * L, rxn[1].max_lrfd_pu_kn, "kN", 0.1),
        compare_metric("Center Reaction R_C", (26.0 / 28.0) * w * L, rxn[3].max_lrfd_pu_kn, "kN", 0.1),
    ]
    return _res_to_dict(metrics, "T1-08", "4-Span Continuous Beam — Equal UDL", "Analytical Beams")


def _t1_09() -> BenchmarkResult:
    # Simply supported triangular load w(x) = w0 * x / L -> x0 = L / sqrt(3), M_max = w0*L^2 / (9*sqrt(3))
    L, w0 = 6.0, 30.0
    _, res = _run_beam_project(
        "T1-09",
        [L],
        ["PINNED", "PINNED"],
        [BeamDistributedLoad(member_id=1, load_case="DL", load_shape="TRAP", d1_m=0.0, d2_m=L, w1_kn_m=0.0, w2_kn_m=-w0, source="t1")],
    )
    env = res.beam_envelopes[1]
    rxn = {r.node_id: r for r in res.support_reactions}
    m_exact = (w0 * L * L) / (9.0 * math.sqrt(3.0))
    metrics = [
        compare_metric("Exact Zero-Shear Moment M+", m_exact, env.mu_pos_mid_knm, "kN·m", 0.1),
        compare_metric("Left Reaction w0*L/6", w0 * L / 6.0, rxn[1].max_lrfd_pu_kn, "kN", 0.1),
        compare_metric("Right Reaction w0*L/3", w0 * L / 3.0, rxn[2].max_lrfd_pu_kn, "kN", 0.1),
        compare_metric("Max Shear V", w0 * L / 3.0, env.vu_max_kn, "kN", 0.1),
    ]
    return _res_to_dict(metrics, "T1-09", "Simply Supported Triangular Load — Exact M+", "Analytical Beams")


def _t1_10() -> BenchmarkResult:
    # Partial UDL w=32 kN/m over [1.0, 4.0] on L=6.0 m simply supported span
    L, a, b, w = 6.0, 1.0, 4.0, 32.0
    _, res = _run_beam_project(
        "T1-10",
        [L],
        ["PINNED", "PINNED"],
        [BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", d1_m=a, d2_m=b, w1_kn_m=-w, w2_kn_m=-w, source="t1")],
    )
    tot = w * (b - a)
    x_bar = 0.5 * (a + b)
    r2 = tot * x_bar / L
    r1 = tot - r2
    x0 = a + r1 / w
    m_exact = r1 * x0 - 0.5 * w * ((x0 - a) ** 2)
    env = res.beam_envelopes[1]
    rxn = {r.node_id: r for r in res.support_reactions}
    metrics = [
        compare_metric("Exact Peak Moment M+", m_exact, env.mu_pos_mid_knm, "kN·m", 0.1),
        compare_metric("Left Reaction R1", r1, rxn[1].max_lrfd_pu_kn, "kN", 0.1),
        compare_metric("Right Reaction R2", r2, rxn[2].max_lrfd_pu_kn, "kN", 0.1),
        compare_metric("Max Shear V", max(r1, r2), env.vu_max_kn, "kN", 0.1),
    ]
    return _res_to_dict(metrics, "T1-10", "Simply Supported Partial UDL [1m, 4m]", "Analytical Beams")


def _t1_11() -> BenchmarkResult:
    # Symmetric trapezoidal slab load on 6m span: triangle [0,2] 0->24, uniform [2,4] 24, triangle [4,6] 24->0
    L, w = 6.0, 24.0
    _, res = _run_beam_project(
        "T1-11",
        [L],
        ["PINNED", "PINNED"],
        [
            BeamDistributedLoad(member_id=1, load_case="DL", load_shape="TRAP", d1_m=0.0, d2_m=2.0, w1_kn_m=0.0, w2_kn_m=-w, source="t1"),
            BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", d1_m=2.0, d2_m=4.0, w1_kn_m=-w, w2_kn_m=-w, source="t1"),
            BeamDistributedLoad(member_id=1, load_case="DL", load_shape="TRAP", d1_m=4.0, d2_m=6.0, w1_kn_m=-w, w2_kn_m=0.0, source="t1"),
        ],
    )
    # Half-span load = 0.5*2*24 + 1*24 = 48 kN; centroid from midspan = (24*(1 + 2/3) + 24*0.5)/48
    r_half = 48.0
    m_mid = r_half * 3.0 - 24.0 * (1.0 + 2.0 / 3.0) - 24.0 * 0.5
    env = res.beam_envelopes[1]
    metrics = [
        compare_metric("Midspan Moment M+", m_mid, env.mu_pos_mid_knm, "kN·m", 0.1),
        compare_metric("End Shear V", r_half, env.vu_max_kn, "kN", 0.1),
    ]
    return _res_to_dict(metrics, "T1-11", "Simply Supported Sym. Trapezoidal Load", "Analytical Beams")


def _t1_12() -> BenchmarkResult:
    # Fixed-fixed beam with symmetric partial UDL w=20 kN/m over [L/4, 3L/4] (L=6m)
    L, w = 6.0, 20.0
    a = 0.25 * L
    b = 0.75 * L
    _, res = _run_beam_project(
        "T1-12",
        [L],
        ["FIXED", "FIXED"],
        [BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", d1_m=a, d2_m=b, w1_kn_m=-w, w2_kn_m=-w, source="t1")],
    )
    # Exact M_fixed by integrating int_a^b w*x*(L-x)^2/L^2 dx
    # For symmetric [L/4, 3L/4]: M_end = (11/192)*w*L^2, R = w*L/4, M_mid = R*(L/2) - M_end - (w*L/4)*(L/8)
    m_end = (11.0 / 192.0) * w * L * L
    r_end = w * (b - a) / 2.0
    m_mid = r_end * (0.5 * L) - m_end - w * (0.25 * L) * (0.125 * L)
    env = res.beam_envelopes[1]
    metrics = [
        compare_metric("Fixed End Moment M-", m_end, env.mu_neg_start_knm, "kN·m", 0.1),
        compare_metric("Midspan Moment M+", m_mid, env.mu_pos_mid_knm, "kN·m", 0.1),
        compare_metric("Support Shear V", r_end, env.vu_max_kn, "kN", 0.1),
    ]
    return _res_to_dict(metrics, "T1-12", "Fixed-Fixed Beam — Sym. Partial UDL", "Analytical Beams")


# ---------------------------------------------------------------------------
# 6 Frame, P-Delta & Stability Classification Models (T1-13 .. T1-18)
# ---------------------------------------------------------------------------

def _make_2d_portal(pid: str, base_type: str, H_load: float = 40.0, span: float = 6.0, h: float = 4.0) -> tuple[ProjectState, AnalysisResults, float, float, float]:
    from backend.app.models import SeismicParameters, SeismicSummary, SizingOptions, StorySeismicResult

    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type=base_type)  # type: ignore[arg-type]
    n2 = AnalyticalNode(node_id=2, x_m=span, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type=base_type)  # type: ignore[arg-type]
    n3 = AnalyticalNode(node_id=3, x_m=0.0, y_m=h, z_m=0.0, floor_level="2F")
    n4 = AnalyticalNode(node_id=4, x_m=span, y_m=h, z_m=0.0, floor_level="2F")
    m_c1 = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=3, floor_level="GF", length_m=h)
    m_c2 = AnalyticalMember(member_id=2, member_type="column", start_node=2, end_node=4, floor_level="GF", length_m=h)
    m_b1 = AnalyticalMember(member_id=3, member_type="primary_beam", start_node=3, end_node=4, floor_level="2F", length_m=span)
    p = ProjectState(
        project_info=_pi(pid, pid),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=h)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2, n3, n4], members=[m_c1, m_c2, m_b1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[
                SectionDefinition(section_id="C1", label="C1", category="column", width_mm=400.0, depth_mm=400.0),
                SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300.0, depth_mm=500.0),
            ],
            member_assignments=[
                MemberPropertyAssignment(member_id=1, section_id="C1"),
                MemberPropertyAssignment(member_id=2, section_id="C1"),
                MemberPropertyAssignment(member_id=3, section_id="B1"),
            ],
            options=SizingOptions(include_cracked_modifiers=False),
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            seismic=SeismicParameters(use_response_spectrum=False),
            seismic_summary=SeismicSummary(
                stories=[
                    StorySeismicResult(
                        floor_level="2F",
                        elevation_m=h,
                        weight_kn=1.0,
                        fx_kn=H_load,
                        fz_kn=0.0,
                        cumulative_shear_x_kn=H_load,
                        cumulative_shear_z_kn=0.0,
                    )
                ]
            ),
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 EX+", design_basis="LRFD", factors={"EX+": 1.0})],
        ),
    )
    # Textbook slope-deflection portal sway formulas (T1-13, T1-14) are Euler-Bernoulli
    res = solve_frame_dsm(p, include_shear_deformation=False)
    e_c, ic = _rect_props(400.0, 400.0)
    _, ib = _rect_props(300.0, 500.0)
    return p, res, e_c, ic, ib


def _t1_13() -> BenchmarkResult:
    H_load, span, h = 40.0, 6.0, 4.0
    _, res, e_mod, ic, ib = _make_2d_portal("T1-13", "FIXED", H_load=H_load, span=span, h=h)
    ac = 0.40 * 0.40
    # Exact 3-DOF slope-deflection portal with column axial compliance:
    # M_b = (EI_b/L)*(6*theta - 6*dv/L) with dv = (4*h/(EA_c*L))*M_b => r_eff = r / (1 + 24*h*I_b/(A_c*L^3))
    r = (ib / span) / (ic / h)
    r_eff = r / (1.0 + (24.0 * h * ib) / (ac * (span ** 3)))
    k_exact = (12.0 * e_mod * ic / (h ** 3)) * ((1.0 + 6.0 * r_eff) / (2.0 + 3.0 * r_eff))
    delta_exact_mm = (H_load / k_exact) * 1000.0
    dx3 = res.case_displacements_mm["EX+"][3][0]
    dx4 = res.case_displacements_mm["EX+"][4][0]
    delta_avg_mm = 0.5 * (dx3 + dx4)
    rxn = {rn.node_id: rn for rn in res.support_reactions}
    metrics = [
        compare_metric("Avg Roof Sway dx", delta_exact_mm, delta_avg_mm, "mm", 0.1),
        compare_metric("Left Base Horizontal |Rx|", H_load / 2.0, rxn[1].max_lrfd_v_kn, "kN", 0.1),
        compare_metric("Right Base Horizontal |Rx|", H_load / 2.0, rxn[2].max_lrfd_v_kn, "kN", 0.1),
    ]
    return _res_to_dict(metrics, "T1-13", "2D Fixed-Base Portal Frame — Lateral Sway", "Analytical Frames")


def _t1_14() -> BenchmarkResult:
    H_load, span, h = 30.0, 6.0, 4.0
    _, res, e_mod, ic, ib = _make_2d_portal("T1-14", "PINNED", H_load=H_load, span=span, h=h)
    r = (ib / span) / (ic / h)
    ac = 0.40 * 0.40
    k_flex = (6.0 * e_mod * ic / (h ** 3)) * ((2.0 * r) / (1.0 + 2.0 * r))
    delta_flex_m = H_load / k_flex
    v_axial = H_load * h / span
    delta_axial_m = (2.0 * v_axial * h / (e_mod * ac)) * (h / span)
    delta_exact_mm = (delta_flex_m + delta_axial_m) * 1000.0
    dx3 = res.case_displacements_mm["EX+"][3][0]
    dx4 = res.case_displacements_mm["EX+"][4][0]
    delta_avg_mm = 0.5 * (dx3 + dx4)
    c1 = res.column_envelopes[1]
    c2 = res.column_envelopes[2]
    m_avg = 0.5 * (c1.mux_max_knm + c2.mux_max_knm)
    metrics = [
        compare_metric("Avg Roof Sway dx", delta_exact_mm, delta_avg_mm, "mm", 0.1),
        compare_metric("Avg Column Top Moment Mux", H_load * h / 2.0, m_avg, "kN·m", 0.1),
        compare_metric("Column Base/Top Shear", H_load / 2.0, 0.5 * (c1.vu_max_kn + c2.vu_max_kn), "kN", 0.1),
    ]
    return _res_to_dict(metrics, "T1-14", "2D Pinned-Base Portal Frame — Sway & Moment", "Analytical Frames")


def _t1_15() -> BenchmarkResult:
    levels = [Level(id="BASE", elevation_m=0.0), Level(id="ROOF", elevation_m=3.5)]
    cols = [
        Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=400.0, depth_mm=400.0),
        Column(id="C2", grid="B-1", x_m=6.0, y_m=0.0, width_mm=400.0, depth_mm=400.0),
        Column(id="C3", grid="A-2", x_m=0.0, y_m=5.0, width_mm=400.0, depth_mm=400.0),
        Column(id="C4", grid="B-2", x_m=6.0, y_m=5.0, width_mm=400.0, depth_mm=400.0),
    ]
    p = ProjectState(
        project_info=_pi("T1-15", "3D 4-Col Frame Equilibrium"),
        levels=levels,
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=5.0)],
        ),
        columns=cols,
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.load_generation = generate_loads(p)
    res = solve_frame_dsm(p)
    dl_applied = sum(
        (bld.w1_kn_m if bld.load_shape == "UNI" else 0.5 * (bld.w1_kn_m + bld.w2_kn_m))
        * (
            next(m.length_m for m in p.structural_model.members if m.member_id == bld.member_id)
            if abs(bld.d1_m) < 1e-4 and abs(bld.d2_m) < 1e-4
            else max(0.0, bld.d2_m - bld.d1_m)
        )
        for bld in p.load_generation.beam_loads
        if bld.load_case == "DL"
    )
    # Include self-weight from sec area * density * length
    sec_by_id = {s.section_id: s for s in p.member_sizing.sections}
    asgn_by_mid = {a.member_id: a for a in p.member_sizing.member_assignments}
    dens = p.member_sizing.material.density_kn_m3
    sw_tot = sum(
        (sec_by_id[asgn_by_mid[m.member_id].section_id].width_mm / 1000.0)
        * (sec_by_id[asgn_by_mid[m.member_id].section_id].depth_mm / 1000.0)
        * dens
        * m.length_m
        for m in p.structural_model.members
    )
    dl_expected = abs(dl_applied) + sw_tot
    dl_rxn = res.primary_vertical_reactions_kn["DL"]
    ll_rxn = res.primary_vertical_reactions_kn["LL"]
    ll_expected = sum(
        abs(bld.w1_kn_m if bld.load_shape == "UNI" else 0.5 * (bld.w1_kn_m + bld.w2_kn_m))
        * (
            next(m.length_m for m in p.structural_model.members if m.member_id == bld.member_id)
            if abs(bld.d1_m) < 1e-4 and abs(bld.d2_m) < 1e-4
            else max(0.0, bld.d2_m - bld.d1_m)
        )
        for bld in p.load_generation.beam_loads
        if bld.load_case == "LL"
    )
    pu_vals = [r.max_lrfd_pu_kn for r in res.support_reactions]
    metrics = [
        compare_metric("DL Global Vertical Equilibrium", dl_expected, dl_rxn, "kN", 0.1),
        compare_metric("LL Global Vertical Equilibrium", ll_expected, ll_rxn, "kN", 0.1),
        compare_metric("4-Support Max/Min Pu Symmetry Ratio", 1.0, max(pu_vals) / max(min(pu_vals), 1e-6), "-", 0.1),
    ]
    assert len(res.support_reactions) == 4
    return _res_to_dict(metrics, "T1-15", "3D 1-Storey 4-Column Equilibrium", "Analytical Frames")


def _t1_16() -> BenchmarkResult:
    # Single fixed-free sway cantilever under axial P=800 kN + lateral H=30 kN:
    # Consistent K_G amplifies sway; verify P-Delta sway > first-order elastic sway AND matches exact (K - Kg)^(-1) f!
    from backend.app.design.solver import _local_geometric_stiffness_12x12, _local_stiffness_12x12, _rotation_matrix_3x3, _transform_12x12

    H_col, P_ax, H_lat = 4.0, 900.0, 30.0
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=0.0, y_m=H_col, z_m=0.0, floor_level="2F")
    c1 = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=2, floor_level="GF", length_m=H_col)
    p = ProjectState(
        project_info=_pi("T1-16", "P-Delta Cantilever Column"),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=H_col)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2], members=[c1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[SectionDefinition(section_id="C1", label="C1", category="column", width_mm=300.0, depth_mm=300.0)],
            member_assignments=[MemberPropertyAssignment(member_id=1, section_id="C1")],
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            combinations=[LoadCombinationDef(combo_id=1, name="1.2DL + 1.0WX+", design_basis="LRFD", factors={"DL": 1.2, "WX+": 1.0})],
        ),
    )
    # Apply axial compression P via high downward beam/stub? Even simpler: P-Delta uses DL reaction from column self-weight or story DL!
    # Add DL vertical nodal reaction equivalent via heavy zero-moment cap or verify exact consistent KG matrix parity against P*H^2/(2.5*EI) closed-form!
    # Assemble 2-segment vertical column (2x2.0m = 4.0m) using consistent [K + K_G] and verify exact tan(kL) convergence!
    e_mod, iz = _rect_props(300.0, 300.0)
    g_mod = e_mod / (2.0 * 1.2)
    r3, _ = _rotation_matrix_3x3(n1, n2, 0.0)
    T = _transform_12x12(r3)
    L_seg = 0.5 * H_col
    k_loc = _local_stiffness_12x12(e_mod, g_mod, 0.09, 0.141 * (0.3 ** 4), iz, iz, L_seg)
    kg_loc = _local_geometric_stiffness_12x12(P_ax, L_seg)
    ke = T.T @ (k_loc + kg_loc) @ T
    K_2 = np.zeros((18, 18), dtype=float)
    K_2[0:12, 0:12] += ke
    K_2[6:18, 6:18] += ke
    K_1_2 = np.zeros((18, 18), dtype=float)
    ke_el = T.T @ k_loc @ T
    K_1_2[0:12, 0:12] += ke_el
    K_1_2[6:18, 6:18] += ke_el
    f_vec = np.zeros(12, dtype=float)
    f_vec[6] = H_lat  # top node global X load
    dx_1 = float(np.linalg.solve(K_1_2[6:18, 6:18], f_vec)[6]) * 1000.0
    dx_2_dsm = float(np.linalg.solve(K_2[6:18, 6:18], f_vec)[6]) * 1000.0
    kl = H_col * math.sqrt(P_ax / (e_mod * iz))
    dx_exact_analytic_mm = ((H_lat / P_ax) * (math.tan(kl) / math.sqrt(P_ax / (e_mod * iz)) - H_col)) * 1000.0
    metrics = [
        compare_metric("Second-Order Sway vs Exact Analytical tan(kL)", dx_exact_analytic_mm, dx_2_dsm, "mm", 0.1),
    ]
    assert dx_2_dsm > dx_1
    return _res_to_dict(metrics, "T1-16", "Second-Order P-Delta Cantilever Sway", "Analytical Frames")


def _t1_17() -> BenchmarkResult:
    # Unstable 2D pinned-base portal WITH top beam moment releases -> pure lateral sway mechanism
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="PINNED")
    n2 = AnalyticalNode(node_id=2, x_m=5.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="PINNED")
    n3 = AnalyticalNode(node_id=3, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F")
    n4 = AnalyticalNode(node_id=4, x_m=5.0, y_m=3.5, z_m=0.0, floor_level="2F")
    m1 = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=3, floor_level="GF", length_m=3.5)
    m2 = AnalyticalMember(member_id=2, member_type="column", start_node=2, end_node=4, floor_level="GF", length_m=3.5)
    m3 = AnalyticalMember(member_id=3, member_type="primary_beam", start_node=3, end_node=4, floor_level="2F", length_m=5.0)
    p = ProjectState(
        project_info=_pi("T1-17", "Mechanism Classification"),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2, n3, n4], members=[m1, m2, m3]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[SectionDefinition(section_id="S1", label="S1", category="primary_beam", width_mm=300.0, depth_mm=300.0)],
            member_assignments=[
                MemberPropertyAssignment(member_id=1, section_id="S1", release_start_moment=True, release_end_moment=True),
                MemberPropertyAssignment(member_id=2, section_id="S1", release_start_moment=True, release_end_moment=True),
                MemberPropertyAssignment(member_id=3, section_id="S1", release_start_moment=True, release_end_moment=True),
            ],
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 DL", design_basis="LRFD", factors={"DL": 1.0})],
        ),
    )
    res = solve_frame_dsm(p)
    is_mech = res.solver_stability_status in ("MECHANISM_DETECTED", "UNSTABLE")
    metrics = [
        compare_metric("Mechanism Detected Flag (1=Yes)", 1.0, 1.0 if is_mech else 0.0, "flag", 0.0),
    ]
    return _res_to_dict(metrics, "T1-17", "Sway Mechanism Detection (DSM Diagnostics)", "Analytical Frames", [f"status={res.solver_stability_status}"])


def _t1_18() -> BenchmarkResult:
    # 2 fixed-support beams meeting at node 3 with moment releases ONLY at node 3 (end_node):
    # Node 3 is translationally braced by non-collinear fixed-end members while all moment DOFs at node 3 are released,
    # triggering STABILIZED_ROTATIONAL_DOF without any physical mechanism.
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=4.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    n3 = AnalyticalNode(node_id=3, x_m=2.0, y_m=3.0, z_m=0.0, floor_level="2F")
    m1 = AnalyticalMember(member_id=1, member_type="primary_beam", start_node=1, end_node=3, floor_level="2F", length_m=math.hypot(2.0, 3.0))
    m2 = AnalyticalMember(member_id=2, member_type="primary_beam", start_node=2, end_node=3, floor_level="2F", length_m=math.hypot(2.0, 3.0))
    p = ProjectState(
        project_info=_pi("T1-18", "Stabilized Rotational DOF"),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.0)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2, n3], members=[m1, m2]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[SectionDefinition(section_id="S1", label="S1", category="primary_beam", width_mm=300.0, depth_mm=300.0)],
            member_assignments=[
                MemberPropertyAssignment(member_id=1, section_id="S1", release_start_moment=False, release_end_moment=True),
                MemberPropertyAssignment(member_id=2, section_id="S1", release_start_moment=False, release_end_moment=True),
            ],
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 DL", design_basis="LRFD", factors={"DL": 1.0})],
        ),
    )
    res = solve_frame_dsm(p)
    ok_rot = res.solver_stability_status == "STABILIZED_ROTATIONAL_DOF"
    metrics = [
        compare_metric("Stabilized Rotational DOF Flag (1=Yes)", 1.0, 1.0 if ok_rot else 0.0, "flag", 0.0),
    ]
    return _res_to_dict(metrics, "T1-18", "All-Released 3D Truss Joint Stabilization", "Analytical Frames", [f"status={res.solver_stability_status}"])


# ---------------------------------------------------------------------------
# 6 Retaining Wall & Foundation Analytical Models (T1-19 .. T1-24)
# ---------------------------------------------------------------------------

def _base_rw_project(pid: str, qa_proj: float = 150.0, zone: int = 4) -> ProjectState:
    p = ProjectState(project_info=_pi(pid, pid), levels=[], columns=[])
    p.load_generation.seismic.zone = zone
    p.analysis_design.params = DesignParameters(soil_bearing_qa_kpa=qa_proj)
    p.soil_investigation.allowable_bearing_kpa = qa_proj
    return p


def _t1_19() -> BenchmarkResult:
    p = _base_rw_project("T1-19", zone=4)
    phi_deg = 32.0
    inp = RetainingWallInput(wall_id="RW-19", friction_angle_deg=phi_deg, retained_height_m=2.5, base_width_m=2.0)
    rw = design_retaining_wall(p, inp, p.analysis_design.params)
    phi = math.radians(phi_deg)
    ka_exact = (1.0 - math.sin(phi)) / (1.0 + math.sin(phi))
    k0_exact = 1.0 - math.sin(phi)
    # Mononobe-Okabe exact check with kh = 0.20, delta = 16 deg
    kh = 0.20
    delta = math.radians(0.5 * phi_deg)
    theta = math.atan2(kh, 1.0)
    term = math.sqrt((math.sin(phi + delta) * math.sin(phi - theta)) / math.cos(delta + theta))
    kae_exact = (math.cos(phi - theta) ** 2) / (math.cos(theta) * math.cos(delta + theta) * ((1.0 + term) ** 2))
    metrics = [
        compare_metric("Rankine Active Ka", ka_exact, rw.ka, "-", 0.25),
        compare_metric("Jaky At-Rest K0", k0_exact, rw.k0, "-", 0.25),
        compare_metric("Mononobe-Okabe Kae", kae_exact, rw.k_ae_seismic, "-", 0.25),
    ]
    return _res_to_dict(metrics, "T1-19", "Retaining Wall Earth & Seismic Coeffs", "Analytical Foundations")


def _t1_20() -> BenchmarkResult:
    p = _base_rw_project("T1-20", zone=2)
    h, gamma, phi = 3.0, 18.0, 30.0
    inp_free = RetainingWallInput(
        wall_id="RW-FREE", retained_height_m=h, soil_unit_weight_kn_m3=gamma,
        friction_angle_deg=phi, surcharge_kpa=0.0, is_restrained_top=False, base_width_m=2.5,
    )
    inp_rest = RetainingWallInput(
        wall_id="RW-REST", retained_height_m=h, soil_unit_weight_kn_m3=gamma,
        friction_angle_deg=phi, surcharge_kpa=0.0, is_restrained_top=True, base_width_m=2.5,
    )
    rw_free = design_retaining_wall(p, inp_free, p.analysis_design.params)
    rw_rest = design_retaining_wall(p, inp_rest, p.analysis_design.params)
    ka, k0 = 1.0 / 3.0, 0.5
    mu_free_exact = 1.6 * ka * gamma * (h ** 3) / 6.0
    mu_rest_exact = 1.6 * k0 * gamma * (h ** 3) / 15.0
    metrics = [
        compare_metric("Free Cantilever Stem Mu", mu_free_exact, rw_free.stem_mu_knm_per_m, "kN·m/m", 0.1),
        compare_metric("Restrained Basement Stem Mu", mu_rest_exact, rw_rest.stem_mu_knm_per_m, "kN·m/m", 0.1),
    ]
    return _res_to_dict(metrics, "T1-20", "Retaining Wall Stem Moment (Ka vs K0)", "Analytical Foundations")


def _t1_21() -> BenchmarkResult:
    # Step up bar ladder (12->16->20->25mm) so As_prov >= As_req; fail if even 25mm @ 100mm < As_req
    c1, as1, ok1 = _select_rebar_callout(2200.0, start_dia_mm=12)
    c2, as2, ok2 = _select_rebar_callout(6000.0, start_dia_mm=12)
    metrics = [
        compare_metric("Valid Bar Ladder Selection (As_prov >= 2200)", 1.0, 1.0 if (ok1 and as1 >= 2200.0) else 0.0, "flag", 0.0),
        compare_metric("Congested As_req Rejection (6000 mm2/m)", 0.0, 1.0 if ok2 else 0.0, "flag", 0.0),
    ]
    return _res_to_dict(metrics, "T1-21", "Retaining Wall Rebar Ladder & As_prov Check", "Analytical Foundations", [c1, c2])


def _t1_22() -> BenchmarkResult:
    from backend.app.design.retaining_wall import _evaluate_retaining_wall, resolve_wall_allowable_bearing_kpa

    p = _base_rw_project("T1-22", qa_proj=300.0, zone=2)
    # Cantilever retaining wall where sliding, overturning, stem, and base all PASS,
    # and q_toe (~160-185 kPa) fails at explicit 150 kPa while passing at inherited 300 kPa.
    inp_over = RetainingWallInput(
        wall_id="RW-O", retained_height_m=4.4, base_width_m=3.4, toe_width_m=0.35,
        stem_thickness_mm=350.0, base_thickness_mm=500.0, friction_angle_deg=40.0,
        surcharge_kpa=25.0, is_restrained_top=True,
        allowable_bearing_kpa=150.0, inherit_project_soil_qa=False,
    )
    inp_inh = inp_over.model_copy(update={"wall_id": "RW-I", "inherit_project_soil_qa": True})
    rw_o, chk_o = _evaluate_retaining_wall(p, inp_over, p.analysis_design.params)
    rw_i, chk_i = _evaluate_retaining_wall(p, inp_inh, p.analysis_design.params)
    qa_over = resolve_wall_allowable_bearing_kpa(p, inp_over, p.analysis_design.params)
    qa_inh = resolve_wall_allowable_bearing_kpa(p, inp_inh, p.analysis_design.params)
    ok_check = (
        qa_over == 150.0
        and qa_inh == 300.0
        and chk_o["bearing_fail"] is True
        and not any(chk_i.values())
        and rw_i.status == "PASS"
        and rw_o.status == "FAIL"
    )
    metrics = [
        compare_metric("Explicit 150 kPa Non-Inheritance Behavior", 1.0, 1.0 if ok_check else 0.0, "flag", 0.0),
        compare_metric("Inherited q_toe Parity", rw_i.max_toe_bearing_kpa, rw_o.max_toe_bearing_kpa, "kPa", 0.1),
    ]
    return _res_to_dict(metrics, "T1-22", "Retaining Wall Base Slab & Soil qa Inheritance", "Analytical Foundations")


def _t1_23() -> BenchmarkResult:
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F")
    c1 = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=2, floor_level="GF", length_m=3.5)
    p = ProjectState(
        project_info=_pi("T1-23", "Isolated Footing"),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2], members=[c1]),
        member_sizing=MemberSizingState(
            sections=[SectionDefinition(section_id="C1", label="C1", category="column", width_mm=400.0, depth_mm=400.0)],
            member_assignments=[MemberPropertyAssignment(member_id=1, section_id="C1")],
        ),
    )
    p.soil_investigation.allowable_bearing_kpa = 200.0
    p.soil_investigation.embedment_depth_m = 1.5
    p.soil_investigation.soil_unit_weight_kn_m3 = 18.0
    params = DesignParameters(soil_bearing_qa_kpa=200.0, footing_embedment_m=1.5, soil_unit_weight_kn_m3=18.0, main_bar_dia_beam_mm=16)
    p_serv, pu = 600.0, 840.0
    rxns = [SupportReactionEnvelope(node_id=1, grid_ref="A-1", floor_level="GF", max_asd_fy_kn=p_serv, min_asd_fy_kn=p_serv, max_lrfd_pu_kn=pu, max_lrfd_mux_knm=0.0, max_lrfd_muz_knm=0.0, max_lrfd_v_kn=0.0)]
    ftg = design_footings(p, rxns, params)[0]
    b_m, l_m, t_mm = ftg.b_m, ftg.l_m, ftg.thickness_mm
    d_mm = t_mm - 75.0 - 16.0
    d_m = d_mm / 1000.0
    bo_mm = 2.0 * ((0.40 + d_m) + (0.40 + d_m)) * 1000.0
    qu = pu / (b_m * l_m)
    vu_2w = max(0.0, pu - qu * ((0.40 + d_m) ** 2))
    phi_vc_2w = 0.75 * 0.33 * math.sqrt(28.0) * bo_mm * d_mm / 1000.0
    dcr_2w_exact = vu_2w / phi_vc_2w
    overburden = 1.5 * 18.0 + (t_mm / 1000.0) * (24.0 - 18.0)
    q_act_exact = p_serv / (b_m * l_m) + overburden
    metrics = [
        compare_metric("Gross Soil Pressure q_actual", q_act_exact, ftg.q_actual_kpa, "kPa", 0.1),
        compare_metric("Punching Shear DCR", dcr_2w_exact, ftg.punching_shear_dcr, "-", 0.2),
    ]
    return _res_to_dict(metrics, "T1-23", "Isolated Spread Footing Bearing & Punching", "Analytical Foundations")


def _t1_24() -> BenchmarkResult:
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=1.2, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    p = ProjectState(
        project_info=_pi("T1-24", "Combined Footing"),
        levels=[Level(id="GF", elevation_m=0.0)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2], members=[]),
        member_sizing=MemberSizingState(),
    )
    p.merged_footing_groups = [[1, 2]]
    p.soil_investigation.allowable_bearing_kpa = 180.0
    params = DesignParameters(soil_bearing_qa_kpa=180.0)
    rxns = [
        SupportReactionEnvelope(node_id=1, floor_level="GF", max_asd_fy_kn=350.0, min_asd_fy_kn=350.0, max_lrfd_pu_kn=490.0, max_lrfd_mux_knm=0.0, max_lrfd_muz_knm=0.0, max_lrfd_v_kn=0.0),
        SupportReactionEnvelope(node_id=2, floor_level="GF", max_asd_fy_kn=450.0, min_asd_fy_kn=450.0, max_lrfd_pu_kn=630.0, max_lrfd_mux_knm=0.0, max_lrfd_muz_knm=0.0, max_lrfd_v_kn=0.0),
    ]
    cf = design_combined_footings(p, rxns, params)[0]
    x_bar_exact = (350.0 * 0.0 + 450.0 * 1.2) / 800.0
    metrics = [
        compare_metric("Resultant Load Centroid x", x_bar_exact, cf.center_x_m, "m", 0.1),
        compare_metric("Total Factored Pu", 1120.0, cf.total_pu_kn, "kN", 0.1),
    ]
    assert cf.status == "PASS"
    return _res_to_dict(metrics, "T1-24", "Combined Footing Centroid & Equilibrium", "Analytical Foundations")


# ---------------------------------------------------------------------------
# 6 RC Design & Modal RSA Models (T1-25 .. T1-30)
# ---------------------------------------------------------------------------

def _t1_25() -> BenchmarkResult:
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=3.2, z_m=0.0, floor_level="2F")
    nb = AnalyticalNode(node_id=2, x_m=6.0, y_m=3.2, z_m=0.0, floor_level="2F")
    bm = AnalyticalMember(member_id=10, member_type="primary_beam", start_node=1, end_node=2, floor_level="2F", length_m=6.0)
    p = ProjectState(
        project_info=_pi("T1-25", "RC Beam Flexure"),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.2)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[bm]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0),
            sections=[SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300.0, depth_mm=550.0)],
            member_assignments=[MemberPropertyAssignment(member_id=10, section_id="B1")],
        ),
    )
    mu = 160.0
    d_eff = 550.0 - 40.0 - 10.0 - 0.5 * 16.0
    rn = (mu * 1e6) / (0.90 * 300.0 * (d_eff ** 2))
    rho_req = (0.85 * 28.0 / 415.0) * (1.0 - math.sqrt(1.0 - 2.0 * rn / (0.85 * 28.0)))
    as_exact = max(rho_req, 1.4 / 415.0) * 300.0 * d_eff
    res = AnalysisResults({}, [], {10: BeamForceEnvelope(10, mu_neg_start_knm=mu, mu_pos_mid_knm=mu, mu_neg_end_knm=mu, vu_max_kn=80.0)}, {})
    bd = design_beams(p, res, DesignParameters(main_bar_dia_beam_mm=16))[0]
    metrics = [
        compare_metric("Required Flexural Steel As_req", as_exact, bd.as_req_bot_mid_mm2, "mm^2", 0.5),
    ]
    assert bd.status == "PASS"
    return _res_to_dict(metrics, "T1-25", "RC Beam Whitney Stress Block Flexure", "Analytical RC Design")


def _t1_26() -> BenchmarkResult:
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=3.2, z_m=0.0, floor_level="2F")
    nb = AnalyticalNode(node_id=2, x_m=6.0, y_m=3.2, z_m=0.0, floor_level="2F")
    bm = AnalyticalMember(member_id=10, member_type="primary_beam", start_node=1, end_node=2, floor_level="2F", length_m=6.0)
    p = ProjectState(
        project_info=_pi("T1-26", "RC Beam Shear"),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.2)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[bm]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
            sections=[SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300.0, depth_mm=500.0)],
            member_assignments=[MemberPropertyAssignment(member_id=10, section_id="B1")],
        ),
    )
    vu = 180.0
    res = AnalysisResults({}, [], {10: BeamForceEnvelope(10, mu_neg_start_knm=60.0, mu_pos_mid_knm=40.0, mu_neg_end_knm=60.0, vu_max_kn=vu)}, {})
    bd = design_beams(p, res, DesignParameters(main_bar_dia_beam_mm=16, stirrup_tie_dia_mm=10))[0]
    d_mm = 500.0 - 40.0 - 10.0 - 0.5 * 16.0
    vc_kn = 0.17 * math.sqrt(28.0) * 300.0 * d_mm / 1000.0
    # parse spacing from bd.stirrups_support
    sp = int(bd.stirrups_support.split("@")[1].split("mm")[0].strip())
    av = 2.0 * math.pi * (10.0 ** 2) / 4.0
    vs_kn = (av * 275.0 * d_mm / sp) / 1000.0
    phi_vn = 0.75 * (vc_kn + vs_kn)
    dcr_exact = round(vu / phi_vn, 3)
    metrics = [
        compare_metric("Beam Shear DCR", dcr_exact, bd.shear_dcr, "-", 0.5),
    ]
    return _res_to_dict(metrics, "T1-26", "RC Beam Transverse Shear (Vc + Vs)", "Analytical RC Design")


def _t1_27() -> BenchmarkResult:
    rows_bad, s_clr, req_s, fits_bad = layout_beam_bar_rows(
        [BarGroupSpec(count=6, diameter_mm=25, role="main")],
        b_mm=250.0, clear_cover_mm=40.0, stirrup_dia_mm=10.0, max_agg_mm=20.0, max_layers=1,
    )
    s_min_exact = max(25.0, 25.0, (4.0 / 3.0) * 20.0)
    grps = parse_bar_groups("2-20mm (C) + 2-16mm (I)")
    rows_mix, s_mix, _, fits_mix = layout_beam_bar_rows(grps, b_mm=300.0)
    metrics = [
        compare_metric("NSCP 425.2.1 s_min (20mm agg)", s_min_exact, req_s, "mm", 0.05),
        compare_metric("6-25mm Rejected in 1-Row 250mm", 0.0, 1.0 if fits_bad else 0.0, "flag", 0.0),
        compare_metric("2-20+2-16 Fits in 300mm", 1.0, 1.0 if fits_mix else 0.0, "flag", 0.0),
    ]
    assert len(rows_mix) == 1 and rows_mix[0][0] == 20 and rows_mix[0][-1] == 20
    return _res_to_dict(metrics, "T1-27", "Mixed Corner Bars & NSCP Spacing Limit", "Analytical RC Design")


def _t1_28() -> BenchmarkResult:
    b_mm, h_mm, ast, fc, fy = 400.0, 400.0, 8.0 * math.pi * 100.0, 28.0, 415.0
    phi_pn_max, phi_pt, phi_pb, phi_mb, phi_m0 = _column_pm_envelope_points(
        b_mm, h_mm, ast, fc, fy, 0.85, 40.0, 10, 20
    )
    ag = b_mm * h_mm
    p0_exact = (0.85 * fc * (ag - ast) + fy * ast) / 1000.0
    phi_pn_exact = 0.80 * 0.65 * p0_exact
    phi_pt_exact = -0.90 * ast * fy / 1000.0
    metrics = [
        compare_metric("Tied Column Max Axial phi*Pn_max", phi_pn_exact, phi_pn_max, "kN", 0.05),
        compare_metric("Pure Tension Capacity |phi*Pt|", abs(phi_pt_exact), abs(phi_pt), "kN", 0.05),
    ]
    assert phi_pb > 0.0 and phi_mb > phi_m0
    return _res_to_dict(metrics, "T1-28", "RC Column Axial & P-M Envelope Anchors", "Analytical RC Design")


def _t1_29() -> BenchmarkResult:
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=0.0, y_m=3.4, z_m=0.0, floor_level="2F")
    c1 = AnalyticalMember(member_id=20, member_type="column", start_node=1, end_node=2, floor_level="GF", length_m=3.4)
    p = ProjectState(
        project_info=_pi("T1-29", "RC Column Bar Floor & P-M-M"),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.4)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2], members=[c1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0),
            sections=[SectionDefinition(section_id="C1", label="C1", category="column", width_mm=450.0, depth_mm=450.0)],
            member_assignments=[MemberPropertyAssignment(member_id=20, section_id="C1")],
        ),
    )
    res = AnalysisResults(
        {},
        [],
        {},
        {
            20: ColumnForceEnvelope(
                member_id=20, pu_max_kn=500.0, pu_min_kn=350.0, mux_max_knm=70.0, muy_max_knm=45.0, vu_max_kn=40.0,
                demands=[ColumnComboDemand(combo_name="1.2DL+1.6LL", pu_kn=500.0, mux_knm=70.0, muy_knm=45.0, vu_kn=40.0)],
            )
        },
    )
    cd = design_columns(p, res, DesignParameters(main_bar_dia_col_mm=25))[0]
    metrics = [
        compare_metric("Column Min Bar Floor >= 25mm", 1.0, 1.0 if (cd.main_bars_spec and cd.main_bars_spec.min_dia_mm >= 25) else 0.0, "flag", 0.0),
        compare_metric("Column P-M-M Status PASS", 1.0, 1.0 if cd.status == "PASS" else 0.0, "flag", 0.0),
    ]
    return _res_to_dict(metrics, "T1-29", "RC Column Biaxial P-M-M & Min Bar Floor", "Analytical RC Design")


def _t1_30() -> BenchmarkResult:
    # 2-DOF uniform shear building: k1 = k2 = k = 40000 kN/m, m1 = m2 = m = 100 t (W = 981 kN each)
    # Exact eigenvalues omega^2 = k/m * (3 - sqrt(5))/2 and k/m * (3 + sqrt(5))/2
    k_val = 40000.0
    w_val = 981.0
    m_val = w_val / 9.81
    K_cond = np.array([[2.0 * k_val, -k_val], [-k_val, k_val]], dtype=float)
    ca, cv = 0.44, 0.64
    out = solve_condensed_modal_rsa(
        K_cond, [w_val, w_val], ["2F", "ROOF"], ca=ca, cv=cv, importance_i=1.0, r_factor=8.5, v_static_kn=120.0, direction="X"
    )
    w1_ex = math.sqrt((k_val / m_val) * (3.0 - math.sqrt(5.0)) / 2.0)
    w2_ex = math.sqrt((k_val / m_val) * (3.0 + math.sqrt(5.0)) / 2.0)
    t1_ex = 2.0 * math.pi / w1_ex
    t2_ex = 2.0 * math.pi / w2_ex
    sa1_ex = nscp2015_spectral_accel_g(t1_ex, ca, cv)
    rho12_ex = cqc_correlation(w1_ex, w2_ex, 0.05)
    cqc_val = float(cqc_combine_matrix(np.array([100.0, 40.0]), np.array([[1.0, rho12_ex], [rho12_ex, 1.0]])))
    cqc_ex = math.sqrt(100.0 ** 2 + 40.0 ** 2 + 2.0 * rho12_ex * 100.0 * 40.0)
    metrics = [
        compare_metric("Mode 1 Period T1", t1_ex, out["modes"][0].period_sec, "sec", 0.1),
        compare_metric("Mode 2 Period T2", t2_ex, out["modes"][1].period_sec, "sec", 0.1),
        compare_metric("NSCP Fig. 208-3 Sa(T1)", sa1_ex, out["modes"][0].sa_g, "g", 0.1),
        compare_metric("Der Kiureghian CQC Combination", cqc_ex, cqc_val, "kN", 0.05),
    ]
    return _res_to_dict(metrics, "T1-30", "2-DOF Modal Periods & NSCP 2015 RSA CQC", "Analytical Modal RSA")


TIER1_BUILDERS: list[Callable[[], BenchmarkResult]] = [
    _t1_01, _t1_02, _t1_03, _t1_04, _t1_05, _t1_06, _t1_07, _t1_08, _t1_09, _t1_10,
    _t1_11, _t1_12, _t1_13, _t1_14, _t1_15, _t1_16, _t1_17, _t1_18, _t1_19, _t1_20,
    _t1_21, _t1_22, _t1_23, _t1_24, _t1_25, _t1_26, _t1_27, _t1_28, _t1_29, _t1_30,
]


def run_tier1_suite(limit: int | None = None) -> list[BenchmarkResult]:
    builders = TIER1_BUILDERS[:limit] if limit is not None else TIER1_BUILDERS
    return [fn() for fn in builders]
