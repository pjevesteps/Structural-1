"""Focused unit tests for Timoshenko shear deformation in the 3D DSM solver."""

from __future__ import annotations

import math
from pathlib import Path
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.design.solver import (
    _local_stiffness_12x12,
    _shear_areas_m2,
    compute_lateral_story_displacements,
    solve_frame_dsm,
)
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.models import (
    AnalyticalMember,
    AnalyticalNode,
    BeamDistributedLoad,
    Column,
    GridLine,
    Grids,
    Level,
    LoadCombinationDef,
    LoadGenerationOptions,
    LoadGenerationState,
    MaterialProperties,
    MemberPropertyAssignment,
    MemberSizingState,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
    SectionDefinition,
    SeismicParameters,
    SeismicSummary,
    SizingOptions,
    StorySeismicResult,
    StoryWindResult,
    StructuralModelState,
    WindSummary,
)
from backend.app.sizing.engine import auto_size_members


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


def test_circular_shear_area_and_lateral_displacement_stiffness() -> None:
    """ENG-05: Circular sections use mean diameter for shear area and circular A/Iz/Iy/J in Rayleigh lateral drift."""
    a_sy, a_sz = _shear_areas_m2(0.40, 0.60, "circular")
    expected_area = math.pi * (0.50 ** 2) / 4.0
    assert a_sy == pytest.approx(0.9 * expected_area, rel=1e-9)
    assert a_sz == pytest.approx(0.9 * expected_area, rel=1e-9)

    def _build_single_bay(shape: str) -> ProjectState:
        p = ProjectState(
            project_info=ProjectInfo(
                project_id=f"CIRC-{shape.upper()}",
                project_name=f"Circular {shape}",
                materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=24.0),
            ),
            levels=[Level(id="1F", elevation_m=0.0), Level(id="ROOF", elevation_m=3.5)],
            grids=Grids(
                x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=5.0)],
                y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=5.0)],
            ),
            columns=[
                Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=500.0, depth_mm=500.0),
                Column(id="C2", grid="B-1", x_m=5.0, y_m=0.0, width_mm=500.0, depth_mm=500.0),
                Column(id="C3", grid="A-2", x_m=0.0, y_m=5.0, width_mm=500.0, depth_mm=500.0),
                Column(id="C4", grid="B-2", x_m=5.0, y_m=5.0, width_mm=500.0, depth_mm=500.0),
            ],
        )
        p.structural_model = generate_structural_model(p)
        p.member_sizing = auto_size_members(p)
        for sec in p.member_sizing.sections:
            if sec.category == "column":
                sec.shape = shape
                sec.width_mm = 500.0
                sec.depth_mm = 500.0
        p.load_generation = generate_loads(p)
        return p

    p_circ = _build_single_bay("circular")
    p_rect = _build_single_bay("rectangular")
    disp_circ = compute_lateral_story_displacements(p_circ, [("ROOF", 3.5, 100.0, 100.0)])
    disp_rect = compute_lateral_story_displacements(p_rect, [("ROOF", 3.5, 100.0, 100.0)])
    dx_circ_m, dz_circ_m = disp_circ["ROOF"]
    dx_rect_m, _ = disp_rect["ROOF"]
    # Circular I = pi*d^4/64 vs rectangular d^4/12 -> circular displacement is ~1.70x softer (not equal!)
    assert dx_circ_m > dx_rect_m * 1.40
    assert dz_circ_m > 0.0

    # Must match solve_frame_dsm circular column stiffness when subjected to matching nodal lateral force
    p_circ.load_generation.wind_summary = WindSummary(
        stories=[StoryWindResult(floor_level="ROOF", elevation_m=3.5, kz=0.85, qz_kpa=1.0, fx_kn=100.0, fz_kn=0.0)]
    )
    p_circ.load_generation.beam_loads = []
    res_dsm = solve_frame_dsm(p_circ)
    roof_nids = [n.node_id for n in p_circ.structural_model.nodes if abs(n.y_m - 3.5) <= 0.1]
    avg_dsm_m = sum(abs(res_dsm.case_displacements_mm["WX+"][nid][0]) / 1000.0 for nid in roof_nids) / len(roof_nids)
    assert dx_circ_m == pytest.approx(avg_dsm_m, rel=5e-2)


def test_dual_sign_accidental_torsion_mirrors_asymmetric_demands() -> None:
    """ENG-06: Both +e_acc and -e_acc are evaluated internally regardless of which side is stiffer."""

    def _run_eccentric(stiff_on_z0: bool) -> tuple[float, float]:
        w_z0 = 600.0 if stiff_on_z0 else 300.0
        w_z6 = 300.0 if stiff_on_z0 else 600.0
        p = ProjectState(
            project_info=ProjectInfo(
                project_id="TORS-MIRROR",
                project_name="Mirror",
                materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=24.0),
            ),
            levels=[Level(id="1F", elevation_m=0.0), Level(id="ROOF", elevation_m=3.5)],
            grids=Grids(
                x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0)],
                y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=6.0)],
            ),
            columns=[
                Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=w_z0, depth_mm=w_z0),
                Column(id="C2", grid="B-1", x_m=6.0, y_m=0.0, width_mm=w_z0, depth_mm=w_z0),
                Column(id="C3", grid="A-2", x_m=0.0, y_m=6.0, width_mm=w_z6, depth_mm=w_z6),
                Column(id="C4", grid="B-2", x_m=6.0, y_m=6.0, width_mm=w_z6, depth_mm=w_z6),
            ],
        )
        p.structural_model = generate_structural_model(p)
        p.member_sizing = auto_size_members(p)
        p.member_sizing.sections.extend([
            SectionDefinition(section_id="C_STIFF", label="600x600", category="column", width_mm=600, depth_mm=600),
            SectionDefinition(section_id="C_FLEX", label="300x300", category="column", width_mm=300, depth_mm=300),
        ])
        node_by_id = {n.node_id: n for n in p.structural_model.nodes}
        for asgn in p.member_sizing.member_assignments:
            m = next(mm for mm in p.structural_model.members if mm.member_id == asgn.member_id)
            if m.member_type == "column":
                zc = node_by_id[m.start_node].z_m
                is_stiff = (zc < 1.0) if stiff_on_z0 else (zc > 5.0)
                asgn.section_id = "C_STIFF" if is_stiff else "C_FLEX"
        p.load_generation = generate_loads(p)
        p.load_generation.beam_loads = []
        p.load_generation.wind_summary = None
        p.load_generation.combinations = [
            LoadCombinationDef(combo_id=1, name="1.0 EX+", design_basis="LRFD", factors={"EX+": 1.0})
        ]
        res = solve_frame_dsm(p)
        max_col_mu = max(c.mux_max_knm for c in res.column_envelopes.values())
        max_col_vu = max(c.vu_max_kn for c in res.column_envelopes.values())
        return max_col_mu, max_col_vu

    mu_a, vu_a = _run_eccentric(True)
    mu_b, vu_b = _run_eccentric(False)
    assert mu_a == pytest.approx(mu_b, rel=1e-4)
    assert vu_a == pytest.approx(vu_b, rel=1e-4)


def test_3d_coupled_rsa_torsional_coupling_vs_symmetric() -> None:
    """ENG-07: Coupled 3D (UX, UZ, RY) condensation produces coupled torsional modal forces on eccentric 3D frames."""

    def _build_2f(eccentric: bool) -> ProjectState:
        w_z6 = 300.0 if eccentric else 600.0
        p = ProjectState(
            project_info=ProjectInfo(
                project_id="RSA-3D",
                project_name="3D RSA",
                materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=24.0),
            ),
            levels=[Level(id="1F", elevation_m=0.0), Level(id="2F", elevation_m=3.5), Level(id="ROOF", elevation_m=7.0)],
            grids=Grids(
                x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0)],
                y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=6.0)],
            ),
            columns=[
                Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=600.0, depth_mm=600.0),
                Column(id="C2", grid="B-1", x_m=6.0, y_m=0.0, width_mm=600.0, depth_mm=600.0),
                Column(id="C3", grid="A-2", x_m=0.0, y_m=6.0, width_mm=w_z6, depth_mm=w_z6),
                Column(id="C4", grid="B-2", x_m=6.0, y_m=6.0, width_mm=w_z6, depth_mm=w_z6),
            ],
        )
        p.structural_model = generate_structural_model(p)
        p.member_sizing = auto_size_members(p)
        p.member_sizing.sections.extend([
            SectionDefinition(section_id="C_STIFF", label="600x600", category="column", width_mm=600, depth_mm=600),
            SectionDefinition(section_id="C_FLEX", label="300x300", category="column", width_mm=300, depth_mm=300),
        ])
        node_by_id = {n.node_id: n for n in p.structural_model.nodes}
        for asgn in p.member_sizing.member_assignments:
            m = next(mm for mm in p.structural_model.members if mm.member_id == asgn.member_id)
            if m.member_type == "column":
                if eccentric:
                    asgn.section_id = "C_STIFF" if node_by_id[m.start_node].z_m < 1.0 else "C_FLEX"
                else:
                    asgn.section_id = "C_STIFF"
        p.load_generation = generate_loads(p)
        p.load_generation.seismic.use_response_spectrum = True
        return p

    p_sym = _build_2f(False)
    p_ecc = _build_2f(True)
    res_sym = solve_frame_dsm(p_sym)
    res_ecc = solve_frame_dsm(p_ecc)

    assert res_sym.response_spectrum_summary is not None
    assert res_ecc.response_spectrum_summary is not None
    assert len(res_ecc.response_spectrum_summary.modes_x) == 2
    # Stiffer symmetric frame has shorter fundamental period than softer eccentric frame
    assert res_ecc.response_spectrum_summary.modes_x[0].period_sec > res_sym.response_spectrum_summary.modes_x[0].period_sec

    # Inspect modal payload directly via solver's 3D coupled RSA engine
    from backend.app.design.response_spectrum import compute_response_spectrum_summary

    nodes_e = sorted(p_ecc.structural_model.nodes, key=lambda n: n.node_id)
    n_idx_e = {n.node_id: i for i, n in enumerate(nodes_e)}
    from backend.app.design.solver import _rotation_matrix_3x3, _transform_12x12

    n_dof = len(nodes_e) * 6
    K_e = np.zeros((n_dof, n_dof), dtype=float)
    mat = p_ecc.member_sizing.material
    e_m = mat.ec_kn_m2
    g_m = e_m / (2.0 * (1.0 + mat.poisson))
    sec_by_id = {s.section_id: s for s in p_ecc.member_sizing.sections}
    asgn_by_mid = {a.member_id: a for a in p_ecc.member_sizing.member_assignments}
    node_by_id = {n.node_id: n for n in nodes_e}
    for m in p_ecc.structural_model.members:
        asgn = asgn_by_mid[m.member_id]
        sec = sec_by_id[asgn.section_id]
        b_m, h_m = sec.width_mm / 1000.0, sec.depth_mm / 1000.0
        r3, L = _rotation_matrix_3x3(node_by_id[m.start_node], node_by_id[m.end_node], asgn.beta_angle_deg)
        T = _transform_12x12(r3)
        k_loc = _local_stiffness_12x12(
            e_m, g_m, b_m * h_m, 0.141 * min(b_m, h_m) ** 4, h_m * (b_m ** 3) / 12.0, b_m * (h_m ** 3) / 12.0, L
        )
        dofs = list(range(n_idx_e[m.start_node] * 6, n_idx_e[m.start_node] * 6 + 6)) + list(
            range(n_idx_e[m.end_node] * 6, n_idx_e[m.end_node] * 6 + 6)
        )
        K_e[np.ix_(dofs, dofs)] += T.T @ k_loc @ T
    rest = {b + o for nd in nodes_e if nd.is_support for b in (n_idx_e[nd.node_id] * 6,) for o in range(6)}
    free = [i for i in range(n_dof) if i not in rest]
    _, _, payload_e = compute_response_spectrum_summary(
        K_e[np.ix_(free, free)],
        free,
        n_dof,
        nodes_e,
        n_idx_e,
        p_ecc.load_generation.seismic_summary,
        p_ecc.load_generation.seismic,
        return_modal_payload=True,
    )
    f3_x = payload_e["X"]["modal_story_forces_3d"]
    assert f3_x.shape == (6, 2, 3)
    # Torsional coupling under X excitation must produce significant My and cross-axis Fz modal forces
    assert float(np.max(np.abs(f3_x[:, :, 2]))) > 1.0


def test_pdelta_amplifies_wind_and_gravity_sway_equilibrium() -> None:
    """Residual ENG-01: When use_pdelta=True, wind (WX+) and sway-asymmetric gravity (DL) undergo [K + K_G] amplification."""
    p = ProjectState(
        project_info=ProjectInfo(
            project_id="PD-WIND-DL",
            project_name="PDelta Wind DL",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=24.0),
        ),
        levels=[Level(id="1F", elevation_m=0.0), Level(id="ROOF", elevation_m=5.0)],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=4.0)],
        ),
        columns=[
            Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=250.0, depth_mm=250.0),
            Column(id="C2", grid="B-1", x_m=6.0, y_m=0.0, width_mm=450.0, depth_mm=450.0),
            Column(id="C3", grid="A-2", x_m=0.0, y_m=4.0, width_mm=250.0, depth_mm=250.0),
            Column(id="C4", grid="B-2", x_m=6.0, y_m=4.0, width_mm=450.0, depth_mm=450.0),
        ],
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.member_sizing.sections.extend([
        SectionDefinition(section_id="C_SLIM", label="250x250", category="column", width_mm=250, depth_mm=250),
        SectionDefinition(section_id="C_BIG", label="450x450", category="column", width_mm=450, depth_mm=450),
    ])
    node_by_id = {n.node_id: n for n in p.structural_model.nodes}
    for asgn in p.member_sizing.member_assignments:
        m = next(mm for mm in p.structural_model.members if mm.member_id == asgn.member_id)
        if m.member_type == "column":
            asgn.section_id = "C_SLIM" if node_by_id[m.start_node].x_m < 1.0 else "C_BIG"
    p.load_generation = generate_loads(p)
    # Heavy gravity DL on beams to induce noticeable K_G softening
    for bld in p.load_generation.beam_loads:
        if bld.load_case == "DL":
            bld.w1_kn_m -= 80.0
            bld.w2_kn_m -= 80.0
    p.load_generation.wind_summary = WindSummary(
        stories=[StoryWindResult(floor_level="ROOF", elevation_m=5.0, kz=0.85, qz_kpa=1.0, fx_kn=120.0, fz_kn=0.0)]
    )
    p.load_generation.combinations = [
        LoadCombinationDef(combo_id=1, name="1.2 DL + 1.0 WX+", design_basis="LRFD", factors={"DL": 1.2, "WX+": 1.0})
    ]

    p_lin = p.model_copy(deep=True)
    p_lin.load_generation.seismic.use_pdelta = False
    res_lin = solve_frame_dsm(p_lin)

    p_pd = p.model_copy(deep=True)
    p_pd.load_generation.seismic.use_pdelta = True
    res_pd = solve_frame_dsm(p_pd)

    roof_nid = next(n.node_id for n in p.structural_model.nodes if abs(n.y_m - 5.0) <= 0.1)
    ux_wx_lin = abs(res_lin.case_displacements_mm["WX+"][roof_nid][0])
    ux_wx_pd = abs(res_pd.case_displacements_mm["WX+"][roof_nid][0])
    ux_dl_lin = abs(res_lin.case_displacements_mm["DL"][roof_nid][0])
    ux_dl_pd = abs(res_pd.case_displacements_mm["DL"][roof_nid][0])
    assert ux_wx_pd > ux_wx_lin * 1.01
    assert ux_dl_pd > ux_dl_lin * 1.01
    # Vertical equilibrium holds identically under P-Delta
    assert abs(res_pd.primary_vertical_reactions_kn["DL"] - res_pd.primary_vertical_applied_kn["DL"]) < 0.05
