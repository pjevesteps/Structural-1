"""Focused unit tests for Timoshenko shear deformation in the 3D DSM solver."""

from __future__ import annotations

import math
from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.design.solver import _local_stiffness_12x12, _shear_areas_m2, solve_frame_dsm
from backend.app.models import (
    AnalyticalMember,
    AnalyticalNode,
    BeamDistributedLoad,
    Level,
    LoadCombinationDef,
    LoadGenerationState,
    MaterialProperties,
    MemberPropertyAssignment,
    MemberSizingState,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
    SectionDefinition,
    SizingOptions,
    StoryWindResult,
    StructuralModelState,
    WindSummary,
)


def _make_stocky_cantilever(
    b_mm: float = 400.0,
    h_mm: float = 800.0,
    length_m: float = 2.5,
    tip_load_kn: float = 100.0,
    fc_mpa: float = 28.0,
) -> ProjectState:
    """Build a stocky vertical RC cantilever (h/L = 0.32) with lateral tip load P."""
    n1 = AnalyticalNode(
        node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED"
    )
    n2 = AnalyticalNode(node_id=2, x_m=0.0, y_m=length_m, z_m=0.0, floor_level="2F")
    c1 = AnalyticalMember(
        member_id=1, member_type="column", start_node=1, end_node=2, floor_level="GF", length_m=length_m
    )
    return ProjectState(
        project_info=ProjectInfo(
            project_id="TIM-CANT",
            project_name="Timoshenko Cantilever",
            materials=ProjectMaterialProperties(fc_mpa=fc_mpa, fy_mpa=415.0, concrete_density_kn_m3=24.0),
        ),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=length_m)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2], members=[c1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=fc_mpa, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[
                SectionDefinition(
                    section_id="C1", label="C1", category="column", width_mm=b_mm, depth_mm=h_mm
                )
            ],
            member_assignments=[MemberPropertyAssignment(member_id=1, section_id="C1")],
            options=SizingOptions(include_cracked_modifiers=False),
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 WX+", design_basis="LRFD", factors={"WX+": 1.0})],
            wind_summary=WindSummary(
                base_shear_x_kn=tip_load_kn,
                stories=[
                    StoryWindResult(
                        floor_level="2F",
                        elevation_m=length_m,
                        kz=1.0,
                        qz_kpa=1.0,
                        fx_kn=tip_load_kn,
                        fz_kn=0.0,
                    )
                ],
            ),
        ),
    )


def _make_released_beam(
    release_start: bool,
    release_end: bool,
    span_m: float = 4.0,
    w_kn_m: float = 25.0,
    b_mm: float = 350.0,
    h_mm: float = 700.0,
) -> ProjectState:
    """Build a stocky fixed-fixed beam with configurable end moment releases under UDL."""
    n1 = AnalyticalNode(
        node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="FIXED"
    )
    n2 = AnalyticalNode(
        node_id=2, x_m=span_m, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="FIXED"
    )
    b1 = AnalyticalMember(
        member_id=1,
        member_type="primary_beam",
        start_node=1,
        end_node=2,
        floor_level="2F",
        length_m=span_m,
    )
    return ProjectState(
        project_info=ProjectInfo(
            project_id="TIM-REL",
            project_name="Timoshenko Released Beam",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=24.0),
        ),
        levels=[Level(id="2F", elevation_m=0.0)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2], members=[b1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[
                SectionDefinition(
                    section_id="B1", label="B1", category="primary_beam", width_mm=b_mm, depth_mm=h_mm
                )
            ],
            member_assignments=[
                MemberPropertyAssignment(
                    member_id=1,
                    section_id="B1",
                    release_start_moment=release_start,
                    release_end_moment=release_end,
                )
            ],
            options=SizingOptions(include_cracked_modifiers=False),
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            beam_loads=[
                BeamDistributedLoad(
                    member_id=1, load_case="DL", load_shape="UNI", w1_kn_m=-w_kn_m, w2_kn_m=-w_kn_m, source="test"
                )
            ],
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 DL", design_basis="LRFD", factors={"DL": 1.0})],
        ),
    )


def test_shear_areas_rectangular_and_circular() -> None:
    b_m, h_m = 0.4, 0.8
    a_sy, a_sz = _shear_areas_m2(b_m, h_m, shape="rectangular")
    assert math.isclose(a_sy, (5.0 / 6.0) * b_m * h_m, rel_tol=1e-12)
    assert math.isclose(a_sz, (5.0 / 6.0) * b_m * h_m, rel_tol=1e-12)

    d_m = 0.6
    a_sy_c, a_sz_c = _shear_areas_m2(d_m, d_m, shape="circular")
    expected_c = 0.9 * (math.pi * d_m * d_m / 4.0)
    assert math.isclose(a_sy_c, expected_c, rel_tol=1e-12)
    assert math.isclose(a_sz_c, expected_c, rel_tol=1e-12)


def test_stocky_cantilever_timoshenko_exact_deflection() -> None:
    """Default solver (include_shear_deformation=True) matches exact Timoshenko cantilever deflection."""
    b_mm, h_mm, L, P = 400.0, 800.0, 2.5, 100.0
    p = _make_stocky_cantilever(b_mm=b_mm, h_mm=h_mm, length_m=L, tip_load_kn=P)
    res = solve_frame_dsm(p)  # default: include_shear_deformation=True

    mat = p.member_sizing.material
    e_mod = mat.ec_kn_m2
    g_mod = e_mod / (2.0 * (1.0 + mat.poisson))
    b_m, h_m = b_mm / 1000.0, h_mm / 1000.0
    iz = b_m * (h_m ** 3) / 12.0
    a_s = (5.0 / 6.0) * b_m * h_m

    delta_eb_mm = (P * (L ** 3) / (3.0 * e_mod * iz)) * 1000.0
    delta_shear_mm = (P * L / (g_mod * a_s)) * 1000.0
    delta_timo_mm = delta_eb_mm + delta_shear_mm

    disp_tip_mm = abs(res.case_displacements_mm["WX+"][2][0])
    rel_err = abs(disp_tip_mm - delta_timo_mm) / delta_timo_mm

    assert delta_shear_mm / delta_eb_mm > 0.05  # stocky beam has >7% shear deformation contribution
    assert rel_err < 1e-6, f"Timoshenko tip deflection error {rel_err:.2e} >= 1e-6"

    # Base moment and shear remain exact
    col = res.column_envelopes[1]
    assert math.isclose(col.mux_max_knm, P * L, rel_tol=1e-6)
    assert math.isclose(col.vu_max_kn, P, rel_tol=1e-6)


def test_stocky_cantilever_euler_bernoulli_toggle() -> None:
    """include_shear_deformation=False reproduces exact Euler-Bernoulli deflection."""
    b_mm, h_mm, L, P = 400.0, 800.0, 2.5, 100.0
    p = _make_stocky_cantilever(b_mm=b_mm, h_mm=h_mm, length_m=L, tip_load_kn=P)
    res_eb = solve_frame_dsm(p, include_shear_deformation=False)
    res_timo = solve_frame_dsm(p, include_shear_deformation=True)

    mat = p.member_sizing.material
    e_mod = mat.ec_kn_m2
    b_m, h_m = b_mm / 1000.0, h_mm / 1000.0
    iz = b_m * (h_m ** 3) / 12.0
    delta_eb_mm = (P * (L ** 3) / (3.0 * e_mod * iz)) * 1000.0

    disp_eb_mm = abs(res_eb.case_displacements_mm["WX+"][2][0])
    disp_timo_mm = abs(res_timo.case_displacements_mm["WX+"][2][0])
    rel_err = abs(disp_eb_mm - delta_eb_mm) / delta_eb_mm

    assert rel_err < 1e-6, f"Euler-Bernoulli tip deflection error {rel_err:.2e} >= 1e-6"
    assert disp_timo_mm > disp_eb_mm * 1.05


@pytest.mark.parametrize(
    ("release_start", "release_end"),
    [
        (True, False),
        (False, True),
        (True, True),
    ],
)
def test_end_released_timoshenko_beam_equilibrium_and_zero_release_moment(
    release_start: bool, release_end: bool
) -> None:
    """End-released Timoshenko beams satisfy global static equilibrium and zero moment at released ends."""
    L, w = 4.0, 25.0
    total_load = w * L
    p = _make_released_beam(release_start=release_start, release_end=release_end, span_m=L, w_kn_m=w)
    res = solve_frame_dsm(p, include_shear_deformation=True)

    env = res.beam_envelopes[1]
    rxn = {r.node_id: r for r in res.support_reactions}
    ry1 = rxn[1].max_lrfd_pu_kn
    ry2 = rxn[2].max_lrfd_pu_kn

    # Vertical force equilibrium: sum(Fy) = 0
    assert math.isclose(ry1 + ry2, total_load, rel_tol=1e-5)

    # Zero moment at released end(s)
    if release_start:
        assert abs(env.mu_neg_start_knm) < 1e-4
    if release_end:
        assert abs(env.mu_neg_end_knm) < 1e-4

    # Moment equilibrium about node 1 (SupportReaction values are rounded to 2 decimal places -> tol 0.02 kN·m)
    m_start = env.mu_neg_start_knm if not release_start else 0.0
    m_end = env.mu_neg_end_knm if not release_end else 0.0
    moment_residual = m_start - m_end + ry2 * L - (w * L * L / 2.0)
    assert abs(moment_residual) < 0.025, f"Moment equilibrium residual {moment_residual} kN·m"

    # For single-end release (propped cantilever), verify exact closed-form Timoshenko fixed-end moment:
    # M_fixed = w * L^2 / (2 * (4 + phi))
    if release_start != release_end:
        mat = p.member_sizing.material
        e_mod = mat.ec_kn_m2
        g_mod = e_mod / (2.0 * (1.0 + mat.poisson))
        b_m, h_m = 0.35, 0.70
        iz = b_m * (h_m ** 3) / 12.0
        a_s = (5.0 / 6.0) * b_m * h_m
        phi = 12.0 * e_mod * iz / (g_mod * a_s * L * L)
        m_fixed_exact = (w * L * L) / (2.0 * (4.0 + phi))
        m_fixed_actual = m_end if release_start else m_start
        assert math.isclose(m_fixed_actual, m_fixed_exact, rel_tol=1e-6)

    # For both ends pinned, exact simply-supported statics apply regardless of shear deformation
    if release_start and release_end:
        assert math.isclose(ry1, total_load / 2.0, rel_tol=1e-5)
        assert math.isclose(ry2, total_load / 2.0, rel_tol=1e-5)
        assert math.isclose(env.mu_pos_mid_knm, w * L * L / 8.0, rel_tol=1e-4)


def test_local_stiffness_symmetry_and_euler_bernoulli_reduction() -> None:
    """Timoshenko local stiffness matrix is symmetric and reduces identically to Euler-Bernoulli when disabled."""
    e_mod = 2.487e7
    g_mod = e_mod / 2.4
    b_m, h_m, L = 0.4, 0.8, 2.5
    area = b_m * h_m
    iy = h_m * (b_m ** 3) / 12.0
    iz = b_m * (h_m ** 3) / 12.0
    j_val = 0.005
    a_sy, a_sz = _shear_areas_m2(b_m, h_m)

    k_timo = _local_stiffness_12x12(
        e_mod, g_mod, area, j_val, iy, iz, L, a_sy_m2=a_sy, a_sz_m2=a_sz, include_shear_deformation=True
    )
    k_eb_flag = _local_stiffness_12x12(
        e_mod, g_mod, area, j_val, iy, iz, L, a_sy_m2=a_sy, a_sz_m2=a_sz, include_shear_deformation=False
    )
    k_eb_none = _local_stiffness_12x12(e_mod, g_mod, area, j_val, iy, iz, L)

    assert (abs(k_timo - k_timo.T)).max() < 1e-8
    assert (abs(k_eb_flag - k_eb_none)).max() < 1e-12
    # Timoshenko diagonal bending stiffness must be strictly softer than Euler-Bernoulli
    assert k_timo[1, 1] < k_eb_flag[1, 1]
    assert k_timo[2, 2] < k_eb_flag[2, 2]
