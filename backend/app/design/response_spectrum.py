"""
NSCP 2015 Section 208.5.3 — Dynamic Response Spectrum Analysis (RSA) Engine
===========================================================================
Implements Guyan-condensed lumped-mass modal eigenvalue extraction, NSCP 2015
Figure 208-3 design response spectrum Sa(T), Der Kiureghian Complete Quadratic
Combination (CQC, 5% damping), and NSCP Sec. 208.5.3.5 base-shear scaling.
"""
from __future__ import annotations

import math
from typing import Literal

import numpy as np

from ..models import ModalModeResult, ResponseSpectrumSummary

G_ACCEL = 9.81  # m/s^2


def nscp2015_spectral_accel_g(period_sec: float, ca: float, cv: float) -> float:
    """
    NSCP 2015 Figure 208-3 Elastic Design Response Spectrum Sa(T) in units of g:
      Ts = Cv / (2.5 * Ca),  T0 = 0.2 * Ts
      - T <= 0:         Sa = Ca
      - 0 < T < T0:     Sa = Ca * (1.0 + 1.5 * T / T0)
      - T0 <= T <= Ts:  Sa = 2.5 * Ca
      - T > Ts:         Sa = Cv / T
    """
    ca_v = max(float(ca), 1e-6)
    cv_v = max(float(cv), 1e-6)
    ts = cv_v / (2.5 * ca_v)
    t0 = 0.2 * ts
    t = max(0.0, float(period_sec))
    if t <= 1e-9:
        return ca_v
    if t < t0:
        return ca_v * (1.0 + 1.5 * (t / t0))
    if t <= ts:
        return 2.5 * ca_v
    return cv_v / t


def cqc_correlation(omega_i: float, omega_j: float, zeta: float = 0.05) -> float:
    """Der Kiureghian (1981) CQC modal correlation coefficient rho_ij for damping zeta."""
    if omega_i <= 1e-9 or omega_j <= 1e-9:
        return 1.0 if abs(omega_i - omega_j) <= 1e-9 else 0.0
    r = omega_j / omega_i
    num = 8.0 * (zeta ** 2) * (1.0 + r) * (r ** 1.5)
    den = ((1.0 - r * r) ** 2) + 4.0 * (zeta ** 2) * r * ((1.0 + r) ** 2)
    return float(num / max(den, 1e-12))


def cqc_combine_matrix(
    modal_resp: np.ndarray,
    rho: np.ndarray,
    scale: float = 1.0,
) -> np.ndarray:
    """Combine modal response array (..., n_modes) using CQC correlation matrix rho (n_modes, n_modes)."""
    arr = np.asarray(modal_resp, dtype=float)
    val2 = np.einsum("...i,ij,...j->...", arr, rho, arr)
    return float(scale) * np.sqrt(np.maximum(val2, 0.0))


def solve_condensed_modal_rsa(
    k_cond_kn_m: np.ndarray,
    weights_kn: list[float],
    floor_levels: list[str],
    ca: float,
    cv: float,
    importance_i: float,
    r_factor: float,
    v_static_kn: float,
    direction: Literal["X", "Z"],
    is_irregular: bool = False,
    zeta: float = 0.05,
) -> dict:
    """
    Solve the N_s x N_s Guyan-condensed story eigenvalue problem K_s * phi = w^2 * M_s * phi,
    evaluate NSCP 2015 Figure 208-3 spectral accelerations, combine story shears via CQC,
    and apply NSCP Sec. 208.5.3.5 base-shear scaling (0.90 regular, 1.00 irregular).

    floor_levels and weights_kn MUST be ordered bottom-to-top (lowest elevated floor -> roof).
    """
    n = len(weights_kn)
    if n == 0 or k_cond_kn_m.shape != (n, n):
        return {
            "modes": [],
            "v_unscaled_kn": 0.0,
            "scale_factor": 1.0,
            "v_scaled_kn": 0.0,
            "story_shears_kn": {},
            "story_forces_kn": [],
            "total_mass_pct": 0.0,
        }

    # Symmetrize condensed stiffness matrix & build lumped mass vector (tonnes = kN / g)
    if not (np.all(np.isfinite(k_cond_kn_m)) and np.all(np.isfinite(weights_kn))):
        raise ValueError(f"Non-finite stiffness or mass entries in {direction}-direction modal system.")
    K_s = 0.5 * (k_cond_kn_m + k_cond_kn_m.T)
    m_vec = np.array([max(float(w), 1e-3) / G_ACCEL for w in weights_kn], dtype=float)
    total_mass = float(np.sum(m_vec))

    # Transform to standard symmetric eigenvalue problem: A * psi = w^2 * psi, A = M^(-1/2) K M^(-1/2)
    inv_sqrt_m = 1.0 / np.sqrt(m_vec)
    A = (inv_sqrt_m[:, None] * K_s) * inv_sqrt_m[None, :]
    eigvals, eigvecs = np.linalg.eigh(A)

    # Sort ascending by eigenvalue (lowest frequency / longest period = Mode 1)
    order = np.argsort(eigvals)
    eigvals = eigvals[order]
    eigvecs = eigvecs[:, order]
    if not np.all(np.isfinite(eigvals)):
        raise ValueError(f"Non-finite modal eigenvalues encountered in {direction}-direction.")
    max_eig = float(np.max(eigvals))
    min_eig = float(eigvals[0])
    min_tol = max(1e-6, max_eig * 1e-12)
    if max_eig <= 0.0 or min_eig <= min_tol:
        raise ValueError(
            f"Condensed stiffness matrix in {direction}-direction is not positive-definite "
            f"(min eigenvalue={min_eig:.3e}, max={max_eig:.3e}); check structural stability/supports."
        )

    omegas = np.sqrt(eigvals)
    ones = np.ones(n, dtype=float)

    modes: list[ModalModeResult] = []
    # modal_story_shears[mode_idx, story_idx] (kN), modal_story_forces[mode_idx, story_idx] (kN)
    modal_story_shears = np.zeros((n, n), dtype=float)
    modal_story_forces = np.zeros((n, n), dtype=float)
    cum_mass_pct = 0.0

    for m_idx in range(n):
        omega = float(omegas[m_idx])
        period = (2.0 * math.pi) / omega
        freq_hz = omega / (2.0 * math.pi)
        # Mode shape phi = M^(-1/2) * psi
        phi = inv_sqrt_m * eigvecs[:, m_idx]
        # Normalize so roof component >= 0 for consistent sign convention
        if phi[-1] < 0:
            phi = -phi

        m_gen = float(np.dot(phi, m_vec * phi))
        L_m = float(np.dot(phi, m_vec * ones))
        gamma_m = L_m / max(m_gen, 1e-12)
        eff_mass = (L_m * L_m) / max(m_gen, 1e-12)
        mass_pct = (eff_mass / max(total_mass, 1e-9)) * 100.0
        cum_mass_pct = min(100.0, cum_mass_pct + mass_pct)

        sa_g = nscp2015_spectral_accel_g(period, ca, cv)
        # Design spectral acceleration reduced by I/R (m/s^2)
        sa_design_ms2 = (importance_i / max(r_factor, 1.0)) * sa_g * G_ACCEL

        # Modal lateral forces at each story (kN) = gamma_m * m_k * phi_k * Sa_d
        f_modal = gamma_m * m_vec * phi * sa_design_ms2
        modal_story_forces[m_idx, :] = f_modal
        # Cumulative story shear from top down
        v_modal = np.cumsum(f_modal[::-1])[::-1]
        modal_story_shears[m_idx, :] = v_modal

        modes.append(
            ModalModeResult(
                mode_no=m_idx + 1,
                direction=direction,
                period_sec=round(period, 4),
                frequency_hz=round(freq_hz, 3),
                sa_g=round(sa_g, 4),
                mass_participation_pct=round(mass_pct, 2),
                cumulative_mass_pct=round(cum_mass_pct, 2),
                modal_base_shear_kn=round(abs(float(v_modal[0])), 2),
            )
        )

    # CQC combination for each story shear (kN)
    rho = np.zeros((n, n), dtype=float)
    for i in range(n):
        for j in range(n):
            rho[i, j] = cqc_correlation(float(omegas[i]), float(omegas[j]), zeta=zeta)

    cqc_shears = np.zeros(n, dtype=float)
    for k in range(n):
        vk_modes = modal_story_shears[:, k]
        val2 = float(vk_modes @ rho @ vk_modes)
        cqc_shears[k] = math.sqrt(max(val2, 0.0))

    v_unscaled = float(cqc_shears[0])
    min_ratio = 1.00 if is_irregular else 0.90
    v_floor_req = min_ratio * max(float(v_static_kn), 0.0)
    scale_factor = (v_floor_req / v_unscaled) if (v_unscaled > 1e-6 and v_unscaled < v_floor_req) else 1.0

    scaled_shears = cqc_shears * scale_factor
    v_scaled = float(scaled_shears[0])

    # Recover equivalent monotonic positive story forces from scaled CQC story shears
    story_forces_kn = []
    for k in range(n):
        v_above = float(scaled_shears[k + 1]) if (k + 1 < n) else 0.0
        fk = max(0.0, float(scaled_shears[k]) - v_above)
        story_forces_kn.append(fk)
    # Normalize sum of positive story forces to exact v_scaled
    f_sum = sum(story_forces_kn)
    if f_sum > 1e-6 and v_scaled > 1e-6:
        story_forces_kn = [f * (v_scaled / f_sum) for f in story_forces_kn]

    return {
        "modes": modes,
        "v_unscaled_kn": round(v_unscaled, 2),
        "scale_factor": round(scale_factor, 4),
        "raw_scale_factor": float(scale_factor),
        "v_scaled_kn": round(v_scaled, 2),
        "min_scale_ratio": min_ratio,
        "story_shears_kn": {floor_levels[k]: round(float(scaled_shears[k]), 2) for k in range(n)},
        "story_forces_kn": story_forces_kn,
        "modal_story_forces_kn": modal_story_forces,
        "cqc_rho": rho,
        "total_mass_pct": round(cum_mass_pct, 2),
    }


def build_rsa_unit_loads(
    free_dofs: list[int],
    nodes: list,
    node_idx: dict[int, int],
    seismic_summary,
) -> tuple[np.ndarray, np.ndarray, list[list[int]], list[list[int]], list] | None:
    """Assemble unit lateral story RHS matrices (rhs_x, rhs_z) and DOF maps for Guyan condensation."""
    if seismic_summary is None or not seismic_summary.stories:
        return None
    stories = sorted(seismic_summary.stories, key=lambda s: s.elevation_m)
    n_s = len(stories)
    if n_s == 0:
        return None

    free_pos = {dof: idx for idx, dof in enumerate(free_dofs)}
    rhs_x = np.zeros((len(free_dofs), n_s), dtype=float)
    rhs_z = np.zeros((len(free_dofs), n_s), dtype=float)
    floor_node_dofs_x: list[list[int]] = []
    floor_node_dofs_z: list[list[int]] = []

    for j, st in enumerate(stories):
        lvl_nodes = [
            nd for nd in nodes
            if not nd.floor_level.startswith("FTG_") and abs(nd.y_m - st.elevation_m) <= 0.15
        ]
        free_lvl_x = [nd for nd in lvl_nodes if (node_idx[nd.node_id] * 6 + 0) in free_pos]
        free_lvl_z = [nd for nd in lvl_nodes if (node_idx[nd.node_id] * 6 + 2) in free_pos]
        if not free_lvl_x or not free_lvl_z:
            return None
        fx_per = 1.0 / len(free_lvl_x)
        fz_per = 1.0 / len(free_lvl_z)
        dofs_x_j: list[int] = []
        dofs_z_j: list[int] = []
        for nd in free_lvl_x:
            px = free_pos[node_idx[nd.node_id] * 6 + 0]
            rhs_x[px, j] += fx_per
            dofs_x_j.append(px)
        for nd in free_lvl_z:
            pz = free_pos[node_idx[nd.node_id] * 6 + 2]
            rhs_z[pz, j] += fz_per
            dofs_z_j.append(pz)
        floor_node_dofs_x.append(dofs_x_j)
        floor_node_dofs_z.append(dofs_z_j)

    return rhs_x, rhs_z, floor_node_dofs_x, floor_node_dofs_z, stories


def compute_response_spectrum_summary(
    k_ff: np.ndarray,
    free_dofs: list[int],
    n_dof: int,
    nodes: list,
    node_idx: dict[int, int],
    seismic_summary,
    seismic_params,
    is_irregular: bool = False,
    precomputed_unit_disps: tuple[np.ndarray, np.ndarray, list[list[int]], list[list[int]], list] | None = None,
    return_modal_payload: bool = False,
):
    """
    Build exact Guyan-condensed lateral flexibility matrices [F_x], [F_z] using the already-assembled
    3D DSM stiffness matrix K_ff, invert to [K_x], [K_z], and run NSCP 2015 CQC Response Spectrum
    Analysis in both X and Z directions.

    Returns (ResponseSpectrumSummary, dynamic_story_forces_by_floor: floor -> (fx_rsa_kn, fz_rsa_kn)).
    """
    if precomputed_unit_disps is not None:
        u_unit_x, u_unit_z, floor_node_dofs_x, floor_node_dofs_z, stories = precomputed_unit_disps
        n_s = len(stories)
    else:
        bundle = build_rsa_unit_loads(free_dofs, nodes, node_idx, seismic_summary)
        if bundle is None:
            return (None, {}, None) if return_modal_payload else (None, {})
        rhs_x, rhs_z, floor_node_dofs_x, floor_node_dofs_z, stories = bundle
        n_s = len(stories)
        try:
            rhs_xz = np.hstack([rhs_x, rhs_z])
            if hasattr(k_ff, "tocsc"):
                from scipy.sparse import linalg as spla

                u_xz = spla.splu(k_ff.tocsc()).solve(rhs_xz)
            else:
                u_xz = np.linalg.solve(k_ff, rhs_xz)
            u_unit_x = u_xz[:, :n_s]
            u_unit_z = u_xz[:, n_s:]
        except np.linalg.LinAlgError as exc:
            raise ValueError(f"Failed to solve RSA unit lateral flexibility vectors: {exc}") from exc

    # Flexibility matrices F_x[i, j] = average floor-i X displacement under unit 1 kN at floor j
    flex_x = np.zeros((n_s, n_s), dtype=float)
    flex_z = np.zeros((n_s, n_s), dtype=float)
    for i in range(n_s):
        for j in range(n_s):
            flex_x[i, j] = float(np.mean(u_unit_x[floor_node_dofs_x[i], j]))
            flex_z[i, j] = float(np.mean(u_unit_z[floor_node_dofs_z[i], j]))

    fx_sym = 0.5 * (flex_x + flex_x.T)
    fz_sym = 0.5 * (flex_z + flex_z.T)
    if not (np.all(np.isfinite(fx_sym)) and np.all(np.isfinite(fz_sym))):
        raise ValueError("Non-finite condensed lateral flexibility matrix in RSA.")
    ex_f = np.linalg.eigvalsh(fx_sym)
    ez_f = np.linalg.eigvalsh(fz_sym)
    if (
        float(np.min(ex_f)) <= max(1e-12, float(np.max(ex_f)) * 1e-12)
        or float(np.min(ez_f)) <= max(1e-12, float(np.max(ez_f)) * 1e-12)
    ):
        raise ValueError("Condensed lateral flexibility matrix is not positive-definite in RSA.")

    try:
        k_cond_x = np.linalg.inv(fx_sym)
        k_cond_z = np.linalg.inv(fz_sym)
    except np.linalg.LinAlgError as exc:
        raise ValueError(f"Singular condensed lateral flexibility matrix in RSA: {exc}") from exc

    weights = [st.weight_kn for st in stories]
    fl_names = [st.floor_level for st in stories]
    ca = seismic_summary.ca
    cv = seismic_summary.cv
    ts = cv / max(2.5 * ca, 1e-6)
    t0 = 0.2 * ts

    res_x = solve_condensed_modal_rsa(
        k_cond_x, weights, fl_names, ca, cv,
        seismic_params.importance_factor_i, seismic_params.r_factor_x,
        seismic_summary.v_design_x_kn, "X", is_irregular=is_irregular,
    )
    res_z = solve_condensed_modal_rsa(
        k_cond_z, weights, fl_names, ca, cv,
        seismic_params.importance_factor_i, seismic_params.r_factor_z,
        seismic_summary.v_design_z_kn, "Z", is_irregular=is_irregular,
    )

    summary = ResponseSpectrumSummary(
        active=bool(seismic_params.use_response_spectrum),
        combination_method="CQC",
        damping_ratio=0.05,
        t0_sec=round(t0, 4),
        ts_sec=round(ts, 4),
        ca=round(ca, 4),
        cv=round(cv, 4),
        v_static_x_kn=round(seismic_summary.v_design_x_kn, 2),
        v_static_z_kn=round(seismic_summary.v_design_z_kn, 2),
        v_rsa_unscaled_x_kn=res_x["v_unscaled_kn"],
        v_rsa_unscaled_z_kn=res_z["v_unscaled_kn"],
        scale_factor_x=res_x["scale_factor"],
        scale_factor_z=res_z["scale_factor"],
        v_rsa_scaled_x_kn=res_x["v_scaled_kn"],
        v_rsa_scaled_z_kn=res_z["v_scaled_kn"],
        min_scale_ratio_req=res_x["min_scale_ratio"],
        total_mass_participation_x_pct=res_x["total_mass_pct"],
        total_mass_participation_z_pct=res_z["total_mass_pct"],
        modes_x=res_x["modes"],
        modes_z=res_z["modes"],
        story_shears_x_kn=res_x["story_shears_kn"],
        story_shears_z_kn=res_z["story_shears_kn"],
    )

    dyn_forces = {
        fl_names[k]: (res_x["story_forces_kn"][k], res_z["story_forces_kn"][k])
        for k in range(n_s)
    }
    if return_modal_payload:
        modal_payload = {
            "floor_levels": fl_names,
            "X": {
                "modal_story_forces_kn": res_x["modal_story_forces_kn"],
                "cqc_rho": res_x["cqc_rho"],
                "scale_factor": res_x["raw_scale_factor"],
            },
            "Z": {
                "modal_story_forces_kn": res_z["modal_story_forces_kn"],
                "cqc_rho": res_z["cqc_rho"],
                "scale_factor": res_z["raw_scale_factor"],
            },
        }
        return summary, dyn_forces, modal_payload
    return summary, dyn_forces
