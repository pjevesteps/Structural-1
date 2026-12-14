from dataclasses import dataclass, field
import math
import numpy as np

try:
    import scipy.sparse as scipy_sp
    import scipy.sparse.linalg as spla

    _HAS_SCIPY = True
except ImportError:
    scipy_sp = None
    spla = None
    _HAS_SCIPY = False

from typing import Any
from ..models import (
    AnalyticalMember,
    AnalyticalNode,
    BeamDistributedLoad,
    ProjectState,
    ResponseSpectrumSummary,
    SupportReactionEnvelope,
)
from .response_spectrum import (
    build_rsa_unit_loads,
    build_rsa_unit_loads_3d,
    compute_response_spectrum_summary,
    cqc_combine_matrix,
)
from ..sizing.engine import ensure_all_members_sized

PRIMARY_CASES = [
    "EX+",
    "EX-",
    "EZ+",
    "EZ-",
    "WX+",
    "WX-",
    "WZ+",
    "WZ-",
    "DL",
    "LL",
    "LR",
]
PRIMARY_IDX = {name: i for i, name in enumerate(PRIMARY_CASES)}

# 4-point Gauss-Legendre quadrature on [-1, 1] (exact up to degree 7 polynomials)
_GL_XI = np.array(
    [
        -0.8611363115940526,
        -0.3399810435848563,
        0.3399810435848563,
        0.8611363115940526,
    ],
    dtype=float,
)
_GL_W = np.array(
    [
        0.3478548451374538,
        0.6521451548625461,
        0.6521451548625461,
        0.3478548451374538,
    ],
    dtype=float,
)
_GL_XI_T = (
    -0.8611363115940526,
    -0.3399810435848563,
    0.3399810435848563,
    0.8611363115940526,
)
_GL_W_T = (
    0.3478548451374538,
    0.6521451548625461,
    0.6521451548625461,
    0.3478548451374538,
)


@dataclass
class BeamForceEnvelope:
    member_id: int
    mu_neg_start_knm: float = 0.0
    mu_pos_mid_knm: float = 0.0
    mu_neg_end_knm: float = 0.0
    vu_max_kn: float = 0.0
    governing_combo: str = ""


@dataclass
class ColumnComboDemand:
    combo_name: str
    pu_kn: float  # positive = compression
    mux_knm: float
    muy_knm: float
    vu_kn: float


@dataclass
class ColumnForceEnvelope:
    member_id: int
    pu_max_kn: float = 0.0
    pu_min_kn: float = 0.0
    mux_max_knm: float = 0.0
    muy_max_knm: float = 0.0
    vu_max_kn: float = 0.0
    governing_combo: str = ""
    demands: list[ColumnComboDemand] = field(default_factory=list)


@dataclass
class AnalysisResults:
    """Unified output of internal 3D DSM solver or parsed STAAD.Pro .anl file."""

    # Elastic displacements (mm) for primary seismic cases: case_key -> node_id -> (dx, dy, dz)
    seismic_displacements_mm: dict[str, dict[int, tuple[float, float, float]]]
    support_reactions: list[SupportReactionEnvelope]
    beam_envelopes: dict[int, BeamForceEnvelope]
    column_envelopes: dict[int, ColumnForceEnvelope]
    # Primary elastic displacements (mm) for gravity/wind/seismic cases: case_key -> node_id -> (dx, dy, dz)
    case_displacements_mm: dict[str, dict[int, tuple[float, float, float]]] = field(default_factory=dict)
    # Primary gravity equilibrium diagnostics (DL / LL / LR total vertical reactions in kN)
    primary_vertical_reactions_kn: dict[str, float] = field(default_factory=dict)
    primary_vertical_applied_kn: dict[str, float] = field(default_factory=dict)
    # NSCP 2015 Sec. 208.5.3 Dynamic Modal & Response Spectrum Analysis summary
    response_spectrum_summary: ResponseSpectrumSummary | None = None
    # NSCP 2015 Eq. 208-18 Torsional amplification factors Ax applied per floor in 3D DSM solve
    torsional_ax_by_floor: dict[str, dict[str, float]] = field(default_factory=dict)
    # DSM solver stability status & diagnostics
    solver_stability_status: str = "STABLE"
    solver_diagnostics: dict[str, Any] = field(default_factory=dict)


def _rotation_matrix_3x3(
    na: AnalyticalNode,
    nb: AnalyticalNode,
    beta_deg: float = 0.0,
) -> tuple[np.ndarray, float]:
    """
    Build 3x3 local-from-global direction cosine matrix R (rows = ex, ey, ez)
    in STAAD Y-up global coordinate system.
    """
    dx = nb.x_m - na.x_m
    dy = nb.y_m - na.y_m
    dz = nb.z_m - na.z_m
    length = math.sqrt(dx * dx + dy * dy + dz * dz)
    if length <= 1e-9:
        raise ValueError(f"Zero-length member between nodes {na.node_id} and {nb.node_id}.")

    inv_l = 1.0 / length
    ex0, ex1, ex2 = dx * inv_l, dy * inv_l, dz * inv_l
    if abs(ex1) >= 0.999:
        # Vertical member (column): local y along -X (if upward) / +X (if downward), local z along +Z
        ey0_x, ey0_y, ey0_z = (-1.0 if ex1 > 0.0 else 1.0), 0.0, 0.0
        # ez0 = ex x ey0
        ez0_x = ex1 * ey0_z - ex2 * ey0_y
        ez0_y = ex2 * ey0_x - ex0 * ey0_z
        ez0_z = ex0 * ey0_y - ex1 * ey0_x
        nz = math.sqrt(ez0_x * ez0_x + ez0_y * ez0_y + ez0_z * ez0_z)
        ez0_x /= nz
        ez0_y /= nz
        ez0_z /= nz
    else:
        # up = (0, 1, 0): ez0 = normalize(ex x up) = normalize((-ex2, 0, ex0))
        nz = math.hypot(ex2, ex0)
        ez0_x = -ex2 / nz
        ez0_y = 0.0
        ez0_z = ex0 / nz
        # ey0 = normalize(ez0 x ex)
        ey0_x = ez0_y * ex2 - ez0_z * ex1
        ey0_y = ez0_z * ex0 - ez0_x * ex2
        ey0_z = ez0_x * ex1 - ez0_y * ex0
        ny = math.sqrt(ey0_x * ey0_x + ey0_y * ey0_y + ey0_z * ey0_z)
        ey0_x /= ny
        ey0_y /= ny
        ey0_z /= ny

    if abs(beta_deg) > 1e-6:
        rad = math.radians(beta_deg)
        cb, sb = math.cos(rad), math.sin(rad)
        ey_x = cb * ey0_x + sb * ez0_x
        ey_y = cb * ey0_y + sb * ez0_y
        ey_z = cb * ey0_z + sb * ez0_z
        ez_x = -sb * ey0_x + cb * ez0_x
        ez_y = -sb * ey0_y + cb * ez0_y
        ez_z = -sb * ey0_z + cb * ez0_z
    else:
        ey_x, ey_y, ey_z = ey0_x, ey0_y, ey0_z
        ez_x, ez_y, ez_z = ez0_x, ez0_y, ez0_z

    return np.array(
        [[ex0, ex1, ex2], [ey_x, ey_y, ey_z], [ez_x, ez_y, ez_z]],
        dtype=float,
    ), length


class _StiffnessFactorizer:
    """
    Factorize active-DOF stiffness K_act once (sparse CSC SuperLU when SciPy is installed,
    with a dense NumPy fallback) and reuse the factors across multiple RHS solves.
    Tracks numerical conditioning and regularization diagnostics so mechanisms are never silent.
    """

    def __init__(
        self,
        K_ff,
        active_idx: np.ndarray,
        max_diag: float,
        rot_stabilize_pos: list[int] | None = None,
    ) -> None:
        self.n_free = K_ff.shape[0]
        self.active_idx = active_idx
        self.n_act = int(len(active_idx))
        self.is_sparse = bool(_HAS_SCIPY and scipy_sp.issparse(K_ff))
        self.max_diag = max_diag
        self.used_reg = False
        self.reg_magnitude = 0.0
        self.min_pivot: float | None = None
        self.rot_stabilize_count = len(rot_stabilize_pos or [])
        self.has_nonfinite = False
        self.lu = None
        self.K_act = None
        self.K_reg = None

        if self.n_act == 0:
            return

        if self.is_sparse:
            K_act = K_ff[active_idx, :][:, active_idx].tocsc()
            if rot_stabilize_pos:
                reg = max(1e-6, max_diag * 1e-10)
                reg_vec = np.zeros(self.n_act, dtype=float)
                reg_vec[rot_stabilize_pos] = reg
                K_act = (K_act + scipy_sp.diags(reg_vec, format="csc")).tocsc()
            reg_shift = max(1e-6, max_diag * 1e-10)
            try:
                lu = spla.splu(K_act)
                u_diag = np.abs(lu.U.diagonal())
                min_pivot = float(np.min(u_diag)) if len(u_diag) else 0.0
                self.min_pivot = min_pivot
                if not np.isfinite(min_pivot) or min_pivot < max(1e-9, max_diag * 1e-14):
                    raise RuntimeError(f"Near-singular pivot {min_pivot}")
                self.K_act = K_act
                self.lu = lu
            except RuntimeError:
                K_reg = (K_act + scipy_sp.eye(self.n_act, format="csc") * reg_shift).tocsc()
                self.K_act = K_reg
                self.K_reg = K_reg
                self.lu = spla.splu(K_reg)
                self.used_reg = True
                self.reg_magnitude = float(reg_shift)
        else:
            K_act = K_ff[np.ix_(active_idx, active_idx)]
            if rot_stabilize_pos:
                K_act = K_act.copy()
                reg = max(1e-6, max_diag * 1e-10)
                for p in rot_stabilize_pos:
                    K_act[p, p] += reg
            reg_shift = max(1e-6, max_diag * 1e-10)
            try:
                r_diag = np.abs(np.diag(np.linalg.qr(K_act, mode="r")))
                min_pivot = float(np.min(r_diag)) if len(r_diag) else 0.0
                self.min_pivot = min_pivot
                if not np.isfinite(min_pivot) or min_pivot < max(1e-9, max_diag * 1e-14):
                    raise RuntimeError(f"Near-singular dense pivot {min_pivot}")
                self.K_act = K_act
            except (RuntimeError, np.linalg.LinAlgError):
                K_reg = K_act.copy()
                K_reg.flat[:: self.n_act + 1] += reg_shift
                self.K_act = K_reg
                self.K_reg = K_reg
                self.used_reg = True
                self.reg_magnitude = float(reg_shift)

    def solve(self, rhs: np.ndarray) -> np.ndarray:
        U_out = np.zeros((self.n_free, rhs.shape[1]), dtype=float)
        if self.n_act == 0:
            return U_out
        rhs_act = np.ascontiguousarray(rhs[self.active_idx, :], dtype=float)
        if self.is_sparse:
            u_act = self.lu.solve(rhs_act)
            if not np.all(np.isfinite(u_act)) and not self.used_reg:
                reg_shift = max(1e-6, self.max_diag * 1e-10)
                K_reg = (self.K_act + scipy_sp.eye(self.n_act, format="csc") * reg_shift).tocsc()
                self.K_act = K_reg
                self.K_reg = K_reg
                self.lu = spla.splu(K_reg)
                self.used_reg = True
                self.reg_magnitude = float(reg_shift)
                u_act = self.lu.solve(rhs_act)
        else:
            if self.used_reg and self.K_reg is not None:
                try:
                    u_act = np.linalg.solve(self.K_reg, rhs_act)
                except np.linalg.LinAlgError:
                    u_act, *_ = np.linalg.lstsq(self.K_reg, rhs_act, rcond=None)
            else:
                try:
                    u_act = np.linalg.solve(self.K_act, rhs_act)
                except np.linalg.LinAlgError:
                    reg_shift = max(1e-6, self.max_diag * 1e-10)
                    K_reg = self.K_act.copy()
                    K_reg.flat[:: self.n_act + 1] += reg_shift
                    self.K_reg = K_reg
                    self.used_reg = True
                    self.reg_magnitude = float(reg_shift)
                    try:
                        u_act = np.linalg.solve(K_reg, rhs_act)
                    except np.linalg.LinAlgError:
                        u_act, *_ = np.linalg.lstsq(K_reg, rhs_act, rcond=None)
        if not np.all(np.isfinite(u_act)):
            self.has_nonfinite = True
        U_out[self.active_idx, :] = u_act
        return U_out


def _recover_elem_local_forces(
    ec: dict,
    U_mat: np.ndarray,
    f_fe_mat: np.ndarray | None = None,
    include_pdelta: bool = False,
) -> np.ndarray:
    """Recover local 12-DOF member end forces for any nodal displacement matrix U_mat."""
    u_g = U_mat[ec["dofs"], :]
    u_loc = ec["T"] @ u_g
    f_fe = (
        f_fe_mat
        if f_fe_mat is not None
        else np.zeros((12, U_mat.shape[1]), dtype=float)
    )
    if ec["released"]:
        kept = ec["kept"]
        rel = ec["released"]
        u_loc_full = u_loc.copy()
        u_loc_full[rel, :] = -ec["k_rr_inv"] @ (f_fe[rel, :] + ec["k_rk"] @ u_loc[kept, :])
        f_loc = ec["k_loc"] @ u_loc_full + f_fe
        u_eff = u_loc_full
    else:
        f_loc = ec["k_loc"] @ u_loc + f_fe
        u_eff = u_loc
    if include_pdelta and ec.get("kg_loc") is not None:
        f_loc = f_loc + ec["kg_loc"] @ u_eff
    return f_loc


def _eval_wy_load_moment_matrix(
    xs: np.ndarray,
    wy_segs: dict[str, list[tuple[float, float, float, float]]],
    sag_load_keys: tuple[str, ...],
    n_prim: int,
    primary_idx: dict[str, int],
) -> np.ndarray:
    """Compute span sagging moment contribution (len(xs), n_prim) from piecewise linear wy segments."""
    m_load_prim = np.zeros((len(xs), n_prim), dtype=float)
    for g_key in sag_load_keys:
        segs = wy_segs.get(g_key, ())
        if not segs:
            continue
        g_col = primary_idx[g_key]
        m_case = m_load_prim[:, g_col]
        for d1, d2, wy1, wy2 in segs:
            if d2 <= d1:
                continue
            mask = xs > d1
            if not np.any(mask):
                continue
            xm = xs[mask]
            x_hi = np.minimum(xm, d2)
            seg_len = x_hi - d1
            t_hi = seg_len / (d2 - d1)
            w_hi = wy1 + t_hi * (wy2 - wy1)
            area_rect = wy1 * seg_len
            arm_rect = xm - (d1 + 0.5 * seg_len)
            area_tri = 0.5 * (w_hi - wy1) * seg_len
            arm_tri = xm - (d1 + (2.0 / 3.0) * seg_len)
            m_case[mask] += area_rect * arm_rect + area_tri * arm_tri
    return m_load_prim


def _compute_beam_exact_extrema(
    length: float,
    wy_segs: dict[str, list[tuple[float, float, float, float]]],
    fb_ns: np.ndarray,
    C_ns: np.ndarray,
    sag_load_keys: tuple[str, ...],
    n_prim: int,
    primary_idx: dict[str, int],
    rsa_quad_x: tuple[float, float, float, float] | None = None,
    rsa_quad_z: tuple[float, float, float, float] | None = None,
    sx_abs: np.ndarray | None = None,
    sz_abs: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """
    Compute exact analytical positive bending moment M+(x) and peak shear |V(x)| across all
    load-segment breakpoints, zero-shear roots V(x)=0, and zero-load roots w(x)=0 per combo.
    When Dynamic RSA CQC quadratic coefficients (c0, c1, c2, scale) are provided, optimizes
    M_ns(x) + sx*M_cqc_x(x) + sz*M_cqc_z(x) across every breakpoint interval via sub-sampling
    + golden-section refinement rather than a fixed 5% coarse span grid.
    """
    n_design = fb_ns.shape[1]
    if n_design == 0 or length <= 1e-9:
        return np.zeros(n_design, dtype=float), np.zeros(n_design, dtype=float)

    raw_pts = [0.0, float(length)]
    for g_key in sag_load_keys:
        for d1, d2, _, _ in wy_segs.get(g_key, ()):
            c1 = max(0.0, min(float(length), float(d1)))
            c2 = max(0.0, min(float(length), float(d2)))
            if c2 > c1 + 1e-9:
                raw_pts.extend((c1, c2))
    raw_pts.sort()
    bps = [raw_pts[0]]
    for pt in raw_pts[1:]:
        if pt - bps[-1] > 1e-9:
            bps.append(pt)
    if bps[-1] < length - 1e-9:
        bps.append(float(length))

    n_seg = len(bps) - 1
    wa_prim = np.zeros((n_seg, n_prim), dtype=float)
    wb_prim = np.zeros((n_seg, n_prim), dtype=float)
    for r in range(n_seg):
        xa, xb = bps[r], bps[r + 1]
        xmid = 0.5 * (xa + xb)
        for g_key in sag_load_keys:
            segs = wy_segs.get(g_key, ())
            if not segs:
                continue
            g_col = primary_idx[g_key]
            for d1, d2, wy1, wy2 in segs:
                if d2 <= d1 + 1e-9:
                    continue
                if d1 <= xmid <= d2:
                    span_seg = d2 - d1
                    wa_prim[r, g_col] += wy1 + ((xa - d1) / span_seg) * (wy2 - wy1)
                    wb_prim[r, g_col] += wy1 + ((xb - d1) / span_seg) * (wy2 - wy1)

    Wa_all = wa_prim @ C_ns  # (n_seg, n_design)
    Wb_all = wb_prim @ C_ns  # (n_seg, n_design)

    mu_pos = np.maximum(0.0, np.maximum(-fb_ns[5, :], -fb_ns[5, :] + fb_ns[1, :] * length))
    vu_max = np.maximum(np.abs(fb_ns[1, :]), np.abs(fb_ns[7, :]))
    inv_phi = (math.sqrt(5.0) - 1.0) * 0.5

    def _m_cqc(x_val: float, q: tuple[float, float, float, float] | None) -> float:
        if q is None:
            return 0.0
        c0, c1, c2, sc = q
        val = c0 + c1 * x_val + c2 * (x_val * x_val)
        return sc * math.sqrt(val) if val > 0.0 else 0.0

    for j in range(n_design):
        v_cur = float(fb_ns[1, j])
        m_cur = float(-fb_ns[5, j])
        sx_j = float(sx_abs[j]) if sx_abs is not None else 0.0
        sz_j = float(sz_abs[j]) if sz_abs is not None else 0.0
        has_rsa_j = (sx_j > 0.0 and rsa_quad_x is not None) or (sz_j > 0.0 and rsa_quad_z is not None)

        best_m = max(
            0.0,
            m_cur
            + sx_j * _m_cqc(0.0, rsa_quad_x)
            + sz_j * _m_cqc(0.0, rsa_quad_z),
        )
        best_v = max(abs(v_cur), float(vu_max[j]))

        for r in range(n_seg):
            x_start = bps[r]
            db = bps[r + 1] - x_start
            if db <= 1e-12:
                continue
            wa = float(Wa_all[r, j])
            wb = float(Wb_all[r, j])
            alpha = (wb - wa) / db

            # Zero-shear roots of non-seismic V(u) = v_cur + wa*u + 0.5*alpha*u^2 = 0 on (0, db)
            roots_u: list[float] = []
            if abs(alpha) <= 1e-12:
                if abs(wa) > 1e-12:
                    u0 = -v_cur / wa
                    if 0.0 < u0 < db:
                        roots_u.append(u0)
            else:
                a_q = 0.5 * alpha
                disc = wa * wa - 4.0 * a_q * v_cur
                if disc >= 0.0:
                    sq = math.sqrt(disc)
                    for u0 in ((-wa - sq) / (2.0 * a_q), (-wa + sq) / (2.0 * a_q)):
                        if 0.0 < u0 < db:
                            roots_u.append(u0)

            if not has_rsa_j:
                for u0 in roots_u:
                    m_u = m_cur + v_cur * u0 + 0.5 * wa * (u0 ** 2) + (alpha * (u0 ** 3)) / 6.0
                    if m_u > best_m:
                        best_m = m_u
            else:
                def _eval_total_m(u_val: float) -> float:
                    x_val = x_start + u_val
                    m_ns_val = m_cur + v_cur * u_val + 0.5 * wa * (u_val ** 2) + (alpha * (u_val ** 3)) / 6.0
                    return m_ns_val + sx_j * _m_cqc(x_val, rsa_quad_x) + sz_j * _m_cqc(x_val, rsa_quad_z)

                u_grid = sorted(
                    {0.0, db, *roots_u, *(db * k / 16.0 for k in range(1, 16))}
                )
                vals = [_eval_total_m(u_val) for u_val in u_grid]
                best_idx = max(range(len(vals)), key=lambda idx: vals[idx])
                if vals[best_idx] > best_m:
                    best_m = vals[best_idx]
                lo = u_grid[max(0, best_idx - 1)]
                hi = u_grid[min(len(u_grid) - 1, best_idx + 1)]
                if hi - lo > 1e-12:
                    c_pt = hi - inv_phi * (hi - lo)
                    d_pt = lo + inv_phi * (hi - lo)
                    fc_pt = _eval_total_m(c_pt)
                    fd_pt = _eval_total_m(d_pt)
                    for _ in range(28):
                        if fc_pt < fd_pt:
                            lo = c_pt
                            c_pt = d_pt
                            fc_pt = fd_pt
                            d_pt = lo + inv_phi * (hi - lo)
                            fd_pt = _eval_total_m(d_pt)
                        else:
                            hi = d_pt
                            d_pt = c_pt
                            fd_pt = fc_pt
                            c_pt = hi - inv_phi * (hi - lo)
                            fc_pt = _eval_total_m(c_pt)
                    m_ref = _eval_total_m(0.5 * (lo + hi))
                    if m_ref > best_m:
                        best_m = m_ref

            # Interior shear extremum occurs where w(u) = wa + alpha*u = 0
            if abs(alpha) > 1e-12:
                uw = -wa / alpha
                if 0.0 < uw < db:
                    v_uw = v_cur + wa * uw + 0.5 * alpha * (uw ** 2)
                    if abs(v_uw) > best_v:
                        best_v = abs(v_uw)

            v_prev = v_cur
            v_cur = v_prev + 0.5 * (wa + wb) * db
            m_cur = m_cur + v_prev * db + 0.5 * wa * (db ** 2) + (alpha * (db ** 3)) / 6.0
            m_end_seg = (
                m_cur
                + sx_j * _m_cqc(bps[r + 1], rsa_quad_x)
                + sz_j * _m_cqc(bps[r + 1], rsa_quad_z)
            )
            if m_end_seg > best_m:
                best_m = m_end_seg
            if abs(v_cur) > best_v:
                best_v = abs(v_cur)

        mu_pos[j] = best_m
        vu_max[j] = best_v

    return mu_pos, vu_max


def _solve_k_system(
    K_ff,
    rhs: np.ndarray,
    active_idx: np.ndarray,
    max_diag: float,
    rot_stabilize_pos: list[int] | None = None,
) -> np.ndarray:
    """
    Solve K_ff * U = rhs on active DOFs (pruning zero-diagonal disconnected/pinned-rotational DOFs)
    and applying minimal rotational/Tikhonov stabilization only when needed so rank-deficient
    pin chains never trigger an O(N^3) dense SVD fallback.
    """
    return _StiffnessFactorizer(K_ff, active_idx, max_diag, rot_stabilize_pos).solve(rhs)


def _transform_12x12(r3: np.ndarray) -> np.ndarray:
    t = np.zeros((12, 12), dtype=float)
    for blk in range(4):
        s = blk * 3
        t[s : s + 3, s : s + 3] = r3
    return t


def _torsional_j(b_m: float, h_m: float) -> float:
    a = max(b_m, h_m)
    c = min(b_m, h_m)
    ratio = c / a if a > 1e-9 else 1.0
    return a * (c ** 3) * (1.0 / 3.0 - 0.21 * ratio * (1.0 - (ratio ** 4) / 12.0))


def _shear_areas_m2(b_m: float, h_m: float, shape: str = "rectangular") -> tuple[float, float]:
    """
    Effective Timoshenko shear areas (A_sy, A_sz) in m^2:
      - Rectangular sections: kappa = 5/6 -> A_sy = A_sz = (5/6) * b * h
      - Circular sections:    kappa = 0.9 -> A_sy = A_sz = 0.9 * (pi/4) * d^2
    """
    if str(shape).lower() == "circular":
        d_m = 0.5 * (b_m + h_m)
        area = math.pi * (d_m ** 2) / 4.0
        a_s = 0.9 * area
        return a_s, a_s
    a_s = (5.0 / 6.0) * b_m * h_m
    return a_s, a_s


def _local_stiffness_12x12(
    e_kn_m2: float,
    g_kn_m2: float,
    area_m2: float,
    j_m4: float,
    iy_m4: float,
    iz_m4: float,
    length_m: float,
    a_sy_m2: float | None = None,
    a_sz_m2: float | None = None,
    include_shear_deformation: bool = True,
) -> np.ndarray:
    L = length_m
    L2 = L * L
    L3 = L2 * L
    k = np.zeros((12, 12), dtype=float)

    # Axial (0, 6)
    ea = e_kn_m2 * area_m2 / L
    k[0, 0] = k[6, 6] = ea
    k[0, 6] = k[6, 0] = -ea

    # Torsion (3, 9)
    gj = g_kn_m2 * j_m4 / L
    k[3, 3] = k[9, 9] = gj
    k[3, 9] = k[9, 3] = -gj

    # Bending in x-y plane about local z (DOFs 1, 5, 7, 11) with Timoshenko shear parameter phi_y
    eiz = e_kn_m2 * iz_m4
    phi_y = (
        (12.0 * eiz) / (g_kn_m2 * a_sy_m2 * L2)
        if (include_shear_deformation and g_kn_m2 > 0.0 and a_sy_m2 is not None and a_sy_m2 > 0.0)
        else 0.0
    )
    denom_y = 1.0 + phi_y
    k[1, 1] = k[7, 7] = 12.0 * eiz / (denom_y * L3)
    k[1, 7] = k[7, 1] = -12.0 * eiz / (denom_y * L3)
    k[1, 5] = k[5, 1] = k[1, 11] = k[11, 1] = 6.0 * eiz / (denom_y * L2)
    k[5, 7] = k[7, 5] = k[7, 11] = k[11, 7] = -6.0 * eiz / (denom_y * L2)
    k[5, 5] = k[11, 11] = (4.0 + phi_y) * eiz / (denom_y * L)
    k[5, 11] = k[11, 5] = (2.0 - phi_y) * eiz / (denom_y * L)

    # Bending in x-z plane about local y (DOFs 2, 4, 8, 10) with Timoshenko shear parameter phi_z
    eiy = e_kn_m2 * iy_m4
    phi_z = (
        (12.0 * eiy) / (g_kn_m2 * a_sz_m2 * L2)
        if (include_shear_deformation and g_kn_m2 > 0.0 and a_sz_m2 is not None and a_sz_m2 > 0.0)
        else 0.0
    )
    denom_z = 1.0 + phi_z
    k[2, 2] = k[8, 8] = 12.0 * eiy / (denom_z * L3)
    k[2, 8] = k[8, 2] = -12.0 * eiy / (denom_z * L3)
    k[2, 4] = k[4, 2] = k[2, 10] = k[10, 2] = -6.0 * eiy / (denom_z * L2)
    k[4, 8] = k[8, 4] = k[8, 10] = k[10, 8] = 6.0 * eiy / (denom_z * L2)
    k[4, 4] = k[10, 10] = (4.0 + phi_z) * eiy / (denom_z * L)
    k[4, 10] = k[10, 4] = (2.0 - phi_z) * eiy / (denom_z * L)

    return k


def _local_geometric_stiffness_12x12(p_comp_kn: float, length_m: float) -> np.ndarray:
    """
    Consistent 3D Euler-Bernoulli geometric stiffness matrix [K_G] in local coordinates
    for a frame member under axial compression P_comp > 0 (subtracts lateral stiffness
    for P-Delta second-order sway effects).
    """
    L = max(length_m, 1e-6)
    kg = np.zeros((12, 12), dtype=float)
    if p_comp_kn <= 1e-6:
        return kg
    # Compression softens lateral stiffness -> negative factor (-P)
    c = -p_comp_kn / (30.0 * L)
    # x-y bending plane (DOFs 1, 5, 7, 11)
    kg[1, 1] = kg[7, 7] = 36.0 * c
    kg[1, 7] = kg[7, 1] = -36.0 * c
    kg[1, 5] = kg[5, 1] = kg[1, 11] = kg[11, 1] = 3.0 * L * c
    kg[5, 7] = kg[7, 5] = kg[7, 11] = kg[11, 7] = -3.0 * L * c
    kg[5, 5] = kg[11, 11] = 4.0 * L * L * c
    kg[5, 11] = kg[11, 5] = -1.0 * L * L * c
    # x-z bending plane (DOFs 2, 4, 8, 10)
    kg[2, 2] = kg[8, 8] = 36.0 * c
    kg[2, 8] = kg[8, 2] = -36.0 * c
    kg[2, 4] = kg[4, 2] = kg[2, 10] = kg[10, 2] = -3.0 * L * c
    kg[4, 8] = kg[8, 4] = kg[8, 10] = kg[10, 8] = 3.0 * L * c
    kg[4, 4] = kg[10, 10] = 4.0 * L * L * c
    kg[4, 10] = kg[10, 4] = -1.0 * L * L * c
    return kg


def _equivalent_nodal_loads_local(
    length_m: float,
    r3: np.ndarray,
    w1_gy: float,
    w2_gy: float,
    d1_m: float,
    d2_m: float,
    phi_y: float = 0.0,
    phi_z: float = 0.0,
) -> np.ndarray:
    """
    Compute exact consistent equivalent nodal load vector f_eq (12,) in local coordinates
    for a linear global-Y distributed load w(x) from w1_gy at d1_m to w2_gy at d2_m.
    Returns f_eq (applied to nodes); fixed-end reactions are f_fe = -f_eq.
    """
    L = length_m
    a = max(0.0, min(L, d1_m))
    b = max(a, min(L, d2_m))
    span = b - a
    if span <= 1e-7:
        return np.zeros(12, dtype=float)

    ex_y = float(r3[0, 1])
    ey_y = float(r3[1, 1])
    ez_y = float(r3[2, 1])

    # Exact closed-form for full-span uniform distributed load (most common case: self-weight + UNI)
    if a <= 1e-9 and abs(b - L) <= 1e-9 and abs(w1_gy - w2_gy) <= 1e-12:
        wx = w1_gy * ex_y
        wy = w1_gy * ey_y
        wz = w1_gy * ez_y
        half_l = 0.5 * L
        l2_12 = (L * L) / 12.0
        return np.array(
            [
                wx * half_l,
                wy * half_l,
                wz * half_l,
                0.0,
                -wz * l2_12,
                wy * l2_12,
                wx * half_l,
                wy * half_l,
                wz * half_l,
                0.0,
                wz * l2_12,
                -wy * l2_12,
            ],
            dtype=float,
        )

    jac = 0.5 * span
    mid = 0.5 * (a + b)
    inv_l = 1.0 / L
    inv_span = 1.0 / span
    dw = w2_gy - w1_gy

    f0 = f1 = f2 = f4 = f5 = f6 = f7 = f8 = f10 = f11 = 0.0
    for xi, wt in zip(_GL_XI_T, _GL_W_T):
        x = mid + jac * xi
        s = x * inv_l
        s2 = s * s
        s3 = s2 * s
        w_gy = w1_gy + ((x - a) * inv_span) * dw
        wx = w_gy * ex_y
        wy = w_gy * ey_y
        wz = w_gy * ez_y

        na1 = 1.0 - s
        inv_py = 1.0 / (1.0 + phi_y)
        n3y = (3.0 * s2 - 2.0 * s3 + phi_y * s) * inv_py
        n1y = 1.0 - n3y
        n2y = L * (s - 2.0 * s2 + s3 + 0.5 * phi_y * (s - s2)) * inv_py
        n4y = L * (-s2 + s3 - 0.5 * phi_y * (s - s2)) * inv_py

        inv_pz = 1.0 / (1.0 + phi_z)
        n3z = (3.0 * s2 - 2.0 * s3 + phi_z * s) * inv_pz
        n1z = 1.0 - n3z
        n2z = L * (s - 2.0 * s2 + s3 + 0.5 * phi_z * (s - s2)) * inv_pz
        n4z = L * (-s2 + s3 - 0.5 * phi_z * (s - s2)) * inv_pz

        dx_w = jac * wt
        f0 += na1 * wx * dx_w
        f6 += s * wx * dx_w

        wy_w = wy * dx_w
        f1 += n1y * wy_w
        f5 += n2y * wy_w
        f7 += n3y * wy_w
        f11 += n4y * wy_w

        wz_w = wz * dx_w
        f2 += n1z * wz_w
        f4 -= n2z * wz_w
        f8 += n3z * wz_w
        f10 -= n4z * wz_w

    return np.array([f0, f1, f2, 0.0, f4, f5, f6, f7, f8, 0.0, f10, f11], dtype=float)


def _condense_releases(
    k_loc: np.ndarray,
    f_fe_mat: np.ndarray,
    rel_start: bool,
    rel_end: bool,
) -> tuple[np.ndarray, np.ndarray, list[int], list[int], np.ndarray | None, np.ndarray | None]:
    """
    Condense out local rotational DOFs [4,5] (start) and/or [10,11] (end).
    f_fe_mat has shape (12, n_cases) representing fixed-end reactions (-f_eq).
    """
    released: list[int] = []
    if rel_start:
        released.extend([4, 5])
    if rel_end:
        released.extend([10, 11])
    if not released:
        return k_loc, f_fe_mat, [], list(range(12)), None, None

    kept = [i for i in range(12) if i not in released]
    k_kk = k_loc[np.ix_(kept, kept)]
    k_kr = k_loc[np.ix_(kept, released)]
    k_rk = k_loc[np.ix_(released, kept)]
    k_rr = k_loc[np.ix_(released, released)]

    k_rr_inv = np.linalg.inv(k_rr)
    k_cond_sub = k_kk - k_kr @ k_rr_inv @ k_rk
    f_cond_sub = f_fe_mat[kept, :] - k_kr @ (k_rr_inv @ f_fe_mat[released, :])

    k_out = np.zeros((12, 12), dtype=float)
    k_out[np.ix_(kept, kept)] = k_cond_sub
    f_out = np.zeros_like(f_fe_mat)
    f_out[kept, :] = f_cond_sub
    return k_out, f_out, released, kept, k_rr_inv, k_rk


def _max_positive_span_moment(
    length_m: float,
    v_start: float,
    m_start_hog: float,
    load_segs_wy: list[tuple[float, float, float, float]],
) -> float:
    """
    Evaluate bending moment diagram M(x) at interior stations to find maximum positive (sagging)
    moment on a beam.
    Sign convention:
      - v_start: upward local shear at start (positive -> increases sagging moment moving +x)
      - m_start_hog: hogging moment magnitude at start (m_start_hog = +f_loc[5], positive = hogging -> negative sagging)
      - load_segs_wy: list of (d1, d2, wy1, wy2) where wy < 0 is downward load.
    """
    max_pos = 0.0
    n_pts = 20  # Even subdivision so exact midspan (x = 0.5*L) and beam ends [0, L] are sampled
    for i in range(0, n_pts + 1):
        x = length_m * (i / n_pts)
        m_sag = -m_start_hog + v_start * x
        for d1, d2, wy1, wy2 in load_segs_wy:
            if x <= d1 or d2 <= d1:
                continue
            x_hi = min(x, d2)
            seg_len = x_hi - d1
            t_hi = (x_hi - d1) / (d2 - d1)
            w_hi = wy1 + t_hi * (wy2 - wy1)
            # Integral of wy(u) * (x - u) du from d1 to x_hi (wy < 0 reduces sagging)
            # Split trapezoid into rectangle wy1 + triangle (w_hi - wy1)
            area_rect = wy1 * seg_len
            arm_rect = x - (d1 + 0.5 * seg_len)
            area_tri = 0.5 * (w_hi - wy1) * seg_len
            arm_tri = x - (d1 + (2.0 / 3.0) * seg_len)
            m_sag += area_rect * arm_rect + area_tri * arm_tri
        if m_sag > max_pos:
            max_pos = m_sag
    return max_pos


def solve_frame_dsm(project: ProjectState, include_shear_deformation: bool = True) -> AnalysisResults:
    """
    Run 3D linear elastic Direct Stiffness Method (DSM) analysis for all 11 primary
    NSCP 2015 load cases and linearly superpose all Phase 5 LRFD & ASD combinations.
    """
    model = project.structural_model
    sizing = project.member_sizing
    lg = project.load_generation

    if not model.nodes or not model.members:
        raise ValueError("Phase 3 structural geometry has not been generated yet.")
    if not sizing.sections or not sizing.member_assignments:
        raise ValueError("Phase 4 member sizing has not been run yet.")
    if lg.generated_at is None:
        raise ValueError("Phase 5 NSCP 2015 loads have not been generated yet.")

    nodes = sorted(model.nodes, key=lambda n: n.node_id)
    members = sorted(model.members, key=lambda m: m.member_id)
    node_by_id = {n.node_id: n for n in nodes}
    node_idx = {n.node_id: i for i, n in enumerate(nodes)}
    sec_by_id = {s.section_id: s for s in sizing.sections}
    asgn_by_mid = {a.member_id: a for a in sizing.member_assignments}

    # Guarantee manually added beams/members always have a valid section before DSM assembly
    ensure_all_members_sized(project)
    sec_by_id = {s.section_id: s for s in sizing.sections}
    asgn_by_mid = {a.member_id: a for a in sizing.member_assignments}

    mat = sizing.material
    e_mod = mat.ec_kn_m2
    g_mod = e_mod / (2.0 * (1.0 + mat.poisson))
    density = mat.density_kn_m3
    use_cracked = sizing.options.include_cracked_modifiers

    n_nodes = len(nodes)
    n_dof = n_nodes * 6
    n_prim = len(PRIMARY_CASES)

    if _HAS_SCIPY:
        k_rows_list: list[np.ndarray] = []
        k_cols_list: list[np.ndarray] = []
        k_vals_list: list[np.ndarray] = []
    else:
        K_glob = np.zeros((n_dof, n_dof), dtype=float)
    F_glob = np.zeros((n_dof, n_prim), dtype=float)
    F_glob_opp = np.zeros((n_dof, 4), dtype=float)  # (EX+_opp, EX-_opp, EZ+_opp, EZ-_opp) with flipped e_acc

    # Index distributed beam loads by member_id and load_case
    loads_by_mid: dict[int, list[BeamDistributedLoad]] = {}
    for bld in lg.beam_loads:
        loads_by_mid.setdefault(bld.member_id, []).append(bld)

    applied_vert = {"DL": 0.0, "LL": 0.0, "LR": 0.0}

    # Cache element data for force recovery and track all-released joints
    elem_cache: list[dict] = []
    node_inc_cnt: dict[int, int] = {}
    node_rel_cnt: dict[int, int] = {}

    for m in members:
        na = node_by_id[m.start_node]
        nb = node_by_id[m.end_node]
        asgn = asgn_by_mid.get(m.member_id)
        sec = sec_by_id.get(asgn.section_id) if asgn else None
        if sec is None:
            raise ValueError(f"Member {m.member_id} has no assigned section in Phase 4.")

        node_inc_cnt[m.start_node] = node_inc_cnt.get(m.start_node, 0) + 1
        node_inc_cnt[m.end_node] = node_inc_cnt.get(m.end_node, 0) + 1
        if asgn.release_start_moment:
            node_rel_cnt[m.start_node] = node_rel_cnt.get(m.start_node, 0) + 1
        if asgn.release_end_moment:
            node_rel_cnt[m.end_node] = node_rel_cnt.get(m.end_node, 0) + 1

        b_m = sec.width_mm / 1000.0
        h_m = sec.depth_mm / 1000.0
        sec_shape = str(getattr(sec, "shape", "rectangular")).lower()
        if sec_shape == "circular":
            d_m = 0.5 * (b_m + h_m)
            area = math.pi * (d_m ** 2) / 4.0
            i_gross = math.pi * (d_m ** 4) / 64.0
            iz = i_gross * (sec.cracked_iz if use_cracked else 1.0)
            iy = i_gross * (sec.cracked_iy if use_cracked else 1.0)
            j_val = (math.pi * (d_m ** 4) / 32.0) * (sec.cracked_ix if use_cracked else 1.0)
        else:
            area = b_m * h_m
            iz = (b_m * (h_m ** 3) / 12.0) * (sec.cracked_iz if use_cracked else 1.0)
            iy = (h_m * (b_m ** 3) / 12.0) * (sec.cracked_iy if use_cracked else 1.0)
            j_val = _torsional_j(b_m, h_m) * (sec.cracked_ix if use_cracked else 1.0)

        a_sy, a_sz = _shear_areas_m2(b_m, h_m, sec_shape)
        r3, L = _rotation_matrix_3x3(na, nb, asgn.beta_angle_deg)
        T = _transform_12x12(r3)
        k_loc = _local_stiffness_12x12(
            e_mod,
            g_mod,
            area,
            j_val,
            iy,
            iz,
            L,
            a_sy_m2=a_sy,
            a_sz_m2=a_sz,
            include_shear_deformation=include_shear_deformation,
        )
        phi_y_elem = (
            (12.0 * e_mod * iz) / (g_mod * a_sy * L * L)
            if (include_shear_deformation and g_mod > 0.0 and a_sy > 0.0 and L > 0.0)
            else 0.0
        )
        phi_z_elem = (
            (12.0 * e_mod * iy) / (g_mod * a_sz * L * L)
            if (include_shear_deformation and g_mod > 0.0 and a_sz > 0.0 and L > 0.0)
            else 0.0
        )

        # Build local fixed-end reaction matrix f_fe_raw (12, n_prim) and track local wy segments for midspan M+
        f_fe_raw = np.zeros((12, n_prim), dtype=float)
        wy_segs_by_case: dict[str, list[tuple[float, float, float, float]]] = {
            c_name: [] for c_name in PRIMARY_CASES
        }

        # Self-weight in DL (global Y downward)
        w_sw = -area * density
        f_eq_sw = _equivalent_nodal_loads_local(
            L, r3, w_sw, w_sw, 0.0, L, phi_y=phi_y_elem, phi_z=phi_z_elem
        )
        f_fe_raw[:, PRIMARY_IDX["DL"]] -= f_eq_sw
        applied_vert["DL"] += abs(w_sw) * L
        ey_y = r3[1, 1]
        if abs(ey_y) > 0.1:
            wy_segs_by_case["DL"].append((0.0, L, w_sw * ey_y, w_sw * ey_y))

        # Distributed member loads from Phase 5
        for bld in loads_by_mid.get(m.member_id, []):
            c_idx = PRIMARY_IDX[bld.load_case]
            if bld.load_shape == "UNI":
                d1 = 0.0 if (abs(bld.d1_m) <= 1e-4 and abs(bld.d2_m) <= 1e-4) else bld.d1_m
                d2 = L if (abs(bld.d1_m) <= 1e-4 and abs(bld.d2_m) <= 1e-4) else min(L, bld.d2_m)
                w1, w2 = bld.w1_kn_m, bld.w1_kn_m
            else:
                d1 = max(0.0, min(L, bld.d1_m))
                d2 = max(d1, min(L, bld.d2_m))
                w1, w2 = bld.w1_kn_m, bld.w2_kn_m

            f_eq = _equivalent_nodal_loads_local(L, r3, w1, w2, d1, d2, phi_y=phi_y_elem, phi_z=phi_z_elem)
            f_fe_raw[:, c_idx] -= f_eq
            if bld.load_case in applied_vert:
                applied_vert[bld.load_case] += 0.5 * (abs(w1) + abs(w2)) * max(d2 - d1, 0.0)
            if abs(ey_y) > 0.1 and d2 > d1:
                wy_segs_by_case[bld.load_case].append((d1, d2, w1 * ey_y, w2 * ey_y))

        if asgn.release_start_moment or asgn.release_end_moment:
            k_eff, f_fe_eff, released, kept, k_rr_inv, k_rk = _condense_releases(
                k_loc,
                f_fe_raw,
                asgn.release_start_moment,
                asgn.release_end_moment,
            )
        else:
            k_eff, f_fe_eff, released, kept, k_rr_inv, k_rk = (
                k_loc,
                f_fe_raw,
                [],
                None,
                None,
                None,
            )

        # Assemble global stiffness and global equivalent nodal loads (-f_fe_eff)
        ia = node_idx[m.start_node] * 6
        ib = node_idx[m.end_node] * 6
        dofs = list(range(ia, ia + 6)) + list(range(ib, ib + 6))

        k_g = T.T @ k_eff @ T
        f_eq_g = T.T @ (-f_fe_eff)

        if _HAS_SCIPY:
            d_arr = np.asarray(dofs, dtype=np.int32)
            k_rows_list.append(np.repeat(d_arr, 12))
            k_cols_list.append(np.tile(d_arr, 12))
            k_vals_list.append(k_g.ravel())
        else:
            K_glob[ia : ia + 6, ia : ia + 6] += k_g[:6, :6]
            K_glob[ia : ia + 6, ib : ib + 6] += k_g[:6, 6:]
            K_glob[ib : ib + 6, ia : ia + 6] += k_g[6:, :6]
            K_glob[ib : ib + 6, ib : ib + 6] += k_g[6:, 6:]
        F_glob[dofs, :] += f_eq_g

        elem_cache.append(
            {
                "member": m,
                "length": L,
                "dofs": dofs,
                "T": T,
                "k_loc": k_loc,
                "k_eff": k_eff,
                "release_start": asgn.release_start_moment,
                "release_end": asgn.release_end_moment,
                "f_fe_raw": f_fe_raw,
                "released": released,
                "kept": kept,
                "k_rr_inv": k_rr_inv,
                "k_rk": k_rk,
                "wy_segs": wy_segs_by_case,
            }
        )

    diaphragm_floors: set[str] = {
        sp.floor_level
        for sp in (model.slab_panels or [])
        if sp.slab_action != "void" and len(sp.polygon_m) >= 4
    }

    def _story_node_weights(floor_level: str, target_nodes: list[AnalyticalNode]) -> list[float]:
        """
        Return normalized per-node seismic lateral force weights summing to 1.0:
          - Rigid/diaphragm floors (with non-void slab panels): uniform 1 / N.
          - Non-diaphragm floors (e.g., open/flexible framing): proportional to nodal
            tributary dead-load weight (-F_glob[uy, DL]), falling back to 1 / N if <= 1e-6 kN.
        """
        n_t = len(target_nodes)
        if n_t == 0:
            return []
        if floor_level in diaphragm_floors:
            return [1.0 / n_t] * n_t
        raw_w = [
            max(0.0, float(-F_glob[node_idx[nd.node_id] * 6 + 1, PRIMARY_IDX["DL"]]))
            for nd in target_nodes
        ]
        sum_w = sum(raw_w)
        if sum_w > 1e-6:
            return [w / sum_w for w in raw_w]
        return [1.0 / n_t] * n_t

    def _apply_seismic_story_forces(
        story_forces_map: dict[str, tuple[float, float]],
        ax_map: dict[str, tuple[float, float]] | None = None,
    ) -> None:
        """
        Apply story seismic forces (EX+, EX-, EZ+, EZ-) and dual-sign opposite accidental
        eccentricity vectors F_glob_opp with NSCP 2015 Sec. 208.5.6 5% accidental torsion
        M_ta = Ax * 0.05 * L_perp * F_i distributed as a zero-net-sum force couple.
        """
        for col_k in ("EX+", "EX-", "EZ+", "EZ-"):
            F_glob[:, PRIMARY_IDX[col_k]] = 0.0
        F_glob_opp[:, :] = 0.0
        if lg.seismic_summary is None:
            return
        for st in lg.seismic_summary.stories:
            fx_story, fz_story = story_forces_map.get(st.floor_level, (st.fx_kn, st.fz_kn))
            ax_x, ax_z = ax_map.get(st.floor_level, (1.0, 1.0)) if ax_map else (1.0, 1.0)
            lvl_nodes = [
                n
                for n in nodes
                if not n.floor_level.startswith("FTG_") and abs(n.y_m - st.elevation_m) <= 0.15
            ]
            free_nodes = [n for n in lvl_nodes if not n.is_support and n.support_type == "NONE"]
            target_nodes = free_nodes if free_nodes else lvl_nodes
            if not target_nodes:
                continue
            n_t = len(target_nodes)
            weights = _story_node_weights(st.floor_level, target_nodes)
            zc = sum(n.z_m for n in target_nodes) / n_t
            xc = sum(n.x_m for n in target_nodes) / n_t
            lz_span = max(n.z_m for n in target_nodes) - min(n.z_m for n in target_nodes)
            lx_span = max(n.x_m for n in target_nodes) - min(n.x_m for n in target_nodes)
            sum_dz2 = sum((n.z_m - zc) ** 2 for n in target_nodes)
            sum_dx2 = sum((n.x_m - xc) ** 2 for n in target_nodes)
            m_ta_x = ax_x * 0.05 * lz_span * fx_story
            m_ta_z = ax_z * 0.05 * lx_span * fz_story

            for n, w_frac in zip(target_nodes, weights):
                base_dof = node_idx[n.node_id] * 6
                fx_node = fx_story * w_frac
                fz_node = fz_story * w_frac
                dfx_tor = (m_ta_x * (n.z_m - zc) / sum_dz2) if sum_dz2 > 1e-6 else 0.0
                dfz_tor = (m_ta_z * (n.x_m - xc) / sum_dx2) if sum_dx2 > 1e-6 else 0.0
                F_glob[base_dof + 0, PRIMARY_IDX["EX+"]] += fx_node + dfx_tor
                F_glob[base_dof + 0, PRIMARY_IDX["EX-"]] -= fx_node - dfx_tor
                F_glob[base_dof + 2, PRIMARY_IDX["EZ+"]] += fz_node + dfz_tor
                F_glob[base_dof + 2, PRIMARY_IDX["EZ-"]] -= fz_node - dfz_tor
                F_glob_opp[base_dof + 0, 0] += fx_node - dfx_tor
                F_glob_opp[base_dof + 0, 1] -= fx_node + dfx_tor
                F_glob_opp[base_dof + 2, 2] += fz_node - dfz_tor
                F_glob_opp[base_dof + 2, 3] -= fz_node + dfz_tor

    def _build_modal_rhs_matrix(
        floor_levels: list[str],
        modal_story_forces_kn: np.ndarray,
        direction: str,
        ax_map: dict[str, tuple[float, float]] | None = None,
        modal_story_forces_3d: np.ndarray | None = None,
        acc_sign: float = 1.0,
    ) -> np.ndarray:
        """Build full-DOF modal RHS matrix (n_dof, n_modes) with 3D coupled forces and 5% accidental torsion."""
        n_modes, n_st = modal_story_forces_kn.shape
        rhs_mod = np.zeros((n_dof, n_modes), dtype=float)
        if lg.seismic_summary is None:
            return rhs_mod
        lvl_idx = {fl: idx for idx, fl in enumerate(floor_levels)}
        for st in lg.seismic_summary.stories:
            k_st = lvl_idx.get(st.floor_level)
            if k_st is None or k_st >= n_st:
                continue
            ax_x, ax_z = ax_map.get(st.floor_level, (1.0, 1.0)) if ax_map else (1.0, 1.0)
            lvl_nodes = [
                n
                for n in nodes
                if not n.floor_level.startswith("FTG_") and abs(n.y_m - st.elevation_m) <= 0.15
            ]
            free_nodes = [n for n in lvl_nodes if not n.is_support and n.support_type == "NONE"]
            target_nodes = free_nodes if free_nodes else lvl_nodes
            if not target_nodes:
                continue
            n_t = len(target_nodes)
            weights = _story_node_weights(st.floor_level, target_nodes)
            zc = sum(n.z_m for n in target_nodes) / n_t
            xc = sum(n.x_m for n in target_nodes) / n_t
            lz_span = max(n.z_m for n in target_nodes) - min(n.z_m for n in target_nodes)
            lx_span = max(n.x_m for n in target_nodes) - min(n.x_m for n in target_nodes)
            sum_dz2 = sum((n.z_m - zc) ** 2 for n in target_nodes)
            sum_dx2 = sum((n.x_m - xc) ** 2 for n in target_nodes)
            if modal_story_forces_3d is not None and k_st < modal_story_forces_3d.shape[1]:
                fx_m = modal_story_forces_3d[:, k_st, 0]
                fz_m = modal_story_forces_3d[:, k_st, 1]
                my_m = modal_story_forces_3d[:, k_st, 2]
                free_lx = [nd for nd in lvl_nodes if (node_idx[nd.node_id] * 6 + 0) not in restrained_set]
                free_lz = [nd for nd in lvl_nodes if (node_idx[nd.node_id] * 6 + 2) not in restrained_set]
                zc_x = (sum(nd.z_m for nd in free_lx) / len(free_lx)) if free_lx else zc
                xc_z = (sum(nd.x_m for nd in free_lz) / len(free_lz)) if free_lz else xc
                sum_r2 = sum((nd.z_m - zc_x) ** 2 for nd in free_lx) + sum(
                    (nd.x_m - xc_z) ** 2 for nd in free_lz
                )
                for nd, w_frac in zip(target_nodes, weights):
                    base_dof = node_idx[nd.node_id] * 6
                    if base_dof + 0 not in restrained_set:
                        rhs_mod[base_dof + 0, :] += fx_m * w_frac
                        if direction == "X" and sum_dz2 > 1e-6:
                            rhs_mod[base_dof + 0, :] += (
                                acc_sign * ax_x * 0.05 * lz_span * fx_m * (nd.z_m - zc) / sum_dz2
                            )
                    if base_dof + 2 not in restrained_set:
                        rhs_mod[base_dof + 2, :] += fz_m * w_frac
                        if direction == "Z" and sum_dx2 > 1e-6:
                            rhs_mod[base_dof + 2, :] += (
                                acc_sign * ax_z * 0.05 * lx_span * fz_m * (nd.x_m - xc) / sum_dx2
                            )
                if sum_r2 > 1e-6:
                    for nd in free_lx:
                        rhs_mod[node_idx[nd.node_id] * 6 + 0, :] += my_m * (nd.z_m - zc_x) / sum_r2
                    for nd in free_lz:
                        rhs_mod[node_idx[nd.node_id] * 6 + 2, :] -= my_m * (nd.x_m - xc_z) / sum_r2
            else:
                f_modes_k = modal_story_forces_kn[:, k_st]
                if direction == "X":
                    m_ta = acc_sign * ax_x * 0.05 * lz_span * f_modes_k
                    for nd, w_frac in zip(target_nodes, weights):
                        base_dof = node_idx[nd.node_id] * 6
                        if base_dof + 0 not in restrained_set:
                            dfx_tor = (m_ta * (nd.z_m - zc) / sum_dz2) if sum_dz2 > 1e-6 else 0.0
                            rhs_mod[base_dof + 0, :] += f_modes_k * w_frac + dfx_tor
                else:
                    m_ta = acc_sign * ax_z * 0.05 * lx_span * f_modes_k
                    for nd, w_frac in zip(target_nodes, weights):
                        base_dof = node_idx[nd.node_id] * 6
                        if base_dof + 2 not in restrained_set:
                            dfz_tor = (m_ta * (nd.x_m - xc) / sum_dx2) if sum_dx2 > 1e-6 else 0.0
                            rhs_mod[base_dof + 2, :] += f_modes_k * w_frac + dfz_tor
        return rhs_mod

    def _solve_rsa_modal_system(
        payload: dict,
        ax_map: dict[str, tuple[float, float]] | None = None,
        solve_fn=None,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
        """Solve per-mode 3D frame displacements for both +e_acc and -e_acc accidental torsion."""
        fl_names = payload["floor_levels"]
        fx_3d = payload["X"].get("modal_story_forces_3d")
        fz_3d = payload["Z"].get("modal_story_forces_3d")
        F_mx = _build_modal_rhs_matrix(
            fl_names, payload["X"]["modal_story_forces_kn"], "X", ax_map=ax_map, modal_story_forces_3d=fx_3d, acc_sign=1.0
        )
        F_mz = _build_modal_rhs_matrix(
            fl_names, payload["Z"]["modal_story_forces_kn"], "Z", ax_map=ax_map, modal_story_forces_3d=fz_3d, acc_sign=1.0
        )
        F_mx_opp = _build_modal_rhs_matrix(
            fl_names, payload["X"]["modal_story_forces_kn"], "X", ax_map=ax_map, modal_story_forces_3d=fx_3d, acc_sign=-1.0
        )
        F_mz_opp = _build_modal_rhs_matrix(
            fl_names, payload["Z"]["modal_story_forces_kn"], "Z", ax_map=ax_map, modal_story_forces_3d=fz_3d, acc_sign=-1.0
        )
        n_mx = F_mx.shape[1]
        n_mz = F_mz.shape[1]
        rhs_f = np.hstack([
            F_mx[free_dofs, :],
            F_mz[free_dofs, :],
            F_mx_opp[free_dofs, :],
            F_mz_opp[free_dofs, :],
        ])
        u_f_mod = solve_fn(rhs_f) if solve_fn is not None else solver_fac.solve(rhs_f)
        U_mx = np.zeros((n_dof, n_mx), dtype=float)
        U_mz = np.zeros((n_dof, n_mz), dtype=float)
        U_mx_opp = np.zeros((n_dof, n_mx), dtype=float)
        U_mz_opp = np.zeros((n_dof, n_mz), dtype=float)
        U_mx[free_dofs, :] = u_f_mod[:, :n_mx]
        U_mz[free_dofs, :] = u_f_mod[:, n_mx : n_mx + n_mz]
        U_mx_opp[free_dofs, :] = u_f_mod[:, n_mx + n_mz : 2 * n_mx + n_mz]
        U_mz_opp[free_dofs, :] = u_f_mod[:, 2 * n_mx + n_mz :]
        return U_mx, U_mz, F_mx, F_mz, U_mx_opp, U_mz_opp, F_mx_opp, F_mz_opp

    def _update_u_glob_from_rsa(
        U_mx: np.ndarray,
        U_mz: np.ndarray,
        payload: dict,
        U_mx_opp: np.ndarray | None = None,
        U_mz_opp: np.ndarray | None = None,
    ) -> None:
        rho_x = payload["X"]["cqc_rho"]
        scale_x = float(payload["X"]["scale_factor"])
        rho_z = payload["Z"]["cqc_rho"]
        scale_z = float(payload["Z"]["scale_factor"])
        ux_cqc = cqc_combine_matrix(U_mx, rho_x, scale=scale_x)
        uz_cqc = cqc_combine_matrix(U_mz, rho_z, scale=scale_z)
        dom_x = int(payload["X"].get("dominant_mode_idx", 0))
        dom_z = int(payload["Z"].get("dominant_mode_idx", 0))
        dom_x = dom_x if 0 <= dom_x < U_mx.shape[1] else 0
        dom_z = dom_z if 0 <= dom_z < U_mz.shape[1] else 0
        sgn_x = np.where(U_mx[:, dom_x] < 0.0, -1.0, 1.0) if U_mx.shape[1] > 0 else 1.0
        sgn_z = np.where(U_mz[:, dom_z] < 0.0, -1.0, 1.0) if U_mz.shape[1] > 0 else 1.0
        U_glob[:, PRIMARY_IDX["EX+"]] = ux_cqc * sgn_x
        U_glob[:, PRIMARY_IDX["EX-"]] = -U_glob[:, PRIMARY_IDX["EX+"]]
        U_glob[:, PRIMARY_IDX["EZ+"]] = uz_cqc * sgn_z
        U_glob[:, PRIMARY_IDX["EZ-"]] = -U_glob[:, PRIMARY_IDX["EZ+"]]
        if U_mx_opp is not None and U_mz_opp is not None:
            ux_opp_cqc = cqc_combine_matrix(U_mx_opp, rho_x, scale=scale_x)
            uz_opp_cqc = cqc_combine_matrix(U_mz_opp, rho_z, scale=scale_z)
            sgn_xo = np.where(U_mx_opp[:, dom_x] < 0.0, -1.0, 1.0) if U_mx_opp.shape[1] > 0 else 1.0
            sgn_zo = np.where(U_mz_opp[:, dom_z] < 0.0, -1.0, 1.0) if U_mz_opp.shape[1] > 0 else 1.0
            U_glob_opp[:, 0] = ux_opp_cqc * sgn_xo
            U_glob_opp[:, 1] = -U_glob_opp[:, 0]
            U_glob_opp[:, 2] = uz_opp_cqc * sgn_zo
            U_glob_opp[:, 3] = -U_glob_opp[:, 2]

    # Apply Nodal Seismic Story Forces (EX+, EX-, EZ+, EZ-) — Pass 1 with Ax = 1.0
    active_seismic_forces: dict[str, tuple[float, float]] = {}
    if lg.seismic_summary is not None:
        active_seismic_forces = {
            st.floor_level: (st.fx_kn, st.fz_kn) for st in lg.seismic_summary.stories
        }
        _apply_seismic_story_forces(active_seismic_forces)

    # Apply Nodal Wind Story Forces (WX+, WX-, WZ+, WZ-) on windward face nodes — never buried FTG_* nodes
    if lg.wind_summary is not None:
        for st in lg.wind_summary.stories:
            lvl_nodes = [
                n
                for n in nodes
                if not n.floor_level.startswith("FTG_") and abs(n.y_m - st.elevation_m) <= 0.15
            ]
            if not lvl_nodes:
                continue
            min_x = min(n.x_m for n in lvl_nodes)
            max_x = max(n.x_m for n in lvl_nodes)
            min_z = min(n.z_m for n in lvl_nodes)
            max_z = max(n.z_m for n in lvl_nodes)

            for key, axis_off, sign, face in (
                ("WX+", 0, 1.0, [n for n in lvl_nodes if abs(n.x_m - min_x) <= 0.25]),
                ("WX-", 0, -1.0, [n for n in lvl_nodes if abs(n.x_m - max_x) <= 0.25]),
                ("WZ+", 2, 1.0, [n for n in lvl_nodes if abs(n.z_m - min_z) <= 0.25]),
                ("WZ-", 2, -1.0, [n for n in lvl_nodes if abs(n.z_m - max_z) <= 0.25]),
            ):
                targets = face if face else lvl_nodes
                total_f = (st.fx_kn if axis_off == 0 else st.fz_kn) * sign
                f_per = total_f / len(targets)
                for n in targets:
                    F_glob[node_idx[n.node_id] * 6 + axis_off, PRIMARY_IDX[key]] += f_per

    # Add in-plane slab diaphragm membrane coupling (X-Z diagonal truss links across
    # non-void slab panels) so lateral & torsional forces distribute realistically across floors
    # without affecting vertical gravity load paths or conditioning.
    if model.slab_panels:
        slab_t_by_key = {
            (sa.floor_level, sa.panel_id): sa.thickness_mm / 1000.0
            for sa in sizing.slab_assignments
        }
        # Index nodes by (floor_level, rounded x, rounded z)
        node_pos_idx: dict[tuple[str, int, int], int] = {
            (n.floor_level, int(round(n.x_m * 100)), int(round(n.z_m * 100))): node_idx[n.node_id]
            for n in nodes
            if not n.is_support
        }
        for sp in model.slab_panels:
            if sp.slab_action == "void" or len(sp.polygon_m) < 4:
                continue
            t_m = max(0.10, slab_t_by_key.get((sp.floor_level, sp.panel_id), 0.125))
            corners: list[tuple[int, float, float]] = []
            for px, pz in sp.polygon_m[:4]:
                ni = node_pos_idx.get((sp.floor_level, int(round(px * 100)), int(round(pz * 100))))
                if ni is not None:
                    corners.append((ni, px, pz))
            if len(corners) < 4:
                continue
            # Couple opposite diagonals (0-2 and 1-3) in the horizontal X-Z plane only
            for a_i, b_i in ((0, 2), (1, 3)):
                na_i, xa, za = corners[a_i]
                nb_i, xb, zb = corners[b_i]
                if na_i == nb_i:
                    continue
                dx_d = xb - xa
                dz_d = zb - za
                L_d = math.hypot(dx_d, dz_d)
                if L_d <= 0.25:
                    continue
                # Equivalent diagonal membrane strut area = 0.25 * t_slab * L_d (physically scaled)
                k_axial = e_mod * (0.25 * t_m * L_d) / L_d
                cx_d, cz_d = dx_d / L_d, dz_d / L_d
                idx4 = (na_i * 6 + 0, na_i * 6 + 2, nb_i * 6 + 0, nb_i * 6 + 2)
                v_dir = (cx_d, cz_d, -cx_d, -cz_d)
                if _HAS_SCIPY:
                    idx4_arr = np.asarray(idx4, dtype=np.int32)
                    v_arr = np.asarray(v_dir, dtype=float)
                    k_strut = k_axial * np.outer(v_arr, v_arr)
                    k_rows_list.append(np.repeat(idx4_arr, 4))
                    k_cols_list.append(np.tile(idx4_arr, 4))
                    k_vals_list.append(k_strut.ravel())
                else:
                    for r_i, dr in enumerate(idx4):
                        kr = k_axial * v_dir[r_i]
                        for c_i, dc in enumerate(idx4):
                            K_glob[dr, dc] += kr * v_dir[c_i]

    if _HAS_SCIPY:
        if k_rows_list:
            K_glob = scipy_sp.csc_matrix(
                (
                    np.concatenate(k_vals_list),
                    (np.concatenate(k_rows_list), np.concatenate(k_cols_list)),
                ),
                shape=(n_dof, n_dof),
            )
        else:
            K_glob = scipy_sp.csc_matrix((n_dof, n_dof), dtype=float)

    # Identify restrained vs free DOFs
    restrained: list[int] = []
    support_nodes: list[AnalyticalNode] = []
    for n in nodes:
        if n.is_support and n.support_type != "NONE":
            support_nodes.append(n)
            b = node_idx[n.node_id] * 6
            if n.support_type == "FIXED":
                restrained.extend(range(b, b + 6))
            elif n.support_type == "PINNED":
                restrained.extend([b, b + 1, b + 2])

    if not restrained:
        raise ValueError("Model has no supports defined. Assign supports in Module 03 before running analysis.")

    restrained_set = set(restrained)
    free_dofs = [i for i in range(n_dof) if i not in restrained_set]

    if _HAS_SCIPY:
        K_ff = K_glob[free_dofs, :][:, free_dofs].tocsc()
        diag = K_ff.diagonal()
    else:
        K_ff = K_glob[np.ix_(free_dofs, free_dofs)]
        diag = np.diag(K_ff)
    F_f = F_glob[free_dofs, :]
    F_f_opp = F_glob_opp[free_dofs, :]

    # Prune zero-diagonal DOFs and stabilize any all-released rotational pin mechanisms
    max_diag = float(np.max(np.abs(diag))) if len(diag) else 1.0
    eps = max(1e-6, max_diag * 1e-12)
    active_idx = np.flatnonzero(np.abs(diag) >= eps)

    free_pos = {dof: idx for idx, dof in enumerate(free_dofs)}
    active_pos = {int(f_i): idx for idx, f_i in enumerate(active_idx)}
    rot_stabilize_pos: list[int] = []
    for n in nodes:
        if n.is_support and n.support_type != "NONE":
            continue
        inc = node_inc_cnt.get(n.node_id, 0)
        if inc > 0 and node_rel_cnt.get(n.node_id, 0) == inc:
            b = node_idx[n.node_id] * 6
            for off in (3, 4, 5):
                fp = free_pos.get(b + off)
                if fp is not None and fp in active_pos:
                    rot_stabilize_pos.append(active_pos[fp])

    solver_fac = _StiffnessFactorizer(K_ff, active_idx, max_diag, rot_stabilize_pos)

    # NSCP 2015 Sec. 208.5.3 Dynamic Modal & Response Spectrum Analysis (CQC)
    rsa_summary: ResponseSpectrumSummary | None = None
    rsa_modal_payload: dict | None = None
    rsa_modal_active = False
    U_modes_x: np.ndarray | None = None
    U_modes_z: np.ndarray | None = None
    F_modes_x: np.ndarray | None = None
    F_modes_z: np.ndarray | None = None
    U_modes_x_opp: np.ndarray | None = None
    U_modes_z_opp: np.ndarray | None = None
    F_modes_x_opp: np.ndarray | None = None
    F_modes_z_opp: np.ndarray | None = None
    is_vert_irregular = False
    precomputed_rsa: tuple[np.ndarray, np.ndarray, list[list[int]], list[list[int]], list] | dict | None = None
    has_seismic_stories = bool(lg.seismic_summary is not None and lg.seismic_summary.stories)

    if has_seismic_stories:
        sorted_st = sorted(lg.seismic_summary.stories, key=lambda s: s.elevation_m)
        heights = []
        prev_el = 0.0
        for st_i in sorted_st:
            h_st = st_i.elevation_m - prev_el
            if h_st > 0.1:
                heights.append(h_st)
            prev_el = st_i.elevation_m
            lvl_up = st_i.floor_level.upper()
            if "MEZZ" in lvl_up or "SPLIT" in lvl_up:
                is_vert_irregular = True
        if len(heights) >= 2 and min(heights) > 0.1:
            if (max(heights) / min(heights)) > 1.30:
                is_vert_irregular = True

        rsa_bundle_3d = build_rsa_unit_loads_3d(free_dofs, nodes, node_idx, lg.seismic_summary)
        if rsa_bundle_3d is not None:
            rhs_3d = rsa_bundle_3d["rhs_3d"]
            rhs_all = np.hstack([F_f, F_f_opp, rhs_3d])
            U_all = solver_fac.solve(rhs_all)
            U_f = U_all[:, :n_prim]
            U_f_opp = U_all[:, n_prim : n_prim + 4]
            precomputed_rsa = {
                "mode": "3d",
                "u_3d": U_all[:, n_prim + 4 :],
                "rhs_3d": rhs_3d,
                "stories": rsa_bundle_3d["stories"],
                "plan_dims": rsa_bundle_3d["plan_dims"],
            }
        else:
            rsa_bundle = build_rsa_unit_loads(free_dofs, nodes, node_idx, lg.seismic_summary)
            if rsa_bundle is not None:
                rhs_x, rhs_z, fl_dofs_x, fl_dofs_z, rsa_stories = rsa_bundle
                n_s = len(rsa_stories)
                rhs_all = np.hstack([F_f, F_f_opp, rhs_x, rhs_z])
                U_all = solver_fac.solve(rhs_all)
                U_f = U_all[:, :n_prim]
                U_f_opp = U_all[:, n_prim : n_prim + 4]
                precomputed_rsa = (
                    U_all[:, n_prim + 4 : n_prim + 4 + n_s],
                    U_all[:, n_prim + 4 + n_s :],
                    fl_dofs_x,
                    fl_dofs_z,
                    rsa_stories,
                )
            else:
                U_all = solver_fac.solve(np.hstack([F_f, F_f_opp]))
                U_f = U_all[:, :n_prim]
                U_f_opp = U_all[:, n_prim:]

        try:
            res_rsa = compute_response_spectrum_summary(
                K_ff,
                free_dofs,
                n_dof,
                nodes,
                node_idx,
                lg.seismic_summary,
                lg.seismic,
                is_irregular=is_vert_irregular,
                precomputed_unit_disps=precomputed_rsa,
                return_modal_payload=True,
            )
            if len(res_rsa) == 3:
                rsa_summary, dyn_forces, rsa_modal_payload = res_rsa
            else:
                rsa_summary, dyn_forces = res_rsa
                rsa_modal_payload = None

            if lg.seismic.use_response_spectrum:
                if not dyn_forces or rsa_summary is None:
                    raise ValueError(
                        "Dynamic Response Spectrum Analysis produced no valid modal story forces."
                    )
                active_seismic_forces = dict(dyn_forces)
                _apply_seismic_story_forces(active_seismic_forces)
                F_f = F_glob[free_dofs, :]
                F_f_opp = F_glob_opp[free_dofs, :]
                if rsa_modal_payload is not None:
                    (
                        U_modes_x,
                        U_modes_z,
                        F_modes_x,
                        F_modes_z,
                        U_modes_x_opp,
                        U_modes_z_opp,
                        F_modes_x_opp,
                        F_modes_z_opp,
                    ) = _solve_rsa_modal_system(rsa_modal_payload)
                    rsa_modal_active = True
                else:
                    lat_rsa = [PRIMARY_IDX["EX+"], PRIMARY_IDX["EX-"], PRIMARY_IDX["EZ+"], PRIMARY_IDX["EZ-"]]
                    U_rsa_se = solver_fac.solve(np.hstack([F_f[:, lat_rsa], F_f_opp]))
                    U_f[:, lat_rsa] = U_rsa_se[:, :4]
                    U_f_opp = U_rsa_se[:, 4:]
        except Exception as exc:
            if lg.seismic.use_response_spectrum:
                raise ValueError(
                    f"Dynamic Response Spectrum Analysis (NSCP Sec. 208.5.3) failed: {exc}"
                ) from exc
            rsa_summary = None
            rsa_modal_payload = None
    else:
        U_all = solver_fac.solve(np.hstack([F_f, F_f_opp]))
        U_f = U_all[:, :n_prim]
        U_f_opp = U_all[:, n_prim:]

    U_glob = np.zeros((n_dof, n_prim), dtype=float)
    U_glob[free_dofs, :] = U_f
    U_glob_opp = np.zeros((n_dof, 4), dtype=float)
    U_glob_opp[free_dofs, :] = U_f_opp
    if rsa_modal_active and rsa_modal_payload is not None and U_modes_x is not None and U_modes_z is not None:
        _update_u_glob_from_rsa(
            U_modes_x,
            U_modes_z,
            rsa_modal_payload,
            U_mx_opp=U_modes_x_opp,
            U_mz_opp=U_modes_z_opp,
        )

    # NSCP 2015 Sec. 208.5.6 Eq. 208-18: Torsional Amplification Factor Ax
    # Check Delta_max / Delta_avg per diaphragm across both +/- e_acc signs; if > 1.20,
    # amplify M_ta by Ax = min(3.0, (ratio/1.2)^2) and re-solve BEFORE P-Delta.
    ax_map: dict[str, tuple[float, float]] = {}
    torsional_ax_by_floor: dict[str, dict[str, float]] = {}
    if lg.seismic_summary is not None and lg.seismic_summary.stories:
        needs_ax_resolve = False
        for st in lg.seismic_summary.stories:
            lvl_nodes = [
                n
                for n in nodes
                if not n.floor_level.startswith("FTG_") and abs(n.y_m - st.elevation_m) <= 0.15
            ]
            free_lvl = [n for n in lvl_nodes if not n.is_support and n.support_type == "NONE"]
            target_nodes = free_lvl if free_lvl else lvl_nodes
            if len(target_nodes) < 4:
                continue
            dxs_p = [abs(float(U_glob[node_idx[n.node_id] * 6 + 0, PRIMARY_IDX["EX+"]])) for n in target_nodes]
            dxs_n = [abs(float(U_glob_opp[node_idx[n.node_id] * 6 + 0, 0])) for n in target_nodes]
            dzs_p = [abs(float(U_glob[node_idx[n.node_id] * 6 + 2, PRIMARY_IDX["EZ+"]])) for n in target_nodes]
            dzs_n = [abs(float(U_glob_opp[node_idx[n.node_id] * 6 + 2, 2])) for n in target_nodes]
            # NSCP 2015 Sec. 208.5.6 Eq. 208-18: delta_avg = 0.5 * (delta_max + delta_min)
            avg_dx_p = 0.5 * (max(dxs_p) + min(dxs_p))
            avg_dx_n = 0.5 * (max(dxs_n) + min(dxs_n))
            avg_dz_p = 0.5 * (max(dzs_p) + min(dzs_p))
            avg_dz_n = 0.5 * (max(dzs_n) + min(dzs_n))
            rx_p = (max(dxs_p) / avg_dx_p) if avg_dx_p > 1e-9 else 1.0
            rx_n = (max(dxs_n) / avg_dx_n) if avg_dx_n > 1e-9 else 1.0
            rz_p = (max(dzs_p) / avg_dz_p) if avg_dz_p > 1e-9 else 1.0
            rz_n = (max(dzs_n) / avg_dz_n) if avg_dz_n > 1e-9 else 1.0
            rx = max(rx_p, rx_n)
            rz = max(rz_p, rz_n)
            ax_x = min(3.0, (rx / 1.20) ** 2) if rx > 1.20 else 1.0
            ax_z = min(3.0, (rz / 1.20) ** 2) if rz > 1.20 else 1.0
            ax_map[st.floor_level] = (ax_x, ax_z)
            torsional_ax_by_floor[st.floor_level] = {
                "ax_x": round(ax_x, 3),
                "ax_z": round(ax_z, 3),
                "ratio_x": round(rx, 3),
                "ratio_z": round(rz, 3),
            }
            if ax_x > 1.001 or ax_z > 1.001:
                needs_ax_resolve = True

        if needs_ax_resolve:
            # NSCP 2015 Sec. 208.5.3.5: Torsional irregularity requires 100% static base-shear
            # scaling for Dynamic RSA (instead of 90% regular scaling).
            if lg.seismic.use_response_spectrum and not is_vert_irregular:
                res_irr = compute_response_spectrum_summary(
                    K_ff,
                    free_dofs,
                    n_dof,
                    nodes,
                    node_idx,
                    lg.seismic_summary,
                    lg.seismic,
                    is_irregular=True,
                    precomputed_unit_disps=precomputed_rsa,
                    return_modal_payload=True,
                )
                if len(res_irr) == 3:
                    rsa_summary, dyn_forces_irr, rsa_modal_payload = res_irr
                else:
                    rsa_summary, dyn_forces_irr = res_irr
                if dyn_forces_irr:
                    active_seismic_forces = dict(dyn_forces_irr)
            _apply_seismic_story_forces(active_seismic_forces, ax_map=ax_map)
            F_f = F_glob[free_dofs, :]
            F_f_opp = F_glob_opp[free_dofs, :]
            if rsa_modal_active and rsa_modal_payload is not None:
                (
                    U_modes_x,
                    U_modes_z,
                    F_modes_x,
                    F_modes_z,
                    U_modes_x_opp,
                    U_modes_z_opp,
                    F_modes_x_opp,
                    F_modes_z_opp,
                ) = _solve_rsa_modal_system(rsa_modal_payload, ax_map=ax_map)
                _update_u_glob_from_rsa(
                    U_modes_x,
                    U_modes_z,
                    rsa_modal_payload,
                    U_mx_opp=U_modes_x_opp,
                    U_mz_opp=U_modes_z_opp,
                )
            else:
                lat_indices = [
                    PRIMARY_IDX["EX+"],
                    PRIMARY_IDX["EX-"],
                    PRIMARY_IDX["EZ+"],
                    PRIMARY_IDX["EZ-"],
                ]
                u_lat_ax = solver_fac.solve(np.hstack([F_f[:, lat_indices], F_f_opp]))
                if np.all(np.isfinite(u_lat_ax)):
                    for col_pos, p_idx in enumerate(lat_indices):
                        U_glob[free_dofs, p_idx] = u_lat_ax[:, col_pos]
                    U_glob_opp[free_dofs, :] = u_lat_ax[:, 4:]

    # Optional P-Delta second-order geometric stiffness [K + K_G] (NSCP 2015 Sec. 208.10.3 / 406.6.4.4)
    pdelta_applied = False
    K_geo = None
    lat_indices_pd = list(range(n_prim))
    if lg.seismic.use_pdelta:
        # Pass 1 gravity axial compression P_g = 1.2*DL + 0.5*LL in every column
        if _HAS_SCIPY:
            kg_rows_list: list[np.ndarray] = []
            kg_cols_list: list[np.ndarray] = []
            kg_vals_list: list[np.ndarray] = []
        else:
            K_geo = np.zeros((n_dof, n_dof), dtype=float)
        has_geo = False
        for ec in elem_cache:
            ec["kg_loc"] = None
            if ec["member"].member_type != "column":
                continue
            dofs = ec["dofs"]
            T = ec["T"]
            k_loc = ec["k_loc"]
            f_fe = ec["f_fe_raw"]
            # Local end forces for 1.2 DL + 0.5 LL
            u_g = 1.2 * U_glob[dofs, PRIMARY_IDX["DL"]] + 0.5 * U_glob[dofs, PRIMARY_IDX["LL"]]
            f_g = k_loc @ (T @ u_g) + 1.2 * f_fe[:, PRIMARY_IDX["DL"]] + 0.5 * f_fe[:, PRIMARY_IDX["LL"]]
            p_comp = max(0.0, float(f_g[0]))  # +f_loc[0] is compression on start node
            if p_comp > 1e-3:
                kg_loc = _local_geometric_stiffness_12x12(p_comp, ec["length"])
                if ec["released"]:
                    try:
                        k_comb_cond, _, _, _, _, _ = _condense_releases(
                            k_loc + kg_loc,
                            f_fe,
                            ec["release_start"],
                            ec["release_end"],
                        )
                        kg_eff = k_comb_cond - ec["k_eff"]
                    except np.linalg.LinAlgError:
                        kg_eff = kg_loc.copy()
                        kg_eff[ec["released"], :] = 0.0
                        kg_eff[:, ec["released"]] = 0.0
                else:
                    kg_eff = kg_loc
                ec["kg_loc"] = kg_eff
                kg_g = T.T @ kg_eff @ T
                if _HAS_SCIPY:
                    d_arr = np.asarray(dofs, dtype=np.int32)
                    kg_rows_list.append(np.repeat(d_arr, 12))
                    kg_cols_list.append(np.tile(d_arr, 12))
                    kg_vals_list.append(kg_g.ravel())
                else:
                    ia_p, ib_p = dofs[0], dofs[6]
                    K_geo[ia_p : ia_p + 6, ia_p : ia_p + 6] += kg_g[:6, :6]
                    K_geo[ia_p : ia_p + 6, ib_p : ib_p + 6] += kg_g[:6, 6:]
                    K_geo[ib_p : ib_p + 6, ia_p : ia_p + 6] += kg_g[6:, :6]
                    K_geo[ib_p : ib_p + 6, ib_p : ib_p + 6] += kg_g[6:, 6:]
                has_geo = True

        if has_geo:
            if _HAS_SCIPY:
                K_geo = scipy_sp.csc_matrix(
                    (
                        np.concatenate(kg_vals_list),
                        (np.concatenate(kg_rows_list), np.concatenate(kg_cols_list)),
                    ),
                    shape=(n_dof, n_dof),
                )
                K_geo_act = K_geo[free_dofs, :][:, free_dofs][active_idx, :][:, active_idx].tocsc()
                K_eff_act = (solver_fac.K_act + K_geo_act).tocsc()

                # Verify K_eff remains symmetric positive-definite on active DOFs (not past Euler buckling)
                need_dense_chol = len(active_idx) <= 2500
                if not need_dense_chol:
                    try:
                        G_sym = (-0.5 * (K_geo_act + K_geo_act.T)).tocsc()
                        K_sym = (0.5 * (solver_fac.K_act + solver_fac.K_act.T)).tocsc()
                        minv_op = spla.LinearOperator(K_sym.shape, matvec=solver_fac.lu.solve)
                        eigvals = spla.eigsh(
                            G_sym,
                            k=1,
                            M=K_sym,
                            Minv=minv_op,
                            which="LA",
                            tol=1e-2,
                            maxiter=200,
                            return_eigenvectors=False,
                        )
                        if float(eigvals[0]) >= 1.0 - 1e-9:
                            raise ValueError(
                                "Structure is elastically unstable under P-Delta gravity loads "
                                "(effective stiffness [K + K_G] is not positive-definite). "
                                "Upsize columns or reduce gravity load / story height."
                            )
                    except ValueError:
                        raise
                    except Exception:
                        need_dense_chol = True

                if need_dense_chol:
                    K_eff_d = K_eff_act.toarray()
                    K_eff_sym = 0.5 * (K_eff_d + K_eff_d.T)
                    try:
                        np.linalg.cholesky(K_eff_sym)
                    except np.linalg.LinAlgError as exc:
                        raise ValueError(
                            "Structure is elastically unstable under P-Delta gravity loads "
                            "(effective stiffness [K + K_G] is not positive-definite). "
                            "Upsize columns or reduce gravity load / story height."
                        ) from exc

                pd_rhs_list = [
                    np.ascontiguousarray(F_f[active_idx, :][:, lat_indices_pd], dtype=float),
                    np.ascontiguousarray(F_f_opp[active_idx, :], dtype=float),
                ]
                if rsa_modal_active and F_modes_x is not None and F_modes_z is not None:
                    n_mx_pd = F_modes_x.shape[1]
                    n_mz_pd = F_modes_z.shape[1]
                    pd_rhs_list.extend([
                        np.ascontiguousarray(F_modes_x[free_dofs, :][active_idx, :], dtype=float),
                        np.ascontiguousarray(F_modes_z[free_dofs, :][active_idx, :], dtype=float),
                    ])
                    if F_modes_x_opp is not None and F_modes_z_opp is not None:
                        pd_rhs_list.extend([
                            np.ascontiguousarray(F_modes_x_opp[free_dofs, :][active_idx, :], dtype=float),
                            np.ascontiguousarray(F_modes_z_opp[free_dofs, :][active_idx, :], dtype=float),
                        ])
                pd_rhs = np.hstack(pd_rhs_list)
                try:
                    pd_sol = spla.splu(K_eff_act).solve(pd_rhs)
                except RuntimeError as exc:
                    raise ValueError(f"P-Delta second-order solve failed: {exc}") from exc
                u_act_pd = pd_sol[:, : len(lat_indices_pd)]
                u_act_pd_opp = pd_sol[:, len(lat_indices_pd) : len(lat_indices_pd) + 4]
            else:
                K_eff = K_ff + K_geo[np.ix_(free_dofs, free_dofs)]
                K_eff_act = K_eff[np.ix_(active_idx, active_idx)]
                if rot_stabilize_pos:
                    K_eff_act = K_eff_act.copy()
                    reg_pd = max(1e-6, max_diag * 1e-10)
                    for p in rot_stabilize_pos:
                        K_eff_act[p, p] += reg_pd
                K_eff_sym = 0.5 * (K_eff_act + K_eff_act.T)
                try:
                    np.linalg.cholesky(K_eff_sym)
                except np.linalg.LinAlgError as exc:
                    raise ValueError(
                        "Structure is elastically unstable under P-Delta gravity loads "
                        "(effective stiffness [K + K_G] is not positive-definite). "
                        "Upsize columns or reduce gravity load / story height."
                    ) from exc
                pd_rhs_list = [
                    F_f[active_idx, :][:, lat_indices_pd],
                    F_f_opp[active_idx, :],
                ]
                if rsa_modal_active and F_modes_x is not None and F_modes_z is not None:
                    n_mx_pd = F_modes_x.shape[1]
                    n_mz_pd = F_modes_z.shape[1]
                    pd_rhs_list.extend([
                        F_modes_x[free_dofs, :][active_idx, :],
                        F_modes_z[free_dofs, :][active_idx, :],
                    ])
                    if F_modes_x_opp is not None and F_modes_z_opp is not None:
                        pd_rhs_list.extend([
                            F_modes_x_opp[free_dofs, :][active_idx, :],
                            F_modes_z_opp[free_dofs, :][active_idx, :],
                        ])
                pd_rhs = np.hstack(pd_rhs_list)
                try:
                    pd_sol = np.linalg.solve(K_eff_act, pd_rhs)
                except np.linalg.LinAlgError as exc:
                    raise ValueError(f"P-Delta second-order solve failed: {exc}") from exc
                u_act_pd = pd_sol[:, : len(lat_indices_pd)]
                u_act_pd_opp = pd_sol[:, len(lat_indices_pd) : len(lat_indices_pd) + 4]

            if not (np.all(np.isfinite(u_act_pd)) and np.all(np.isfinite(u_act_pd_opp))):
                raise ValueError("P-Delta second-order solve produced non-finite displacements.")
            u_lat_pd = np.zeros((len(free_dofs), len(lat_indices_pd)), dtype=float)
            u_lat_pd[active_idx, :] = u_act_pd
            for col_pos, p_idx in enumerate(lat_indices_pd):
                U_glob[free_dofs, p_idx] = u_lat_pd[:, col_pos]
            u_opp_pd = np.zeros((len(free_dofs), 4), dtype=float)
            u_opp_pd[active_idx, :] = u_act_pd_opp
            U_glob_opp[free_dofs, :] = u_opp_pd
            if rsa_modal_active and rsa_modal_payload is not None and F_modes_x is not None and F_modes_z is not None:
                n_mx_pd = F_modes_x.shape[1]
                n_mz_pd = F_modes_z.shape[1]
                c0 = len(lat_indices_pd) + 4
                u_f_mx = np.zeros((len(free_dofs), n_mx_pd), dtype=float)
                u_f_mz = np.zeros((len(free_dofs), n_mz_pd), dtype=float)
                u_f_mx[active_idx, :] = pd_sol[:, c0 : c0 + n_mx_pd]
                u_f_mz[active_idx, :] = pd_sol[:, c0 + n_mx_pd : c0 + n_mx_pd + n_mz_pd]
                U_modes_x = np.zeros((n_dof, n_mx_pd), dtype=float)
                U_modes_z = np.zeros((n_dof, n_mz_pd), dtype=float)
                U_modes_x[free_dofs, :] = u_f_mx
                U_modes_z[free_dofs, :] = u_f_mz
                if F_modes_x_opp is not None and F_modes_z_opp is not None and pd_sol.shape[1] >= c0 + 2 * (n_mx_pd + n_mz_pd):
                    c1 = c0 + n_mx_pd + n_mz_pd
                    u_f_mx_opp = np.zeros((len(free_dofs), n_mx_pd), dtype=float)
                    u_f_mz_opp = np.zeros((len(free_dofs), n_mz_pd), dtype=float)
                    u_f_mx_opp[active_idx, :] = pd_sol[:, c1 : c1 + n_mx_pd]
                    u_f_mz_opp[active_idx, :] = pd_sol[:, c1 + n_mx_pd :]
                    U_modes_x_opp = np.zeros((n_dof, n_mx_pd), dtype=float)
                    U_modes_z_opp = np.zeros((n_dof, n_mz_pd), dtype=float)
                    U_modes_x_opp[free_dofs, :] = u_f_mx_opp
                    U_modes_z_opp[free_dofs, :] = u_f_mz_opp
                _update_u_glob_from_rsa(
                    U_modes_x,
                    U_modes_z,
                    rsa_modal_payload,
                    U_mx_opp=U_modes_x_opp,
                    U_mz_opp=U_modes_z_opp,
                )
            pdelta_applied = True

    # DSM solver stability classification & conditioning diagnostics
    active_set = set(active_idx.tolist())
    pruned_trans_count = sum(
        1 for pos, dof in enumerate(free_dofs)
        if pos not in active_set and (dof % 6) in (0, 1, 2)
    )
    ill_cond_thresh = max(1e-8, max_diag * (1e-12 if rot_stabilize_pos else 1e-11))
    if solver_fac.has_nonfinite or not np.all(np.isfinite(U_glob)):
        solver_stability_status = "UNSTABLE"
    elif solver_fac.used_reg or pruned_trans_count > 0:
        solver_stability_status = "MECHANISM_DETECTED"
    elif solver_fac.min_pivot is not None and solver_fac.min_pivot < ill_cond_thresh:
        solver_stability_status = "ILL_CONDITIONED"
    elif rot_stabilize_pos:
        solver_stability_status = "STABILIZED_ROTATIONAL_DOF"
    else:
        solver_stability_status = "STABLE"
    solver_diagnostics = {
        "status": solver_stability_status,
        "used_tikhonov_reg": bool(solver_fac.used_reg),
        "reg_magnitude": float(solver_fac.reg_magnitude),
        "rot_stabilized_dofs": int(solver_fac.rot_stabilize_count),
        "pruned_translational_dofs": int(pruned_trans_count),
        "min_pivot": float(solver_fac.min_pivot) if solver_fac.min_pivot is not None else None,
        "max_diag": float(max_diag),
    }

    # Support reactions: R = K * U - F (+ K_G * U_lat for second-order P-Delta equilibrium)
    R_glob = K_glob @ U_glob - F_glob
    R_glob_opp = K_glob @ U_glob_opp - F_glob_opp
    if pdelta_applied and K_geo is not None:
        R_glob[:, lat_indices_pd] += K_geo @ U_glob[:, lat_indices_pd]
        R_glob_opp += K_geo @ U_glob_opp
    R_modes_x: np.ndarray | None = None
    R_modes_z: np.ndarray | None = None
    R_modes_x_opp: np.ndarray | None = None
    R_modes_z_opp: np.ndarray | None = None
    if rsa_modal_active and U_modes_x is not None and U_modes_z is not None and F_modes_x is not None and F_modes_z is not None:
        R_modes_x = K_glob @ U_modes_x - F_modes_x
        R_modes_z = K_glob @ U_modes_z - F_modes_z
        if pdelta_applied and K_geo is not None:
            R_modes_x += K_geo @ U_modes_x
            R_modes_z += K_geo @ U_modes_z
        if (
            U_modes_x_opp is not None
            and U_modes_z_opp is not None
            and F_modes_x_opp is not None
            and F_modes_z_opp is not None
        ):
            R_modes_x_opp = K_glob @ U_modes_x_opp - F_modes_x_opp
            R_modes_z_opp = K_glob @ U_modes_z_opp - F_modes_z_opp
            if pdelta_applied and K_geo is not None:
                R_modes_x_opp += K_geo @ U_modes_x_opp
                R_modes_z_opp += K_geo @ U_modes_z_opp

    # Primary vertical equilibrium diagnostics
    prim_vert_rxn: dict[str, float] = {}
    for key in ("DL", "LL", "LR"):
        c_idx = PRIMARY_IDX[key]
        total_fy = sum(float(R_glob[node_idx[n.node_id] * 6 + 1, c_idx]) for n in support_nodes)
        prim_vert_rxn[key] = round(total_fy, 3)

    # Elastic displacements (mm) for EX+ and EZ+ (governing across +/- e_acc, preserving sign coherence)
    seismic_disps: dict[str, dict[int, tuple[float, float, float]]] = {"EX+": {}, "EZ+": {}}
    case_disps: dict[str, dict[int, tuple[float, float, float]]] = {
        k: {} for k in ("DL", "LL", "LR", "EX+", "EZ+", "WX+", "WZ+")
    }
    gov_ex_disp = U_glob[:, PRIMARY_IDX["EX+"]]
    gov_ez_disp = U_glob[:, PRIMARY_IDX["EZ+"]]
    if nodes:
        peak_ux_p = max(abs(float(U_glob[node_idx[n.node_id] * 6 + 0, PRIMARY_IDX["EX+"]])) for n in nodes)
        peak_ux_o = max(abs(float(U_glob_opp[node_idx[n.node_id] * 6 + 0, 0])) for n in nodes)
        if peak_ux_o > peak_ux_p + 1e-12:
            gov_ex_disp = U_glob_opp[:, 0]
        peak_uz_p = max(abs(float(U_glob[node_idx[n.node_id] * 6 + 2, PRIMARY_IDX["EZ+"]])) for n in nodes)
        peak_uz_o = max(abs(float(U_glob_opp[node_idx[n.node_id] * 6 + 2, 2])) for n in nodes)
        if peak_uz_o > peak_uz_p + 1e-12:
            gov_ez_disp = U_glob_opp[:, 2]
    for key in case_disps:
        c_idx = PRIMARY_IDX[key]
        u_col = gov_ex_disp if key == "EX+" else (gov_ez_disp if key == "EZ+" else U_glob[:, c_idx])
        target = case_disps[key]
        for n in nodes:
            b = node_idx[n.node_id] * 6
            disp_t = (
                float(u_col[b + 0]) * 1000.0,
                float(u_col[b + 1]) * 1000.0,
                float(u_col[b + 2]) * 1000.0,
            )
            target[n.node_id] = disp_t
            if key in seismic_disps:
                seismic_disps[key][n.node_id] = disp_t

    # Recover member local end forces for all 11 primary cases and opposite-e_acc seismic cases
    member_prim_forces: dict[int, np.ndarray] = {}
    member_opp_forces: dict[int, np.ndarray] = {}
    member_modal_forces: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    member_modal_forces_opp: dict[int, tuple[np.ndarray, np.ndarray]] = {}
    zero_fe_4 = np.zeros((12, 4), dtype=float)
    for ec in elem_cache:
        f_loc = _recover_elem_local_forces(ec, U_glob, ec["f_fe_raw"], include_pdelta=False)
        f_opp = _recover_elem_local_forces(ec, U_glob_opp, zero_fe_4, include_pdelta=False)
        if pdelta_applied and ec.get("kg_loc") is not None:
            u_loc_pd = ec["T"] @ U_glob[ec["dofs"], :]
            u_loc_opp = ec["T"] @ U_glob_opp[ec["dofs"], :]
            if ec["released"]:
                kept = ec["kept"]
                rel = ec["released"]
                u_eff_pd = u_loc_pd.copy()
                u_eff_pd[rel, :] = -ec["k_rr_inv"] @ (
                    ec["f_fe_raw"][rel, :] + ec["k_rk"] @ u_loc_pd[kept, :]
                )
                u_eff_opp = u_loc_opp.copy()
                u_eff_opp[rel, :] = -ec["k_rr_inv"] @ (ec["k_rk"] @ u_loc_opp[kept, :])
            else:
                u_eff_pd = u_loc_pd
                u_eff_opp = u_loc_opp
            f_loc[:, lat_indices_pd] += ec["kg_loc"] @ u_eff_pd[:, lat_indices_pd]
            f_opp += ec["kg_loc"] @ u_eff_opp
        member_prim_forces[ec["member"].member_id] = f_loc
        member_opp_forces[ec["member"].member_id] = f_opp
        if rsa_modal_active and U_modes_x is not None and U_modes_z is not None:
            f_mx = _recover_elem_local_forces(ec, U_modes_x, include_pdelta=pdelta_applied)
            f_mz = _recover_elem_local_forces(ec, U_modes_z, include_pdelta=pdelta_applied)
            member_modal_forces[ec["member"].member_id] = (f_mx, f_mz)
            if U_modes_x_opp is not None and U_modes_z_opp is not None:
                f_mx_o = _recover_elem_local_forces(ec, U_modes_x_opp, include_pdelta=pdelta_applied)
                f_mz_o = _recover_elem_local_forces(ec, U_modes_z_opp, include_pdelta=pdelta_applied)
                member_modal_forces_opp[ec["member"].member_id] = (f_mx_o, f_mz_o)

    combos = lg.combinations
    lrfd_combos = [c for c in combos if c.design_basis == "LRFD"]
    asd_combos = [c for c in combos if c.design_basis == "ASD"]

    def _build_combo_matrix(combo_list, zero_seismic: bool = False) -> np.ndarray:
        mat = np.zeros((n_prim, len(combo_list)), dtype=float)
        for j, c in enumerate(combo_list):
            for k, fac in c.factors.items():
                if k in PRIMARY_IDX:
                    if zero_seismic and k in ("EX+", "EX-", "EZ+", "EZ-"):
                        continue
                    mat[PRIMARY_IDX[k], j] = fac
        return mat

    asd_list = asd_combos or combos
    lrfd_list = lrfd_combos or combos
    design_combos = lrfd_combos if lrfd_combos else combos

    C_asd = _build_combo_matrix(asd_list)
    C_lrfd = _build_combo_matrix(lrfd_list)
    C_design = _build_combo_matrix(design_combos)
    C_asd_ns = _build_combo_matrix(asd_list, zero_seismic=True)
    C_lrfd_ns = _build_combo_matrix(lrfd_list, zero_seismic=True)
    C_design_ns = _build_combo_matrix(design_combos, zero_seismic=True)
    asd_names = [c.name for c in asd_list]
    lrfd_names = [c.name for c in lrfd_list]
    design_names = [c.name for c in design_combos]
    n_design = len(design_combos)
    seis_cols = (PRIMARY_IDX["EX+"], PRIMARY_IDX["EX-"], PRIMARY_IDX["EZ+"], PRIMARY_IDX["EZ-"])

    def _with_opp_seismic(mat_11: np.ndarray, mat_4: np.ndarray) -> np.ndarray:
        out = mat_11.copy()
        out[:, seis_cols] = mat_4
        return out

    if rsa_modal_active and rsa_modal_payload is not None:
        rho_x = rsa_modal_payload["X"]["cqc_rho"]
        scale_x = float(rsa_modal_payload["X"]["scale_factor"])
        rho_z = rsa_modal_payload["Z"]["cqc_rho"]
        scale_z = float(rsa_modal_payload["Z"]["scale_factor"])
        sx_s_asd = C_asd[PRIMARY_IDX["EX+"], :] - C_asd[PRIMARY_IDX["EX-"], :]
        sz_s_asd = C_asd[PRIMARY_IDX["EZ+"], :] - C_asd[PRIMARY_IDX["EZ-"], :]
        sx_s_lrfd = C_lrfd[PRIMARY_IDX["EX+"], :] - C_lrfd[PRIMARY_IDX["EX-"], :]
        sz_s_lrfd = C_lrfd[PRIMARY_IDX["EZ+"], :] - C_lrfd[PRIMARY_IDX["EZ-"], :]
        sx_a_lrfd = np.abs(C_lrfd[PRIMARY_IDX["EX+"], :]) + np.abs(C_lrfd[PRIMARY_IDX["EX-"], :])
        sz_a_lrfd = np.abs(C_lrfd[PRIMARY_IDX["EZ+"], :]) + np.abs(C_lrfd[PRIMARY_IDX["EZ-"], :])
        sx_s_des = C_design[PRIMARY_IDX["EX+"], :] - C_design[PRIMARY_IDX["EX-"], :]
        sz_s_des = C_design[PRIMARY_IDX["EZ+"], :] - C_design[PRIMARY_IDX["EZ-"], :]
        sx_a_des = np.abs(C_design[PRIMARY_IDX["EX+"], :]) + np.abs(C_design[PRIMARY_IDX["EX-"], :])
        sz_a_des = np.abs(C_design[PRIMARY_IDX["EZ+"], :]) + np.abs(C_design[PRIMARY_IDX["EZ-"], :])

    # --- Support Reaction Envelopes (Vectorized; per-mode CQC & dual-sign e_acc) ---
    support_envelopes: list[SupportReactionEnvelope] = []
    for n in support_nodes:
        b = node_idx[n.node_id] * 6
        r_node_prim = R_glob[b : b + 6, :]  # (6, 11)
        r_node_opp = _with_opp_seismic(r_node_prim, R_glob_opp[b : b + 6, :])
        if rsa_modal_active and R_modes_x is not None and R_modes_z is not None:
            rx_cqc = cqc_combine_matrix(R_modes_x[b : b + 6, :], rho_x, scale=scale_x)
            rz_cqc = cqc_combine_matrix(R_modes_z[b : b + 6, :], rho_z, scale=scale_z)
            has_r_opp = R_modes_x_opp is not None and R_modes_z_opp is not None
            rx_cqc_o = (
                cqc_combine_matrix(R_modes_x_opp[b : b + 6, :], rho_x, scale=scale_x)
                if has_r_opp
                else rx_cqc
            )
            rz_cqc_o = (
                cqc_combine_matrix(R_modes_z_opp[b : b + 6, :], rho_z, scale=scale_z)
                if has_r_opp
                else rz_cqc
            )
            if len(asd_list) > 0:
                r_asd_base = r_node_prim[1, :] @ C_asd_ns
                r_asd_fy = r_asd_base + sx_s_asd * rx_cqc[1] + sz_s_asd * rz_cqc[1]
                r_asd_fy_o = r_asd_base + sx_s_asd * rx_cqc_o[1] + sz_s_asd * rz_cqc_o[1]
                r_asd_max_arr = np.maximum(r_asd_fy, r_asd_fy_o)
                idx_max_asd = int(np.argmax(r_asd_max_arr))
                max_asd_fy = float(r_asd_max_arr[idx_max_asd])
                min_asd_fy = float(min(np.min(r_asd_fy), np.min(r_asd_fy_o)))
                gov_asd = asd_names[idx_max_asd]
            else:
                max_asd_fy = 0.0
                min_asd_fy = 0.0
                gov_asd = ""

            if len(lrfd_list) > 0:
                r_ns_lrfd = r_node_prim @ C_lrfd_ns
                r_lrfd_pu = r_ns_lrfd[1, :] + sx_s_lrfd * rx_cqc[1] + sz_s_lrfd * rz_cqc[1]
                r_lrfd_pu_o = r_ns_lrfd[1, :] + sx_s_lrfd * rx_cqc_o[1] + sz_s_lrfd * rz_cqc_o[1]
                r_lrfd_pu_max = np.maximum(r_lrfd_pu, r_lrfd_pu_o)
                idx_max_lrfd = int(np.argmax(r_lrfd_pu_max))
                peak_pu = float(r_lrfd_pu_max[idx_max_lrfd])
                if peak_pu > 0.0:
                    max_lrfd_pu = peak_pu
                    gov_lrfd = lrfd_names[idx_max_lrfd]
                else:
                    max_lrfd_pu = 0.0
                    gov_lrfd = ""
                max_lrfd_mx = float(
                    max(
                        np.max(np.abs(r_ns_lrfd[3, :]) + sx_a_lrfd * rx_cqc[3] + sz_a_lrfd * rz_cqc[3]),
                        np.max(np.abs(r_ns_lrfd[3, :]) + sx_a_lrfd * rx_cqc_o[3] + sz_a_lrfd * rz_cqc_o[3]),
                    )
                )
                max_lrfd_mz = float(
                    max(
                        np.max(np.abs(r_ns_lrfd[5, :]) + sx_a_lrfd * rx_cqc[5] + sz_a_lrfd * rz_cqc[5]),
                        np.max(np.abs(r_ns_lrfd[5, :]) + sx_a_lrfd * rx_cqc_o[5] + sz_a_lrfd * rz_cqc_o[5]),
                    )
                )
                rx_pos = np.abs(r_ns_lrfd[0, :]) + sx_a_lrfd * rx_cqc[0] + sz_a_lrfd * rz_cqc[0]
                rz_pos = np.abs(r_ns_lrfd[2, :]) + sx_a_lrfd * rx_cqc[2] + sz_a_lrfd * rz_cqc[2]
                rx_neg = np.abs(r_ns_lrfd[0, :]) + sx_a_lrfd * rx_cqc_o[0] + sz_a_lrfd * rz_cqc_o[0]
                rz_neg = np.abs(r_ns_lrfd[2, :]) + sx_a_lrfd * rx_cqc_o[2] + sz_a_lrfd * rz_cqc_o[2]
                max_lrfd_v = float(max(np.max(np.hypot(rx_pos, rz_pos)), np.max(np.hypot(rx_neg, rz_neg))))
            else:
                max_lrfd_pu = 0.0
                max_lrfd_mx = 0.0
                max_lrfd_mz = 0.0
                max_lrfd_v = 0.0
                gov_lrfd = ""
        else:
            if len(asd_list) > 0:
                r_asd_fy = np.maximum(r_node_prim[1, :] @ C_asd, r_node_opp[1, :] @ C_asd)
                r_asd_fy_min = np.minimum(r_node_prim[1, :] @ C_asd, r_node_opp[1, :] @ C_asd)
                idx_max_asd = int(np.argmax(r_asd_fy))
                max_asd_fy = float(r_asd_fy[idx_max_asd])
                min_asd_fy = float(np.min(r_asd_fy_min))
                gov_asd = asd_names[idx_max_asd]
            else:
                max_asd_fy = 0.0
                min_asd_fy = 0.0
                gov_asd = ""

            if len(lrfd_list) > 0:
                r_lrfd_all = r_node_prim @ C_lrfd  # (6, n_lrfd)
                r_lrfd_opp = r_node_opp @ C_lrfd
                r_lrfd_pu = np.maximum(r_lrfd_all[1, :], r_lrfd_opp[1, :])
                idx_max_lrfd = int(np.argmax(r_lrfd_pu))
                peak_pu = float(r_lrfd_pu[idx_max_lrfd])
                if peak_pu > 0.0:
                    max_lrfd_pu = peak_pu
                    gov_lrfd = lrfd_names[idx_max_lrfd]
                else:
                    max_lrfd_pu = 0.0
                    gov_lrfd = ""
                max_lrfd_mx = float(max(np.max(np.abs(r_lrfd_all[3, :])), np.max(np.abs(r_lrfd_opp[3, :]))))
                max_lrfd_mz = float(max(np.max(np.abs(r_lrfd_all[5, :])), np.max(np.abs(r_lrfd_opp[5, :]))))
                max_lrfd_v = float(
                    max(
                        np.max(np.hypot(r_lrfd_all[0, :], r_lrfd_all[2, :])),
                        np.max(np.hypot(r_lrfd_opp[0, :], r_lrfd_opp[2, :])),
                    )
                )
            else:
                max_lrfd_pu = 0.0
                max_lrfd_mx = 0.0
                max_lrfd_mz = 0.0
                max_lrfd_v = 0.0
                gov_lrfd = ""

        support_envelopes.append(
            SupportReactionEnvelope(
                node_id=n.node_id,
                grid_ref=n.grid_ref,
                floor_level=n.floor_level,
                max_asd_fy_kn=round(max_asd_fy, 2),
                min_asd_fy_kn=round(min_asd_fy, 2),
                max_lrfd_pu_kn=round(max_lrfd_pu, 2),
                max_lrfd_mux_knm=round(max_lrfd_mx, 2),
                max_lrfd_muz_knm=round(max_lrfd_mz, 2),
                max_lrfd_v_kn=round(max_lrfd_v, 2),
                governing_asd_combo=gov_asd,
                governing_lrfd_combo=gov_lrfd,
            )
        )

    # --- Member Force Envelopes (LRFD; exact analytical beam extrema, dual-sign e_acc & RSA CQC) ---
    beam_envelopes: dict[int, BeamForceEnvelope] = {}
    column_envelopes: dict[int, ColumnForceEnvelope] = {}
    s_frac = np.arange(1, 20, dtype=float) / 20.0
    sag_load_keys = ("DL", "LL", "LR", "WX+", "WX-", "WZ+", "WZ-")

    def _rsa_column_arrays(fc_ns: np.ndarray, f_mx: np.ndarray, f_mz: np.ndarray):
        pu_cqc_x = float(cqc_combine_matrix(0.5 * (f_mx[0, :] - f_mx[6, :]), rho_x, scale=scale_x))
        pu_cqc_z = float(cqc_combine_matrix(0.5 * (f_mz[0, :] - f_mz[6, :]), rho_z, scale=scale_z))
        pu_a = 0.5 * (fc_ns[0, :] - fc_ns[6, :]) + sx_s_des * pu_cqc_x + sz_s_des * pu_cqc_z
        mx_i_x = float(cqc_combine_matrix(f_mx[5, :], rho_x, scale=scale_x))
        mx_j_x = float(cqc_combine_matrix(f_mx[11, :], rho_x, scale=scale_x))
        mx_i_z = float(cqc_combine_matrix(f_mz[5, :], rho_z, scale=scale_z))
        mx_j_z = float(cqc_combine_matrix(f_mz[11, :], rho_z, scale=scale_z))
        mux_a = np.maximum(
            np.abs(fc_ns[5, :]) + sx_a_des * mx_i_x + sz_a_des * mx_i_z,
            np.abs(fc_ns[11, :]) + sx_a_des * mx_j_x + sz_a_des * mx_j_z,
        )
        my_i_x = float(cqc_combine_matrix(f_mx[4, :], rho_x, scale=scale_x))
        my_j_x = float(cqc_combine_matrix(f_mx[10, :], rho_x, scale=scale_x))
        my_i_z = float(cqc_combine_matrix(f_mz[4, :], rho_z, scale=scale_z))
        my_j_z = float(cqc_combine_matrix(f_mz[10, :], rho_z, scale=scale_z))
        muy_a = np.maximum(
            np.abs(fc_ns[4, :]) + sx_a_des * my_i_x + sz_a_des * my_i_z,
            np.abs(fc_ns[10, :]) + sx_a_des * my_j_x + sz_a_des * my_j_z,
        )
        v_i_x = float(cqc_combine_matrix(np.hypot(f_mx[1, :], f_mx[2, :]), rho_x, scale=scale_x))
        v_j_x = float(cqc_combine_matrix(np.hypot(f_mx[7, :], f_mx[8, :]), rho_x, scale=scale_x))
        v_i_z = float(cqc_combine_matrix(np.hypot(f_mz[1, :], f_mz[2, :]), rho_z, scale=scale_z))
        v_j_z = float(cqc_combine_matrix(np.hypot(f_mz[7, :], f_mz[8, :]), rho_z, scale=scale_z))
        vu_a = np.maximum(
            np.hypot(fc_ns[1, :], fc_ns[2, :]) + sx_a_des * v_i_x + sz_a_des * v_i_z,
            np.hypot(fc_ns[7, :], fc_ns[8, :]) + sx_a_des * v_j_x + sz_a_des * v_j_z,
        )
        return pu_a, mux_a, muy_a, vu_a

    def _rsa_beam_arrays(ec_len: float, wy_segs_map, fb_ns: np.ndarray, f_mx: np.ndarray, f_mz: np.ndarray):
        m_i_x = float(cqc_combine_matrix(f_mx[5, :], rho_x, scale=scale_x))
        m_j_x = float(cqc_combine_matrix(f_mx[11, :], rho_x, scale=scale_x))
        m_i_z = float(cqc_combine_matrix(f_mz[5, :], rho_z, scale=scale_z))
        m_j_z = float(cqc_combine_matrix(f_mz[11, :], rho_z, scale=scale_z))
        mu_s = np.abs(fb_ns[5, :]) + sx_a_des * m_i_x + sz_a_des * m_i_z
        mu_e = np.abs(fb_ns[11, :]) + sx_a_des * m_j_x + sz_a_des * m_j_z

        v_i_x = float(cqc_combine_matrix(f_mx[1, :], rho_x, scale=scale_x))
        v_j_x = float(cqc_combine_matrix(f_mx[7, :], rho_x, scale=scale_x))
        v_i_z = float(cqc_combine_matrix(f_mz[1, :], rho_z, scale=scale_z))
        v_j_z = float(cqc_combine_matrix(f_mz[7, :], rho_z, scale=scale_z))
        vu_end = np.maximum(
            np.abs(fb_ns[1, :]) + sx_a_des * v_i_x + sz_a_des * v_i_z,
            np.abs(fb_ns[7, :]) + sx_a_des * v_j_x + sz_a_des * v_j_z,
        )
        ax_f, vx_f = -f_mx[5, :], f_mx[1, :]
        az_f, vz_f = -f_mz[5, :], f_mz[1, :]
        rsa_quad_x = (
            float(ax_f @ rho_x @ ax_f),
            float(2.0 * (ax_f @ rho_x @ vx_f)),
            float(vx_f @ rho_x @ vx_f),
            scale_x,
        )
        rsa_quad_z = (
            float(az_f @ rho_z @ az_f),
            float(2.0 * (az_f @ rho_z @ vz_f)),
            float(vz_f @ rho_z @ vz_f),
            scale_z,
        )
        mu_pos, vu_exact_ns = _compute_beam_exact_extrema(
            ec_len,
            wy_segs_map,
            fb_ns,
            C_design_ns,
            sag_load_keys,
            n_prim,
            PRIMARY_IDX,
            rsa_quad_x=rsa_quad_x,
            rsa_quad_z=rsa_quad_z,
            sx_abs=sx_a_des,
            sz_abs=sz_a_des,
        )
        vu_out = np.maximum(vu_exact_ns + sx_a_des * v_i_x + sz_a_des * v_i_z, vu_end)
        return mu_s, mu_e, mu_pos, vu_out

    for ec in elem_cache:
        m: AnalyticalMember = ec["member"]
        f_prim = member_prim_forces[m.member_id]  # (12, 11)
        f_prim_opp = _with_opp_seismic(f_prim, member_opp_forces[m.member_id])
        if m.member_type == "column":
            env = ColumnForceEnvelope(member_id=m.member_id, pu_min_kn=1e18)
            if n_design > 0:
                if rsa_modal_active and m.member_id in member_modal_forces:
                    f_mx, f_mz = member_modal_forces[m.member_id]
                    fc_ns = f_prim @ C_design_ns
                    pu_arr, mux_arr, muy_arr, vu_arr = _rsa_column_arrays(fc_ns, f_mx, f_mz)
                    if m.member_id in member_modal_forces_opp:
                        f_mx_o, f_mz_o = member_modal_forces_opp[m.member_id]
                        pu_opp, mux_opp, muy_opp, vu_opp = _rsa_column_arrays(fc_ns, f_mx_o, f_mz_o)
                    else:
                        pu_opp, mux_opp, muy_opp, vu_opp = pu_arr, mux_arr, muy_arr, vu_arr
                else:
                    fc_all = f_prim @ C_design  # (12, n_design)
                    pu_arr = 0.5 * (fc_all[0, :] - fc_all[6, :])
                    mux_arr = np.maximum(np.abs(fc_all[5, :]), np.abs(fc_all[11, :]))
                    muy_arr = np.maximum(np.abs(fc_all[4, :]), np.abs(fc_all[10, :]))
                    vu_arr = np.maximum(
                        np.hypot(fc_all[1, :], fc_all[2, :]),
                        np.hypot(fc_all[7, :], fc_all[8, :]),
                    )
                    fc_opp = f_prim_opp @ C_design
                    pu_opp = 0.5 * (fc_opp[0, :] - fc_opp[6, :])
                    mux_opp = np.maximum(np.abs(fc_opp[5, :]), np.abs(fc_opp[11, :]))
                    muy_opp = np.maximum(np.abs(fc_opp[4, :]), np.abs(fc_opp[10, :]))
                    vu_opp = np.maximum(
                        np.hypot(fc_opp[1, :], fc_opp[2, :]),
                        np.hypot(fc_opp[7, :], fc_opp[8, :]),
                    )
                score_pos = np.abs(pu_arr) * 0.05 + mux_arr + muy_arr
                score_opp = np.abs(pu_opp) * 0.05 + mux_opp + muy_opp
                use_opp = score_opp > score_pos
                pu_d = np.where(use_opp, pu_opp, pu_arr)
                mux_d = np.where(use_opp, mux_opp, mux_arr)
                muy_d = np.where(use_opp, muy_opp, muy_arr)
                vu_d = np.where(use_opp, vu_opp, vu_arr)
                score_arr = np.maximum(score_pos, score_opp)
                pu_list = np.round(pu_d, 3).tolist()
                mux_list = np.round(mux_d, 3).tolist()
                muy_list = np.round(muy_d, 3).tolist()
                vu_list = np.round(vu_d, 3).tolist()
                env.demands = [
                    ColumnComboDemand(
                        combo_name=design_names[j],
                        pu_kn=pu_list[j],
                        mux_knm=mux_list[j],
                        muy_knm=muy_list[j],
                        vu_kn=vu_list[j],
                    )
                    for j in range(n_design)
                ]
                env.pu_max_kn = max(0.0, float(np.max(pu_arr)), float(np.max(pu_opp)))
                env.pu_min_kn = float(min(np.min(pu_arr), np.min(pu_opp)))
                env.mux_max_knm = max(0.0, float(np.max(mux_arr)), float(np.max(mux_opp)))
                env.muy_max_knm = max(0.0, float(np.max(muy_arr)), float(np.max(muy_opp)))
                env.vu_max_kn = max(0.0, float(np.max(vu_arr)), float(np.max(vu_opp)))
                best_idx = int(np.argmax(score_arr))
                if float(score_arr[best_idx]) > -1.0:
                    env.governing_combo = design_names[best_idx]
            if env.pu_min_kn > 1e17:
                env.pu_min_kn = 0.0
            column_envelopes[m.member_id] = env
        else:
            env_b = BeamForceEnvelope(member_id=m.member_id)
            if n_design > 0:
                wy_segs = ec["wy_segs"]
                if rsa_modal_active and m.member_id in member_modal_forces:
                    f_mx, f_mz = member_modal_forces[m.member_id]
                    fb_ns = f_prim @ C_design_ns
                    mu_start_arr, mu_end_arr, mu_pos_arr, vu_arr = _rsa_beam_arrays(
                        ec["length"], wy_segs, fb_ns, f_mx, f_mz
                    )
                    if m.member_id in member_modal_forces_opp:
                        f_mx_o, f_mz_o = member_modal_forces_opp[m.member_id]
                        ms_o, me_o, mp_o, vu_o = _rsa_beam_arrays(
                            ec["length"], wy_segs, fb_ns, f_mx_o, f_mz_o
                        )
                        mu_start_arr = np.maximum(mu_start_arr, ms_o)
                        mu_end_arr = np.maximum(mu_end_arr, me_o)
                        mu_pos_arr = np.maximum(mu_pos_arr, mp_o)
                        vu_arr = np.maximum(vu_arr, vu_o)
                else:
                    fb_all = f_prim @ C_design  # (12, n_design)
                    fb_opp = f_prim_opp @ C_design
                    mp_p, vu_p = _compute_beam_exact_extrema(
                        ec["length"], wy_segs, fb_all, C_design, sag_load_keys, n_prim, PRIMARY_IDX
                    )
                    mp_o, vu_o = _compute_beam_exact_extrema(
                        ec["length"], wy_segs, fb_opp, C_design, sag_load_keys, n_prim, PRIMARY_IDX
                    )
                    mu_start_arr = np.maximum(np.abs(fb_all[5, :]), np.abs(fb_opp[5, :]))
                    mu_end_arr = np.maximum(np.abs(fb_all[11, :]), np.abs(fb_opp[11, :]))
                    mu_pos_arr = np.maximum(mp_p, mp_o)
                    vu_arr = np.maximum(vu_p, vu_o)

                env_b.mu_neg_start_knm = max(0.0, float(np.max(mu_start_arr)))
                env_b.mu_neg_end_knm = max(0.0, float(np.max(mu_end_arr)))
                env_b.mu_pos_mid_knm = max(0.0, float(np.max(mu_pos_arr)))
                env_b.vu_max_kn = max(0.0, float(np.max(vu_arr)))
                peak_arr = np.maximum(mu_start_arr, np.maximum(mu_end_arr, mu_pos_arr))
                best_idx = int(np.argmax(peak_arr))
                if float(peak_arr[best_idx]) > -1.0:
                    env_b.governing_combo = design_names[best_idx]

            beam_envelopes[m.member_id] = env_b

    return AnalysisResults(
        seismic_displacements_mm=seismic_disps,
        case_displacements_mm=case_disps,
        support_reactions=support_envelopes,
        beam_envelopes=beam_envelopes,
        column_envelopes=column_envelopes,
        primary_vertical_reactions_kn=prim_vert_rxn,
        primary_vertical_applied_kn={k: round(v, 3) for k, v in applied_vert.items()},
        response_spectrum_summary=rsa_summary,
        torsional_ax_by_floor=torsional_ax_by_floor,
        solver_stability_status=solver_stability_status,
        solver_diagnostics=solver_diagnostics,
    )


def compute_lateral_story_displacements(
    project: ProjectState,
    story_forces: list[tuple[str, float, float, float]],
    include_shear_deformation: bool = True,
) -> dict[str, tuple[float, float]]:
    """
    Fast elastic 3D frame lateral solve for NSCP Sec. 208.5.2.2 Method B (Rayleigh period).
    story_forces = [(floor_level, elevation_m, fx_kn, fz_kn), ...]
    Returns {floor_level: (avg_dx_m, avg_dz_m)} in meters.
    """
    model = project.structural_model
    sizing = project.member_sizing
    if not model.nodes or not model.members or not sizing.sections or not sizing.member_assignments:
        return {}

    nodes = sorted(model.nodes, key=lambda n: n.node_id)
    members = sorted(model.members, key=lambda m: m.member_id)
    node_by_id = {n.node_id: n for n in nodes}
    node_idx = {n.node_id: i for i, n in enumerate(nodes)}
    sec_by_id = {s.section_id: s for s in sizing.sections}
    asgn_by_mid = {a.member_id: a for a in sizing.member_assignments}

    # Guarantee manually added beams/members always have a valid section before DSM assembly
    ensure_all_members_sized(project)
    sec_by_id = {s.section_id: s for s in sizing.sections}
    asgn_by_mid = {a.member_id: a for a in sizing.member_assignments}

    mat = sizing.material
    e_mod = mat.ec_kn_m2
    g_mod = e_mod / (2.0 * (1.0 + mat.poisson))
    use_cracked = sizing.options.include_cracked_modifiers

    n_dof = len(nodes) * 6
    if _HAS_SCIPY:
        lat_rows: list[np.ndarray] = []
        lat_cols: list[np.ndarray] = []
        lat_vals: list[np.ndarray] = []
    else:
        K_glob = np.zeros((n_dof, n_dof), dtype=float)
    F_lat = np.zeros((n_dof, 2), dtype=float)  # col 0 = X, col 1 = Z
    zero_fe = np.zeros((12, 1), dtype=float)

    node_inc_lat: dict[int, int] = {}
    node_rel_lat: dict[int, int] = {}
    for m in members:
        na = node_by_id.get(m.start_node)
        nb = node_by_id.get(m.end_node)
        asgn = asgn_by_mid.get(m.member_id)
        sec = sec_by_id.get(asgn.section_id) if asgn else None
        if na is None or nb is None or sec is None:
            continue
        node_inc_lat[m.start_node] = node_inc_lat.get(m.start_node, 0) + 1
        node_inc_lat[m.end_node] = node_inc_lat.get(m.end_node, 0) + 1
        if asgn.release_start_moment:
            node_rel_lat[m.start_node] = node_rel_lat.get(m.start_node, 0) + 1
        if asgn.release_end_moment:
            node_rel_lat[m.end_node] = node_rel_lat.get(m.end_node, 0) + 1
        b_m = sec.width_mm / 1000.0
        h_m = sec.depth_mm / 1000.0
        sec_shape = str(getattr(sec, "shape", "rectangular")).lower()
        if sec_shape == "circular":
            d_m = 0.5 * (b_m + h_m)
            area = math.pi * (d_m ** 2) / 4.0
            i_gross = math.pi * (d_m ** 4) / 64.0
            iz = i_gross * (sec.cracked_iz if use_cracked else 1.0)
            iy = i_gross * (sec.cracked_iy if use_cracked else 1.0)
            j_val = (math.pi * (d_m ** 4) / 32.0) * (sec.cracked_ix if use_cracked else 1.0)
        else:
            area = b_m * h_m
            iz = (b_m * (h_m ** 3) / 12.0) * (sec.cracked_iz if use_cracked else 1.0)
            iy = (h_m * (b_m ** 3) / 12.0) * (sec.cracked_iy if use_cracked else 1.0)
            j_val = _torsional_j(b_m, h_m) * (sec.cracked_ix if use_cracked else 1.0)
        a_sy, a_sz = _shear_areas_m2(b_m, h_m, sec_shape)
        r3, L = _rotation_matrix_3x3(na, nb, asgn.beta_angle_deg)
        T = _transform_12x12(r3)
        k_loc = _local_stiffness_12x12(
            e_mod,
            g_mod,
            area,
            j_val,
            iy,
            iz,
            L,
            a_sy_m2=a_sy,
            a_sz_m2=a_sz,
            include_shear_deformation=include_shear_deformation,
        )
        if asgn.release_start_moment or asgn.release_end_moment:
            k_eff, *_ = _condense_releases(
                k_loc, zero_fe, asgn.release_start_moment, asgn.release_end_moment
            )
        else:
            k_eff = k_loc
        k_g_lat = T.T @ k_eff @ T
        ia = node_idx[m.start_node] * 6
        ib = node_idx[m.end_node] * 6
        if _HAS_SCIPY:
            d_arr = np.asarray(list(range(ia, ia + 6)) + list(range(ib, ib + 6)), dtype=np.int32)
            lat_rows.append(np.repeat(d_arr, 12))
            lat_cols.append(np.tile(d_arr, 12))
            lat_vals.append(k_g_lat.ravel())
        else:
            K_glob[ia : ia + 6, ia : ia + 6] += k_g_lat[:6, :6]
            K_glob[ia : ia + 6, ib : ib + 6] += k_g_lat[:6, 6:]
            K_glob[ib : ib + 6, ia : ia + 6] += k_g_lat[6:, :6]
            K_glob[ib : ib + 6, ib : ib + 6] += k_g_lat[6:, 6:]

    story_targets: dict[str, list[AnalyticalNode]] = {}
    for lvl_id, elev_m, fx_kn, fz_kn in story_forces:
        lvl_nodes = [
            n for n in nodes
            if not n.floor_level.startswith("FTG_") and abs(n.y_m - elev_m) <= 0.15
        ]
        free_lvl = [n for n in lvl_nodes if not n.is_support and n.support_type == "NONE"]
        targets = free_lvl if free_lvl else lvl_nodes
        story_targets[lvl_id] = targets
        if not targets:
            continue
        for n in targets:
            b = node_idx[n.node_id] * 6
            F_lat[b + 0, 0] += fx_kn / len(targets)
            F_lat[b + 2, 1] += fz_kn / len(targets)

    restrained: set[int] = set()
    for n in nodes:
        if n.is_support and n.support_type != "NONE":
            b = node_idx[n.node_id] * 6
            if n.support_type == "FIXED":
                restrained.update(range(b, b + 6))
            elif n.support_type == "PINNED":
                restrained.update([b, b + 1, b + 2])
    if not restrained:
        return {}

    free_dofs = [i for i in range(n_dof) if i not in restrained]
    if _HAS_SCIPY:
        if lat_rows:
            K_glob = scipy_sp.csc_matrix(
                (
                    np.concatenate(lat_vals),
                    (np.concatenate(lat_rows), np.concatenate(lat_cols)),
                ),
                shape=(n_dof, n_dof),
            )
        else:
            K_glob = scipy_sp.csc_matrix((n_dof, n_dof), dtype=float)
        K_ff = K_glob[free_dofs, :][:, free_dofs].tocsc()
        diag = K_ff.diagonal()
    else:
        K_ff = K_glob[np.ix_(free_dofs, free_dofs)]
        diag = np.diag(K_ff)
    max_diag = float(np.max(np.abs(diag))) if len(diag) else 1.0
    eps = max(1e-6, max_diag * 1e-12)
    active_idx = np.flatnonzero(np.abs(diag) >= eps)
    free_pos = {dof: idx for idx, dof in enumerate(free_dofs)}
    active_pos = {int(f_i): idx for idx, f_i in enumerate(active_idx)}
    rot_stab_lat: list[int] = []
    for n in nodes:
        if n.is_support and n.support_type != "NONE":
            continue
        inc = node_inc_lat.get(n.node_id, 0)
        if inc > 0 and node_rel_lat.get(n.node_id, 0) == inc:
            b = node_idx[n.node_id] * 6
            for off in (3, 4, 5):
                fp = free_pos.get(b + off)
                if fp is not None and fp in active_pos:
                    rot_stab_lat.append(active_pos[fp])

    U_f = _solve_k_system(K_ff, F_lat[free_dofs, :], active_idx, max_diag, rot_stab_lat)

    U_glob = np.zeros((n_dof, 2), dtype=float)
    U_glob[free_dofs, :] = U_f

    out: dict[str, tuple[float, float]] = {}
    for lvl_id, targets in story_targets.items():
        if not targets:
            out[lvl_id] = (0.0, 0.0)
            continue
        out[lvl_id] = (
            sum(abs(float(U_glob[node_idx[n.node_id] * 6 + 0, 0])) for n in targets) / len(targets),
            sum(abs(float(U_glob[node_idx[n.node_id] * 6 + 2, 1])) for n in targets) / len(targets),
        )
    return out
