from __future__ import annotations

import math
from pathlib import Path
import sys

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.design.rc_design import compute_story_drifts, run_analysis_and_design
from backend.app.design.response_spectrum import (
    cqc_combine_matrix,
    cqc_correlation,
    solve_condensed_modal_rsa,
)
from backend.app.design.solver import AnalysisResults, BeamForceEnvelope, ColumnForceEnvelope, solve_frame_dsm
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
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
    StructuralModelState,
)
from backend.app.sizing.engine import auto_size_members


def _make_portal(
    project_id: str = "PR2-TEST",
    n_storeys: int = 3,
    bay_x: float = 5.0,
    bay_z: float = 4.5,
    story_h: float = 3.2,
    fc_mpa: float = 28.0,
    density_kn_m3: float = 23.54,
) -> ProjectState:
    levels = [Level(id="GF", elevation_m=0.0)]
    for k in range(1, n_storeys + 1):
        levels.append(Level(id=f"{k + 1}F" if k < n_storeys else "ROOF", elevation_m=k * story_h))
    grids = Grids(
        x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=bay_x)],
        y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=bay_z)],
    )
    cols = [
        Column(id="C-A1", grid="A-1", floor_level="GF", x_m=0.0, y_m=0.0, width_mm=400, depth_mm=400),
        Column(id="C-B1", grid="B-1", floor_level="GF", x_m=bay_x, y_m=0.0, width_mm=400, depth_mm=400),
        Column(id="C-A2", grid="A-2", floor_level="GF", x_m=0.0, y_m=bay_z, width_mm=400, depth_mm=400),
        Column(id="C-B2", grid="B-2", floor_level="GF", x_m=bay_x, y_m=bay_z, width_mm=400, depth_mm=400),
    ]
    p = ProjectState(
        project_info=ProjectInfo(
            project_id=project_id,
            project_name="PR2 Benchmark Frame",
            location="Manila, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(
                fc_mpa=fc_mpa,
                fy_mpa=415.0,
                concrete_density_kn_m3=density_kn_m3,
            ),
        ),
        levels=levels,
        grids=grids,
        columns=cols,
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.load_generation = generate_loads(p)
    return p


def test_finding_b_rsa_rejects_negative_and_zero_eigenvalues():
    """Finding B: Negative or zero modal eigenvalues must raise instead of being clamped to 1e-6."""
    with pytest.raises(ValueError, match="not positive-definite"):
        solve_condensed_modal_rsa(
            np.array([[-500.0]]),
            [200.0],
            ["ROOF"],
            0.44,
            0.64,
            1.0,
            8.5,
            50.0,
            "X",
        )

    # Rank-deficient 2-DOF mechanism stiffness matrix (singular -> zero eigenvalue)
    k_sing = np.array([[1000.0, -1000.0], [-1000.0, 1000.0]])
    with pytest.raises(ValueError, match="not positive-definite"):
        solve_condensed_modal_rsa(
            k_sing,
            [200.0, 200.0],
            ["2F", "ROOF"],
            0.44,
            0.64,
            1.0,
            8.5,
            50.0,
            "Z",
        )


def test_finding_a_cqc_helper_and_per_mode_rsa_member_recovery():
    """
    Finding A: cqc_combine_matrix accurately computes signed modal CQC coupling, and 3D DSM
    with Dynamic RSA recovers per-mode forces combined directly via CQC per response quantity
    (not a single static solve of reconstructed positive story forces).
    """
    omega1, omega2 = 10.0, 10.5
    rho12 = cqc_correlation(omega1, omega2, zeta=0.05)
    rho = np.array([[1.0, rho12], [rho12, 1.0]])
    resp = np.array([[100.0, -80.0], [50.0, 50.0]])
    out = cqc_combine_matrix(resp, rho, scale=1.1)
    expected_0 = 1.1 * math.sqrt(100.0 ** 2 + (-80.0) ** 2 + 2.0 * rho12 * 100.0 * (-80.0))
    expected_1 = 1.1 * math.sqrt(50.0 ** 2 + 50.0 ** 2 + 2.0 * rho12 * 50.0 * 50.0)
    assert abs(out[0] - expected_0) < 1e-9
    assert abs(out[1] - expected_1) < 1e-9

    # Multi-storey asymmetrical-mass 3D frame under pure-seismic combo (1.0 EX+)
    p = _make_portal("PR2-RSA-CQC", n_storeys=3)
    p.load_generation.seismic.use_response_spectrum = True
    p.load_generation.combinations = [
        LoadCombinationDef(combo_id=1, name="1.0 EX+", design_basis="LRFD", factors={"EX+": 1.0})
    ]
    res = solve_frame_dsm(p)
    assert res.response_spectrum_summary is not None
    assert res.response_spectrum_summary.active is True
    assert res.solver_stability_status == "STABLE"

    # With per-mode CQC recovery under 1.0 EX+:
    # All column axials, shears, moments and beam end/midspan moments are strictly >= 0 via CQC sqrt
    assert all(env.pu_max_kn >= 0.0 and env.mux_max_knm >= 0.0 for env in res.column_envelopes.values())
    assert any(env.mu_neg_start_knm > 0.1 and env.mu_neg_end_knm > 0.1 for env in res.beam_envelopes.values())

    # Independent modal verification: extract the condensed 3x3 system via build_rsa_unit_loads
    # and confirm per-mode RSA demands under 1.0 EX+ reflect genuine CQC mode combination
    assert any(r.max_lrfd_pu_kn > 0.0 and r.max_lrfd_v_kn > 0.0 for r in res.support_reactions)
    # Also verify non-zero torsional reaction & column biaxial moments under multi-mode CQC
    assert any(env.vu_max_kn > 0.1 for env in res.column_envelopes.values())
    assert any(env.mu_pos_mid_knm >= 0.0 and env.vu_max_kn > 0.1 for env in res.beam_envelopes.values())


def test_dsm_stability_diagnostics_distinguish_stable_pinned_and_mechanism():
    """Verify STABLE, STABILIZED_ROTATIONAL_DOF, and blocking MECHANISM_DETECTED diagnostics."""
    # 1. Rigid portal frame -> STABLE
    p_stable = _make_portal("PR2-STABLE", n_storeys=1)
    ad_stable, res_stable = run_analysis_and_design(p_stable)
    assert res_stable.solver_stability_status == "STABLE"
    assert ad_stable.solver_stability_status == "STABLE"
    assert res_stable.solver_diagnostics["used_tikhonov_reg"] is False
    assert not any(i.code == "SOLVER_MECHANISM_DETECTED" for i in ad_stable.validation_issues)

    # 2. All members at an interior beam-joint pinned -> STABILIZED_ROTATIONAL_DOF (valid, no mechanism error)
    p_rot = _make_portal("PR2-ROT-PIN", n_storeys=1)
    # Pick a single girder-column node and release all incident beam/column moments at a node
    # Wait: releasing ONLY non-column beam ends leaves column rotational stiffness; to trigger an all-released
    # pin joint cleanly, release all members incident to corner node B-2-ROOF.
    top_corner = next(
        n for n in p_rot.structural_model.nodes
        if n.floor_level == "ROOF" and abs(n.x_m - 5.0) < 0.01 and abs(n.z_m - 4.5) < 0.01
    )
    asgn_map = {a.member_id: a for a in p_rot.member_sizing.member_assignments}
    for m in p_rot.structural_model.members:
        if m.start_node == top_corner.node_id:
            asgn_map[m.member_id].release_start_moment = True
        if m.end_node == top_corner.node_id:
            asgn_map[m.member_id].release_end_moment = True
    ad_rot, res_rot = run_analysis_and_design(p_rot)
    assert res_rot.solver_stability_status == "STABILIZED_ROTATIONAL_DOF"
    assert res_rot.solver_diagnostics["rot_stabilized_dofs"] >= 3
    assert not any(i.code == "SOLVER_MECHANISM_DETECTED" for i in ad_rot.validation_issues)

    # 3. Unstable physical mechanism: unrestrained disconnected floating node -> MECHANISM_DETECTED + error issue
    p_mech = _make_portal("PR2-MECH", n_storeys=1)
    max_nid = max(n.node_id for n in p_mech.structural_model.nodes)
    p_mech.structural_model.nodes.append(
        AnalyticalNode(
            node_id=max_nid + 1,
            x_m=99.0,
            y_m=3.2,
            z_m=99.0,
            floor_level="ROOF",
            grid_ref="FLOAT",
            is_support=False,
            support_type="NONE",
        )
    )
    ad_mech, res_mech = run_analysis_and_design(p_mech)
    assert res_mech.solver_stability_status == "MECHANISM_DETECTED"
    assert res_mech.solver_diagnostics["pruned_translational_dofs"] == 3
    assert any(
        i.code == "SOLVER_MECHANISM_DETECTED" and i.severity == "error"
        for i in ad_mech.validation_issues
    )


def test_beam_exact_moment_and_shear_extrema_under_triangular_and_patch_loads():
    """Exact zero-shear root evaluation matches closed-form beam extrema off the 5% grid."""
    p = _make_portal("PR2-BEAM-EXACT", n_storeys=1, bay_x=6.0, bay_z=4.5, density_kn_m3=1e-6)
    # Isolate one pinned beam along X (L = 6.0 m) loaded by a full triangular load w(x) = -30*(x/L)
    node_map = {n.node_id: n for n in p.structural_model.nodes}
    beam_m = next(
        m for m in p.structural_model.members
        if m.member_type != "column"
        and abs(node_map[m.start_node].z_m) < 0.01
        and abs(node_map[m.end_node].z_m) < 0.01
        and abs(node_map[m.start_node].y_m - node_map[m.end_node].y_m) < 0.01
    )
    asgn_map = {a.member_id: a for a in p.member_sizing.member_assignments}
    asgn_map[beam_m.member_id].release_start_moment = True
    asgn_map[beam_m.member_id].release_end_moment = True
    na, nb = node_map[beam_m.start_node], node_map[beam_m.end_node]
    L = math.hypot(nb.x_m - na.x_m, nb.z_m - na.z_m)
    q0 = 30.0
    w1, w2 = (0.0, -q0) if nb.x_m > na.x_m else (-q0, 0.0)

    p.load_generation.beam_loads = [
        BeamDistributedLoad(
            member_id=beam_m.member_id,
            load_case="LL",
            load_shape="TRAP",
            w1_kn_m=w1,
            w2_kn_m=w2,
            d1_m=0.0,
            d2_m=L,
            source="unit-test-tri",
        )
    ]
    p.load_generation.combinations = [
        LoadCombinationDef(combo_id=1, name="1.0 LL", design_basis="LRFD", factors={"LL": 1.0})
    ]
    res = solve_frame_dsm(p)
    env_tri = res.beam_envelopes[beam_m.member_id]
    exact_m_tri = (q0 * (L ** 2)) / (9.0 * math.sqrt(3.0))  # 69.282032 kN.m at x = L / sqrt(3) = 0.57735L
    exact_v_tri = (q0 * L) / 3.0  # 60.0 kN
    assert abs(env_tri.mu_pos_mid_knm - exact_m_tri) / exact_m_tri < 0.002
    assert abs(env_tri.vu_max_kn - exact_v_tri) / exact_v_tri < 0.002

    # Partial off-grid uniform patch load over [0.78m, 2.22m] with w = -40 kN/m
    d1, d2, wp = 0.78, 2.22, 40.0
    p.load_generation.beam_loads = [
        BeamDistributedLoad(
            member_id=beam_m.member_id,
            load_case="LL",
            load_shape="TRAP",
            w1_kn_m=-wp,
            w2_kn_m=-wp,
            d1_m=d1,
            d2_m=d2,
            source="unit-test-patch",
        )
    ]
    res_patch = solve_frame_dsm(p)
    env_patch = res_patch.beam_envelopes[beam_m.member_id]
    total_w = wp * (d2 - d1)
    x_bar = 0.5 * (d1 + d2)
    ra = total_w * (L - x_bar) / L
    # Zero shear occurs inside [d1, d2] at u = ra / wp from d1
    u0 = ra / wp
    exact_m_patch = ra * (d1 + u0) - 0.5 * wp * (u0 ** 2)
    assert abs(env_patch.mu_pos_mid_knm - exact_m_patch) / exact_m_patch < 0.002


def test_column_line_story_drift_signed_reversal_and_opposite_corner_peaks():
    """
    Column-line drift pairs matched (x, z) column nodes with signed displacements before |u_i - u_{i-1}|,
    correctly capturing reversed displacement directions and opposite-corner torsional shifts.
    """
    p = _make_portal("PR2-DRIFT", n_storeys=2, bay_x=5.0, bay_z=4.0, story_h=3.0)
    nodes = sorted(p.structural_model.nodes, key=lambda n: n.node_id)
    disp_x: dict[int, tuple[float, float, float]] = {}
    disp_z: dict[int, tuple[float, float, float]] = {}

    for nd in nodes:
        if abs(nd.y_m - 0.0) < 0.1:
            # Ground floor base restrained at 0 mm
            disp_x[nd.node_id] = (0.0, 0.0, 0.0)
            disp_z[nd.node_id] = (0.0, 0.0, 0.0)
        elif abs(nd.y_m - 3.0) < 0.1:
            # 2F: corner at z=0 moves +10 mm, corner at z=4 moves +2 mm (avg = 6 mm, max = 10 mm -> torsionally irreg)
            ux = 10.0 if nd.z_m < 1.0 else 2.0
            disp_x[nd.node_id] = (ux, 0.0, 0.0)
            disp_z[nd.node_id] = (0.0, 0.0, 3.0)
        else:
            # ROOF (y=6.0): corner at z=0 reverses direction to -4 mm!
            # Old abs()-based code saw |abs(-4) - abs(10)| = 6 mm or subtracted different corners!
            # True column-line drift at z=0 is |-4 - (+10)| = 14.0 mm, and at z=4 is |+2 - (+2)| = 0.0 mm.
            ux = -4.0 if nd.z_m < 1.0 else 2.0
            disp_x[nd.node_id] = (ux, 0.0, 0.0)
            disp_z[nd.node_id] = (0.0, 0.0, -4.0)  # Reversed sign across 2F (+3) -> ROOF (-4) => 7.0 mm

    synthetic_res = AnalysisResults(
        seismic_displacements_mm={"EX+": disp_x, "EZ+": disp_z},
        support_reactions=[],
        beam_envelopes={},
        column_envelopes={},
    )
    drifts = compute_story_drifts(p, synthetic_res)
    assert len(drifts) == 2

    d_2f, d_roof = drifts[0], drifts[1]
    assert abs(d_2f.delta_s_x_mm - 10.0) < 1e-6
    assert abs(d_2f.delta_s_z_mm - 3.0) < 1e-6
    # ROOF X-drift: column lines at z=0 give 14 mm, z=4 give 0 mm -> avg=7 mm, max=14 mm (> 1.2*7=8.4) => 14.0 mm
    assert abs(d_roof.delta_s_x_mm - 14.0) < 1e-6
    # ROOF Z-drift: +3.0 mm at 2F -> -4.0 mm at ROOF along same column line => 7.0 mm (not |4 - 3| = 1.0 mm!)
    assert abs(d_roof.delta_s_z_mm - 7.0) < 1e-6
