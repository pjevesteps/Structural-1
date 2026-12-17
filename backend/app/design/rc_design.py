import csv
from datetime import datetime, timezone
import io
import math
import re

from ..models import (
    AnalysisDesignState,
    BarCalloutSpec,
    BarGroupSpec,
    BeamDesignResult,
    ColumnDesignResult,
    DesignCheckIssue,
    DesignParameters,
    FootingDesignResult,
    MemberOverrideRequest,
    ProjectState,
    SmrfJointCheckResult,
    StoryDriftResult,
    SupportReactionEnvelope,
)
from ..reports.bom_engine import parse_bar_callout, parse_spacing_callout
from ..sizing.engine import ensure_all_members_sized
from .anl_parser import parse_staad_anl
from .bar_callouts import (
    bar_area_mm2,
    bar_callout_summary,
    beam_min_clear_spacing_mm,
    build_bar_callout_spec,
    column_min_clear_spacing_mm,
    layout_beam_bar_rows,
    layout_column_perimeter_bars,
    parse_bar_groups,
)
from .foundation_suite import (
    compute_footing_coverage_ratio,
    compute_net_bearing_kpa,
    design_combined_footings,
    design_mat_foundation,
)
from .retaining_wall import design_retaining_wall
from .secondary_elements import design_roof_truss, design_slabs, design_stair
from .smrf_joints import evaluate_smrf_joints
from .solver import AnalysisResults, BeamForceEnvelope, ColumnForceEnvelope, solve_frame_dsm


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _bar_area_mm2(dia_mm: float) -> float:
    return math.pi * (dia_mm ** 2) / 4.0


BEAM_BAR_LADDER: tuple[int, ...] = (12, 16, 20, 25, 28, 32)
COL_BAR_LADDER: tuple[int, ...] = (16, 20, 25, 28, 32)
STIRRUP_BAR_LADDER: tuple[int, ...] = (10, 12, 16)


def _active_bar_ladder(min_dia_mm: int, ladder: tuple[int, ...]) -> tuple[int, ...]:
    """Return strictly non-decreasing bar diameters >= user-selected minimum `min_dia_mm`."""
    m = int(min_dia_mm)
    return tuple(sorted({m} | {int(d) for d in ladder if int(d) >= m}))


def _beta1(fc_mpa: float) -> float:
    return max(0.65, min(0.85, 0.85 - 0.05 * max(0.0, fc_mpa - 28.0) / 7.0))


def compute_story_drifts(
    project: ProjectState,
    results: AnalysisResults,
) -> list[StoryDriftResult]:
    """
    NSCP 2015 Section 208.6.4 story drift & Table 208-9 soft-story irregularity check.
      - Uses signed displacements paired along physical vertical column lines:
        Delta_{i,j} = |u_{i,j} - u_{i-1,j}| before checking Delta_max > 1.2 * Delta_avg
      - delta_m = 0.7 * R * delta_s (Eq. 208-21)
      - allowable = 0.025 * h (T < 0.7 s) else 0.020 * h
    """
    model = project.structural_model
    lg = project.load_generation
    seis = lg.seismic
    seis_sum = lg.seismic_summary

    from ..loads.engine import resolve_seismic_base_elevation

    levels = sorted(project.levels, key=lambda lv: lv.elevation_m)
    if len(levels) < 2:
        return []
    base_elev = resolve_seismic_base_elevation(levels)
    elevated = [lv for lv in levels if lv.elevation_m > base_elev + 1e-4]

    period_t = seis_sum.period_t_sec if seis_sum is not None else 0.5
    drift_limit_factor = 0.025 if period_t < 0.7 else 0.020

    shear_by_lvl: dict[str, tuple[float, float]] = {}
    if seis_sum is not None:
        for st in seis_sum.stories:
            shear_by_lvl[st.floor_level] = (st.cumulative_shear_x_kn, st.cumulative_shear_z_kn)

    disp_x_map = results.seismic_displacements_mm.get("EX+", {})
    disp_z_map = results.seismic_displacements_mm.get("EZ+", {})

    node_by_id = {n.node_id: n for n in model.nodes}
    # Map upper column node_id -> direct lower column node_id for vertical drift pairing
    column_below: dict[int, int] = {}
    for m in model.members:
        if m.member_type != "column":
            continue
        na = node_by_id.get(m.start_node)
        nb = node_by_id.get(m.end_node)
        if na is None or nb is None:
            continue
        if na.y_m > nb.y_m + 1e-4:
            column_below[na.node_id] = nb.node_id
        elif nb.y_m > na.y_m + 1e-4:
            column_below[nb.node_id] = na.node_id

    def _find_prev_line_node(curr_node, prev_nodes: list, prev_by_id: dict):
        cur_id = curr_node.node_id
        seen: set[int] = set()
        probe = cur_id
        while probe in column_below and probe not in seen:
            seen.add(probe)
            below_id = column_below[probe]
            if below_id in prev_by_id:
                return prev_by_id[below_id]
            probe = below_id
        best_pn = None
        best_dist = 0.15
        for pn in prev_nodes:
            dist = math.hypot(curr_node.x_m - pn.x_m, curr_node.z_m - pn.z_m)
            if dist <= best_dist:
                best_dist = dist
                best_pn = pn
        return best_pn

    base_nodes = [
        n
        for n in model.nodes
        if not n.floor_level.startswith("FTG_") and abs(n.y_m - base_elev) <= 0.15
    ]
    base_sx = [disp_x_map[n.node_id][0] for n in base_nodes if n.node_id in disp_x_map]
    base_sz = [disp_z_map[n.node_id][2] for n in base_nodes if n.node_id in disp_z_map]

    raw_rows: list[dict] = []
    prev_elev = base_elev
    prev_nodes = base_nodes
    prev_avg_sx = (sum(base_sx) / len(base_sx)) if base_sx else 0.0
    prev_avg_sz = (sum(base_sz) / len(base_sz)) if base_sz else 0.0

    for lv in elevated:
        h_m = max(lv.elevation_m - prev_elev, 0.1)
        lvl_nodes = [
            n
            for n in model.nodes
            if not n.floor_level.startswith("FTG_") and abs(n.y_m - lv.elevation_m) <= 0.15
        ]
        free_nodes = [n for n in lvl_nodes if not n.is_support and n.support_type == "NONE"]
        use_nodes = free_nodes if free_nodes else lvl_nodes

        prev_by_id = {pn.node_id: pn for pn in prev_nodes}
        signed_x_vals: list[float] = []
        signed_z_vals: list[float] = []
        paired_dx: list[tuple[float, float]] = []  # (|u_i - u_{i-1}|, |u_i|)
        paired_dz: list[tuple[float, float]] = []

        for cn in use_nodes:
            pn = _find_prev_line_node(cn, prev_nodes, prev_by_id)
            if cn.node_id in disp_x_map:
                ux_c = float(disp_x_map[cn.node_id][0])
                signed_x_vals.append(ux_c)
                if pn is not None and pn.node_id in disp_x_map:
                    ux_p = float(disp_x_map[pn.node_id][0])
                    paired_dx.append((abs(ux_c - ux_p), abs(ux_c)))
            if cn.node_id in disp_z_map:
                uz_c = float(disp_z_map[cn.node_id][2])
                signed_z_vals.append(uz_c)
                if pn is not None and pn.node_id in disp_z_map:
                    uz_p = float(disp_z_map[pn.node_id][2])
                    paired_dz.append((abs(uz_c - uz_p), abs(uz_c)))

        if not paired_dx and signed_x_vals:
            paired_dx = [(abs(ux - prev_avg_sx), abs(ux)) for ux in signed_x_vals]
        if not paired_dz and signed_z_vals:
            paired_dz = [(abs(uz - prev_avg_sz), abs(uz)) for uz in signed_z_vals]

        avg_sx = (sum(signed_x_vals) / len(signed_x_vals)) if signed_x_vals else prev_avg_sx
        avg_sz = (sum(signed_z_vals) / len(signed_z_vals)) if signed_z_vals else prev_avg_sz

        if paired_dx:
            ds_x_list = [d for d, _ in paired_dx]
            avg_ds_x = sum(ds_x_list) / len(ds_x_list)
            idx_max_x = max(range(len(paired_dx)), key=lambda i: paired_dx[i][0])
            max_ds_x, disp_at_max_x = paired_dx[idx_max_x]
            if len(ds_x_list) >= 4 and avg_ds_x > 1e-6 and max_ds_x > 1.20 * avg_ds_x:
                ds_x = max_ds_x
                gov_dx = disp_at_max_x
            else:
                ds_x = avg_ds_x
                gov_dx = abs(avg_sx)
        else:
            ds_x = 0.0
            gov_dx = abs(avg_sx)

        if paired_dz:
            ds_z_list = [d for d, _ in paired_dz]
            avg_ds_z = sum(ds_z_list) / len(ds_z_list)
            idx_max_z = max(range(len(paired_dz)), key=lambda i: paired_dz[i][0])
            max_ds_z, disp_at_max_z = paired_dz[idx_max_z]
            if len(ds_z_list) >= 4 and avg_ds_z > 1e-6 and max_ds_z > 1.20 * avg_ds_z:
                ds_z = max_ds_z
                gov_dz = disp_at_max_z
            else:
                ds_z = avg_ds_z
                gov_dz = abs(avg_sz)
        else:
            ds_z = 0.0
            gov_dz = abs(avg_sz)

        dm_x = 0.7 * seis.r_factor_x * ds_x
        dm_z = 0.7 * seis.r_factor_z * ds_z
        allow_mm = drift_limit_factor * h_m * 1000.0
        ratio_x = dm_x / allow_mm if allow_mm > 1e-6 else 0.0
        ratio_z = dm_z / allow_mm if allow_mm > 1e-6 else 0.0

        vx_kn, vz_kn = shear_by_lvl.get(lv.id, (0.0, 0.0))
        kx = (vx_kn / (ds_x / 1000.0)) if ds_x > 1e-4 else 0.0
        kz = (vz_kn / (ds_z / 1000.0)) if ds_z > 1e-4 else 0.0

        raw_rows.append(
            {
                "floor_level": lv.id,
                "elevation_m": round(lv.elevation_m, 3),
                "story_height_m": round(h_m, 3),
                "elastic_disp_x_mm": round(gov_dx, 3),
                "elastic_disp_z_mm": round(gov_dz, 3),
                "delta_s_x_mm": round(ds_x, 3),
                "delta_s_z_mm": round(ds_z, 3),
                "delta_m_x_mm": round(dm_x, 3),
                "delta_m_z_mm": round(dm_z, 3),
                "allowable_drift_mm": round(allow_mm, 2),
                "drift_ratio_x": round(ratio_x, 4),
                "drift_ratio_z": round(ratio_z, 4),
                "stiffness_x_kn_m": round(kx, 1),
                "stiffness_z_kn_m": round(kz, 1),
                "soft_story_flag": False,
                "status": "PASS" if max(ratio_x, ratio_z) <= 1.0 else "FAIL",
            }
        )
        prev_elev = lv.elevation_m
        prev_nodes = use_nodes if use_nodes else prev_nodes
        prev_avg_sx = avg_sx
        prev_avg_sz = avg_sz

    # Soft-story irregularity check (NSCP 2015 Table 208-9)
    n_st = len(raw_rows)
    for i in range(n_st - 1):
        soft = False
        for key in ("stiffness_x_kn_m", "stiffness_z_kn_m"):
            ki = raw_rows[i][key]
            k_above = raw_rows[i + 1][key]
            if ki > 0 and k_above > 0 and ki < 0.70 * k_above:
                soft = True
            above_3 = [raw_rows[j][key] for j in range(i + 1, min(n_st, i + 4)) if raw_rows[j][key] > 0]
            if ki > 0 and len(above_3) >= 2:
                avg3 = sum(above_3) / len(above_3)
                if ki < 0.80 * avg3:
                    soft = True
        raw_rows[i]["soft_story_flag"] = soft

    return [StoryDriftResult(**r) for r in raw_rows]


def split_beam_bar_layers(
    n_bars: int,
    b_mm: float,
    bar_dia_mm: float,
    clear_cover_mm: float = 40.0,
    stirrup_dia_mm: float = 10.0,
    max_agg_mm: float = 19.0,
) -> list[int]:
    """
    Split longitudinal beam bars into horizontal layers per NSCP 2015 Sec. 425.2.1 & 425.2.2
    (ACI 318-14 Sec. 25.2.1 & 25.2.2):
      s_h,min = max(25 mm, d_b, 4/3 * d_agg)
      b_inner = b - 2 * (clear_cover + stirrup_dia)
      max_per_row = max(2, floor((b_inner + s_h,min) / (d_b + s_h,min)))
    Avoids a lone 1-bar inner layer by balancing to at least 2 symmetric bars in the inner row
    (e.g. 7-16mm in a 350mm beam -> [5, 2]).
    """
    n = max(0, int(n_bars))
    if n == 0:
        return []
    s_min = max(25.0, float(bar_dia_mm), (4.0 / 3.0) * float(max_agg_mm))
    avail_w = max(float(b_mm) - 2.0 * (float(clear_cover_mm) + float(stirrup_dia_mm)), float(bar_dia_mm) * 2.0)
    max_per_row = max(2, int(math.floor((avail_w + s_min) / max(float(bar_dia_mm) + s_min, 1.0))))
    if n <= max_per_row:
        return [n]

    rows: list[int] = []
    rem = n
    while rem > 0:
        take = min(rem, max_per_row)
        rows.append(take)
        rem -= take
    if len(rows) >= 2 and rows[-1] == 1 and rows[-2] >= 3:
        rows[-2] -= 1
        rows[-1] += 1
    return rows


def _eval_beam_candidate(
    mu_knm: float,
    b_mm: float,
    h_mm: float,
    fc: float,
    fy: float,
    beta1: float,
    groups: list[BarGroupSpec],
    clear_cover_mm: float,
    stirrup_dia_mm: int,
) -> tuple[float, float, BarCalloutSpec, bool, bool]:
    """
    Evaluate a uniform or mixed beam bar group against NSCP 2015 flexure & Sec. 425.2 spacing.

    Returns (as_req_mm2, dcr, spec, fits_nscp, over_reinforced).
    """
    rows, min_s_clr, req_s_min, fits_nscp = layout_beam_bar_rows(
        groups,
        b_mm,
        clear_cover_mm=clear_cover_mm,
        stirrup_dia_mm=float(stirrup_dia_mm),
    )
    max_d = max((g.diameter_mm for g in groups), default=16)
    s_vert = max(25.0, float(max_d))

    # Exact area-weighted centroid depth from extreme compression face
    y_from_face = float(clear_cover_mm) + float(stirrup_dia_mm)
    row_ys: list[float] = []
    for r_idx, row in enumerate(rows):
        row_max_d = float(max(row)) if row else float(max_d)
        if r_idx == 0:
            y_cur = y_from_face + 0.5 * row_max_d
        else:
            prev_max_d = float(max(rows[r_idx - 1])) if rows[r_idx - 1] else float(max_d)
            y_cur = row_ys[-1] + 0.5 * prev_max_d + s_vert + 0.5 * row_max_d
        row_ys.append(y_cur)

    total_area = sum(g.count * bar_area_mm2(g.diameter_mm) for g in groups)
    if rows and row_ys and total_area > 1e-6:
        y_bar = sum(
            y_r * sum(bar_area_mm2(d) for d in r) for y_r, r in zip(row_ys, rows)
        ) / total_area
    else:
        y_bar = y_from_face + 0.5 * float(max_d)

    d_eff = max(50.0, float(h_mm) - y_bar)
    # Guard against inner layers encroaching into compression zone on shallow beams
    if len(rows) >= 2 and row_ys:
        top_of_inner_steel = row_ys[-1] + 0.5 * float(max(rows[-1]))
        if top_of_inner_steel > 0.42 * float(h_mm):
            fits_nscp = False

    rho_min = max(0.25 * math.sqrt(fc) / fy, 1.4 / fy)
    as_min = rho_min * b_mm * d_eff

    c_max = 0.375 * d_eff
    a_max = beta1 * c_max
    as_max = (0.85 * fc * b_mm * a_max) / fy
    phi_mn_max_knm = 0.90 * as_max * fy * max(d_eff - 0.5 * a_max, 10.0) / 1e6

    mu = max(0.0, float(mu_knm))
    rn = (mu * 1e6) / max(0.90 * b_mm * (d_eff ** 2), 1.0)
    disc = 1.0 - (2.0 * rn) / (0.85 * fc)

    if disc <= 0.0 or mu > phi_mn_max_knm:
        as_req = max(as_max, as_min)
        over_reinforced = True
        dcr = mu / max(phi_mn_max_knm, 1e-6)
    else:
        rho_req = (0.85 * fc / fy) * (1.0 - math.sqrt(disc))
        as_req = max(rho_req * b_mm * d_eff, as_min)
        over_reinforced = total_area > as_max + 1e-6
        a_prov = (total_area * fy) / max(0.85 * fc * b_mm, 1.0)
        phi_mn_prov = min(
            phi_mn_max_knm,
            0.90 * total_area * fy * max(d_eff - 0.5 * a_prov, 10.0) / 1e6,
        )
        dcr = mu / max(phi_mn_prov, 1e-6)

    layer_counts = [len(r) for r in rows] if rows else [sum(g.count for g in groups)]
    spec = build_bar_callout_spec(
        groups,
        clear_spacing_mm=max(0.0, min_s_clr),
        min_clear_spacing_mm=req_s_min,
        layers=layer_counts,
    )
    return as_req, dcr, spec, fits_nscp, over_reinforced


def _design_beam_flexure_zone(
    mu_knm: float,
    b_mm: float,
    h_mm: float,
    fc: float,
    fy: float,
    beta1: float,
    bar_dia_mm: int,
    clear_cover_mm: float,
    stirrup_dia_mm: int,
) -> tuple[float, BarCalloutSpec, float, bool, bool]:
    """
    Design one beam flexure zone respecting `bar_dia_mm` as minimum bar diameter.
    Prioritizes rebar upgrades (including mixed corner-upgraded bars within NSCP 2015
    Sec. 425.2 spacing and <= 2 layers) before flagging section growth.

    Returns (as_req_mm2, spec, dcr, two_layers_needed, spacing_ok).
    """
    ladder = _active_bar_ladder(bar_dia_mm, BEAM_BAR_LADDER)
    best_fallback: tuple[tuple[int, float, float], float, BarCalloutSpec, float, bool] | None = None

    for idx, d_lo in enumerate(ladder):
        d_hi = ladder[idx + 1] if (idx + 1) < len(ladder) else None

        # Tier 1: Single-row uniform bars at d_lo
        for n in range(2, 13):
            grps = [BarGroupSpec(count=n, diameter_mm=d_lo, role="main")]
            as_req, dcr, spec, fits, over_r = _eval_beam_candidate(
                mu_knm, b_mm, h_mm, fc, fy, beta1, grps, clear_cover_mm, stirrup_dia_mm
            )
            rank = (0 if fits else 2, max(dcr, 1.0) - 1.0, spec.total_area_mm2)
            if best_fallback is None or rank < best_fallback[0]:
                best_fallback = (rank, as_req, spec, dcr, fits)
            if fits and len(spec.layers) == 1 and not over_r and spec.total_area_mm2 >= as_req - 1e-6 and dcr <= 1.0:
                return round(as_req, 1), spec, round(dcr, 3), False, True
            if not fits and len(spec.layers) > 1:
                break

        # Tier 2: Single-row mixed corner-upgraded bars (2-d_hi corner + k-d_lo inner)
        if d_hi is not None:
            mixed_1r_pass: list[tuple[float, float, BarCalloutSpec, float]] = []
            for k in range(1, 11):
                grps = [
                    BarGroupSpec(count=2, diameter_mm=d_hi, role="corner"),
                    BarGroupSpec(count=k, diameter_mm=d_lo, role="inner"),
                ]
                as_req, dcr, spec, fits, over_r = _eval_beam_candidate(
                    mu_knm, b_mm, h_mm, fc, fy, beta1, grps, clear_cover_mm, stirrup_dia_mm
                )
                rank = (0 if fits else 2, max(dcr, 1.0) - 1.0, spec.total_area_mm2)
                if best_fallback is None or rank < best_fallback[0]:
                    best_fallback = (rank, as_req, spec, dcr, fits)
                if fits and len(spec.layers) == 1 and not over_r and spec.total_area_mm2 >= as_req - 1e-6 and dcr <= 1.0:
                    mixed_1r_pass.append((spec.total_area_mm2, as_req, spec, dcr))
                    break
                if len(spec.layers) > 1:
                    break
            if mixed_1r_pass:
                _, as_req, spec, dcr = min(mixed_1r_pass, key=lambda x: x[0])
                return round(as_req, 1), spec, round(dcr, 3), False, True

        # Tier 3: Two-row uniform bars at d_lo
        for n in range(3, 19):
            grps = [BarGroupSpec(count=n, diameter_mm=d_lo, role="main")]
            as_req, dcr, spec, fits, over_r = _eval_beam_candidate(
                mu_knm, b_mm, h_mm, fc, fy, beta1, grps, clear_cover_mm, stirrup_dia_mm
            )
            rank = (0 if fits else 2, max(dcr, 1.0) - 1.0, spec.total_area_mm2)
            if best_fallback is None or rank < best_fallback[0]:
                best_fallback = (rank, as_req, spec, dcr, fits)
            if fits and len(spec.layers) <= 2 and not over_r and spec.total_area_mm2 >= as_req - 1e-6 and dcr <= 1.0:
                return round(as_req, 1), spec, round(dcr, 3), len(spec.layers) >= 2, True
            if len(spec.layers) > 2:
                break

        # Tier 4: Two-row mixed corner-upgraded bars (2 or 4 corner d_hi + k inner d_lo)
        if d_hi is not None:
            mixed_2r_pass: list[tuple[float, float, BarCalloutSpec, float]] = []
            for n_c in (2, 4):
                for k in range(1, 15):
                    grps = [
                        BarGroupSpec(count=n_c, diameter_mm=d_hi, role="corner"),
                        BarGroupSpec(count=k, diameter_mm=d_lo, role="inner"),
                    ]
                    as_req, dcr, spec, fits, over_r = _eval_beam_candidate(
                        mu_knm, b_mm, h_mm, fc, fy, beta1, grps, clear_cover_mm, stirrup_dia_mm
                    )
                    rank = (0 if fits else 2, max(dcr, 1.0) - 1.0, spec.total_area_mm2)
                    if best_fallback is None or rank < best_fallback[0]:
                        best_fallback = (rank, as_req, spec, dcr, fits)
                    if fits and len(spec.layers) <= 2 and not over_r and spec.total_area_mm2 >= as_req - 1e-6 and dcr <= 1.0:
                        mixed_2r_pass.append((spec.total_area_mm2, as_req, spec, dcr))
                        break
                    if len(spec.layers) > 2:
                        break
            if mixed_2r_pass:
                _, as_req, spec, dcr = min(mixed_2r_pass, key=lambda x: x[0])
                return round(as_req, 1), spec, round(dcr, 3), len(spec.layers) >= 2, True

    assert best_fallback is not None
    _, as_req, spec, dcr, fits = best_fallback
    return round(as_req, 1), spec, round(dcr, 3), len(spec.layers) >= 2, fits


def _is_smrf_required(project: ProjectState) -> bool:
    """NSCP 2015 Seismic Zone 4 requires Special Moment Frame (SMRF) detailing; Zone 2 uses IMRF."""
    seis = getattr(getattr(project, "load_generation", None), "seismic", None)
    zone = int(getattr(seis, "zone", 4) or 4)
    return zone >= 4


_SEISMIC_COMBO_RE = re.compile(r"(?<![A-Z])E[XZ](?:[+-])?(?![A-Z])")


def _is_seismic_combo_name(combo_name: str | None) -> bool:
    up = (combo_name or "").upper()
    return bool(_SEISMIC_COMBO_RE.search(up))


def design_beams(
    project: ProjectState,
    results: AnalysisResults,
    params: DesignParameters,
) -> list[BeamDesignResult]:
    """Design all beam/tie/trimmer members per NSCP 2015 / ACI 318 flexure & shear."""
    ensure_all_members_sized(project)
    model = project.structural_model
    sizing = project.member_sizing
    mat = sizing.material
    fc = mat.fc_mpa
    fy = mat.fy_main_mpa
    fyt = mat.fy_tie_mpa
    b1 = _beta1(fc)
    is_smrf = _is_smrf_required(project)

    sec_by_id = {s.section_id: s for s in sizing.sections}
    asgn_by_mid = {a.member_id: a for a in sizing.member_assignments}
    db = params.main_bar_dia_beam_mm
    ds_min = params.stirrup_tie_dia_mm

    out: list[BeamDesignResult] = []
    for m in sorted(model.members, key=lambda x: x.member_id):
        if m.member_type == "column":
            continue
        asgn = asgn_by_mid.get(m.member_id)
        sec = sec_by_id.get(asgn.section_id) if asgn else None
        if sec is None:
            continue
        env = results.beam_envelopes.get(m.member_id, BeamForceEnvelope(member_id=m.member_id))

        b_mm = sec.width_mm
        h_mm = sec.depth_mm

        notes: list[str] = []
        as_ts, spec_ts, dcr_ts, lay_ts, ok_sp_ts = _design_beam_flexure_zone(
            env.mu_neg_start_knm, b_mm, h_mm, fc, fy, b1, db, params.clear_cover_beam_mm, ds_min
        )
        as_bm, spec_bm, dcr_bm, lay_bm, ok_sp_bm = _design_beam_flexure_zone(
            env.mu_pos_mid_knm, b_mm, h_mm, fc, fy, b1, db, params.clear_cover_beam_mm, ds_min
        )
        as_te, spec_te, dcr_te, lay_te, ok_sp_te = _design_beam_flexure_zone(
            env.mu_neg_end_knm, b_mm, h_mm, fc, fy, b1, db, params.clear_cover_beam_mm, ds_min
        )
        bars_ts = spec_ts.callout
        bars_bm = spec_bm.callout
        bars_te = spec_te.callout
        flex_dcr = max(dcr_ts, dcr_bm, dcr_te)
        spacing_ok = ok_sp_ts and ok_sp_bm and ok_sp_te

        stepped_desc: list[str] = []
        for sp in (spec_ts, spec_bm, spec_te):
            if sp.max_dia_mm > db:
                lbl = sp.callout if sp.is_mixed else f"{sp.max_dia_mm}mm"
                if lbl not in stepped_desc:
                    stepped_desc.append(lbl)
        if stepped_desc:
            notes.append(
                f"Auto-stepped beam bar diameter from {db}mm min to {', '.join(stepped_desc)} within NSCP 2015 clear-spacing limits"
            )
        if lay_ts or lay_bm or lay_te:
            notes.append("2 bar layers needed for clear spacing")
        if not spacing_ok:
            notes.append(
                "NSCP 2015 Sec. 425.2 clear-spacing / 2-layer congestion limit exceeded; widen beam or deepen section"
            )
        if flex_dcr > 1.0:
            notes.append("Flexural demand exceeds tension-controlled section capacity; increase depth/width")

        # Shear design (step stirrup diameter up along ladder before failing concrete web if Vs <= Vs_max)
        min_long_db = min(spec_ts.min_dia_mm, spec_bm.min_dia_mm, spec_te.min_dia_mm)
        max_long_db = max(spec_ts.max_dia_mm, spec_bm.max_dia_mm, spec_te.max_dia_mm)
        is_pinned_secondary = bool(
            asgn is not None and asgn.release_start_moment and asgn.release_end_moment
        )
        apply_smrf_zero_vc = bool(
            is_smrf and not is_pinned_secondary and _is_seismic_combo_name(env.governing_combo)
        )
        ds = ds_min
        s_sup = 100
        s_mid = 150
        shear_dcr = 0.0
        vs_req_kn = 0.0
        vs_max_kn = 0.0
        s_str = 100.0
        for ds_try in _active_bar_ladder(ds_min, STIRRUP_BAR_LADDER):
            av_try = 2.0 * bar_area_mm2(ds_try)
            d_mm = max(50.0, h_mm - params.clear_cover_beam_mm - ds_try - 0.5 * max_long_db)
            vc_kn = (
                0.0
                if apply_smrf_zero_vc
                else (0.17 * math.sqrt(fc) * b_mm * d_mm / 1000.0)
            )
            phi_vc = 0.75 * vc_kn
            vs_max_kn = 0.66 * math.sqrt(fc) * b_mm * d_mm / 1000.0
            phi_vn_max = 0.75 * (vc_kn + vs_max_kn)
            vs_req_kn = max(0.0, (env.vu_max_kn / 0.75) - vc_kn)

            s_code_max = (
                min(d_mm / 4.0, 6.0 * min_long_db, 150.0)
                if is_smrf
                else min(d_mm / 4.0, 8.0 * min_long_db, 24.0 * ds_try, 300.0)
            )
            s_mid_max = min(d_mm / 2.0, 200.0) if is_smrf else min(d_mm / 2.0, 300.0)
            s_str = (av_try * fyt * d_mm) / (vs_req_kn * 1000.0) if vs_req_kn > 1e-4 else s_code_max
            s_sup_try = max(50, int(math.floor(min(s_code_max, s_str) / 25.0) * 25))
            s_mid_try = max(75, int(math.floor(s_mid_max / 25.0) * 25))

            phi_vs_prov = 0.75 * (av_try * fyt * d_mm / s_sup_try) / 1000.0
            phi_vn_prov = min(phi_vn_max, phi_vc + phi_vs_prov)
            shear_dcr_try = max(
                env.vu_max_kn / max(phi_vn_max, 1e-6),
                env.vu_max_kn / max(phi_vn_prov, 1e-6),
            )
            ds = ds_try
            s_sup = s_sup_try
            s_mid = s_mid_try
            shear_dcr = shear_dcr_try
            if shear_dcr <= 1.0 or vs_req_kn > vs_max_kn:
                break
        if apply_smrf_zero_vc:
            notes.append("NSCP Sec. 418.6.5.2 SMRF seismic shear: Vc = 0 applied")
        if ds > ds_min:
            notes.append(f"Auto-stepped beam stirrup diameter {ds_min}mm -> {ds}mm for shear capacity")
        if vs_req_kn > vs_max_kn:
            notes.append("Shear exceeds ACI/NSCP 0.66*sqrt(fc)*b*d concrete crushing limit")
        elif s_str < 50.0:
            notes.append("Required stirrup spacing < 50mm; increase section or stirrup diameter")

        # NSCP 2015 Table 409.3.1.1 minimum depth (slenderness / deflection guard)
        span_div = (
            8.0
            if m.member_type == "cantilever_beam"
            else (
                16.0
                if (asgn is not None and asgn.release_start_moment and asgn.release_end_moment)
                else 21.0
            )
        )
        min_h_mm = (m.length_m * 1000.0) / span_div
        under_min_depth = m.length_m > 0.5 and h_mm < min_h_mm - 1e-3
        severely_slender = m.length_m > 0.5 and h_mm < 0.70 * min_h_mm - 1e-3
        if under_min_depth:
            notes.append(
                f"Deflection (NSCP Table 409.3.1.1): h={h_mm:.0f}mm < min {min_h_mm:.0f}mm "
                f"(L/{span_div:g}); deepen section or verify long-term deflection"
            )

        gov_dcr = round(max(flex_dcr, shear_dcr), 3)
        out.append(
            BeamDesignResult(
                member_id=m.member_id,
                section_id=sec.section_id,
                floor_level=m.floor_level,
                width_mm=b_mm,
                depth_mm=h_mm,
                length_m=round(m.length_m, 3),
                mu_neg_start_knm=round(env.mu_neg_start_knm, 2),
                mu_pos_mid_knm=round(env.mu_pos_mid_knm, 2),
                mu_neg_end_knm=round(env.mu_neg_end_knm, 2),
                vu_max_kn=round(env.vu_max_kn, 2),
                governing_combo=env.governing_combo or "LRFD",
                as_req_top_start_mm2=as_ts,
                as_req_bot_mid_mm2=as_bm,
                as_req_top_end_mm2=as_te,
                bars_top_start=bars_ts,
                bars_bot_mid=bars_bm,
                bars_top_end=bars_te,
                bars_top_start_spec=spec_ts,
                bars_bot_mid_spec=spec_bm,
                bars_top_end_spec=spec_te,
                stirrups_support=f"{ds}mm @ {s_sup}mm o.c.",
                stirrups_midspan=f"{ds}mm @ {s_mid}mm o.c.",
                flexure_dcr=round(flex_dcr, 3),
                shear_dcr=round(shear_dcr, 3),
                governing_dcr=gov_dcr,
                status="FAIL" if (gov_dcr > 1.0 or severely_slender or not spacing_ok) else "PASS",
                notes=notes,
            )
        )
    return out


def _column_pm_envelope_points(
    b_mm: float,
    h_mm: float,
    ast_mm2: float,
    fc: float,
    fy: float,
    beta1: float,
    cover_mm: float,
    tie_dia_mm: int,
    bar_dia_mm: int,
) -> tuple[float, float, float, float, float]:
    """Precompute 4-point tied-column P-M envelope constants (phi_pn_max, phi_pt, phi_pb, phi_mb, phi_m0)."""
    ag = b_mm * h_mm
    d_eff = max(50.0, h_mm - cover_mm - tie_dia_mm - 0.5 * bar_dia_mm)
    d_prime = h_mm - d_eff

    p0_kn = (0.85 * fc * (ag - ast_mm2) + fy * ast_mm2) / 1000.0
    phi_pn_max = 0.80 * 0.65 * p0_kn
    phi_pt = -0.90 * ast_mm2 * fy / 1000.0

    # Balanced point
    ey = fy / 200000.0
    cb = (0.003 / (0.003 + ey)) * d_eff
    ab = min(h_mm, beta1 * cb)
    cc_kn = 0.85 * fc * b_mm * ab / 1000.0
    as_face = 0.5 * ast_mm2
    eps_s_prime = 0.003 * max(0.0, cb - d_prime) / max(cb, 1.0)
    fs_prime = min(fy, 200000.0 * eps_s_prime)
    cs_kn = as_face * (fs_prime - 0.85 * fc) / 1000.0
    ts_kn = as_face * fy / 1000.0
    pn_b = cc_kn + cs_kn - ts_kn
    mn_b_knm = (
        cc_kn * (0.5 * h_mm - 0.5 * ab)
        + cs_kn * (0.5 * h_mm - d_prime)
        + ts_kn * (d_eff - 0.5 * h_mm)
    ) / 1000.0
    phi_pb = 0.65 * pn_b
    phi_mb = max(0.65 * mn_b_knm, 1.0)

    # Pure bending (Pu = 0, phi = 0.90)
    a0 = (as_face * fy) / (0.85 * fc * b_mm)
    mn_0_knm = as_face * fy * max(d_eff - 0.5 * a0, 0.5 * (d_eff - d_prime)) / 1e6
    phi_m0 = max(0.90 * mn_0_knm, 1.0)
    return phi_pn_max, phi_pt, phi_pb, phi_mb, phi_m0


def _eval_pm_moment_at_pu(
    pu_kn: float,
    env_pts: tuple[float, float, float, float, float],
) -> float:
    """Piecewise linear interpolation along precomputed (P, M) envelope points."""
    phi_pn_max, phi_pt, phi_pb, phi_mb, phi_m0 = env_pts
    if pu_kn >= phi_pn_max:
        phi_m = 0.05 * phi_mb
    elif pu_kn >= phi_pb:
        t = (phi_pn_max - pu_kn) / max(phi_pn_max - phi_pb, 1.0)
        phi_m = (0.10 * phi_mb) + t * (0.90 * phi_mb)
    elif pu_kn >= 0.0:
        t = pu_kn / max(phi_pb, 1.0)
        phi_m = phi_m0 + t * (phi_mb - phi_m0)
    elif pu_kn >= phi_pt:
        t = (pu_kn - phi_pt) / max(0.0 - phi_pt, 1.0)
        phi_m = t * phi_m0
    else:
        phi_m = 0.01
    return max(phi_m, 0.5)


def _uniaxial_column_moment_capacity(
    pu_kn: float,
    b_mm: float,
    h_mm: float,
    ast_mm2: float,
    fc: float,
    fy: float,
    beta1: float,
    cover_mm: float,
    tie_dia_mm: int,
    bar_dia_mm: int,
) -> tuple[float, float, float]:
    """
    Compute (phi_pn_max_kn, phi_pt_kn, phi_mn_at_pu_knm) along a principal axis
    using the 4-point tied-column P-M interaction envelope.
    """
    env_pts = _column_pm_envelope_points(
        b_mm, h_mm, ast_mm2, fc, fy, beta1, cover_mm, tie_dia_mm, bar_dia_mm
    )
    return env_pts[0], env_pts[1], _eval_pm_moment_at_pu(pu_kn, env_pts)


def _column_pm_dcr(
    env: ColumnForceEnvelope,
    b_mm: float,
    h_mm: float,
    ast_mm2: float,
    fc: float,
    fy: float,
    beta1: float,
    params: DesignParameters,
) -> tuple[float, str]:
    """Evaluate worst biaxial P-M interaction DCR across all LRFD combo demands."""
    demands = env.demands
    if not demands:
        return 0.0, env.governing_combo or "LRFD"

    env_x = _column_pm_envelope_points(
        b_mm,
        h_mm,
        ast_mm2,
        fc,
        fy,
        beta1,
        params.clear_cover_column_mm,
        params.stirrup_tie_dia_mm,
        params.main_bar_dia_col_mm,
    )
    env_y = _column_pm_envelope_points(
        h_mm,
        b_mm,
        ast_mm2,
        fc,
        fy,
        beta1,
        params.clear_cover_column_mm,
        params.stirrup_tie_dia_mm,
        params.main_bar_dia_col_mm,
    )
    phi_pn_max, phi_pt = env_x[0], env_x[1]

    worst_dcr = 0.0
    worst_combo = env.governing_combo or demands[0].combo_name
    for dem in demands:
        if dem.pu_kn > phi_pn_max:
            dcr = dem.pu_kn / max(phi_pn_max, 1e-6)
        elif dem.pu_kn < phi_pt:
            dcr = abs(dem.pu_kn / min(phi_pt, -1e-6))
        else:
            phi_mnx = _eval_pm_moment_at_pu(dem.pu_kn, env_x)
            phi_mny = _eval_pm_moment_at_pu(dem.pu_kn, env_y)
            rx = abs(dem.mux_knm) / max(phi_mnx, 1e-6)
            ry = abs(dem.muy_knm) / max(phi_mny, 1e-6)
            biaxial = ((rx ** 1.5) + (ry ** 1.5)) ** (1.0 / 1.5)
            axial = max(0.0, dem.pu_kn / max(phi_pn_max, 1e-6))
            dcr = max(biaxial, axial)

        if dcr > worst_dcr:
            worst_dcr = dcr
            worst_combo = dem.combo_name

    return round(worst_dcr, 3), worst_combo


def is_col_rotated_90(beta_deg: float) -> bool:
    """Return True when column beta_angle_deg swaps local y/z relative to beta=0."""
    return abs((float(beta_deg) % 180.0) - 90.0) < 45.0


def column_global_dims_mm(
    width_mm: float,
    depth_mm: float,
    beta_deg: float,
) -> tuple[float, float]:
    """
    Return (dim_x_mm, dim_z_mm) in global (X, Z) plan axes matching solver.py/staad.py:
      - beta=0: depth_mm (YD, local y) along Global X; width_mm (ZD, local z) along Global Z.
      - beta=90: depth_mm along Global Z; width_mm along Global X.
    """
    if is_col_rotated_90(beta_deg):
        return float(width_mm), float(depth_mm)
    return float(depth_mm), float(width_mm)


def auto_orient_rectangular_columns(
    project: ProjectState,
    results: AnalysisResults,
    respect_locked: bool = True,
    deadband_ratio: float = 1.05,
) -> list[str]:
    """
    Orient unlocked rectangular columns (width_mm != depth_mm) so their longer
    section dimension aligns along the stack's dominant global bending moment / lateral
    demand axis, updating MemberPropertyAssignment.beta_angle_deg cleanly.
    """
    model = project.structural_model
    sizing = project.member_sizing
    node_by_id = {n.node_id: n for n in model.nodes}
    sec_by_id = {s.section_id: s for s in sizing.sections}
    asgn_by_mid = {a.member_id: a for a in sizing.member_assignments}

    stacks: dict[tuple[float, float], list[tuple[int, object, object]]] = {}
    for m in model.members:
        if m.member_type != "column":
            continue
        asgn = asgn_by_mid.get(m.member_id)
        sec = sec_by_id.get(asgn.section_id) if asgn else None
        if asgn is None or sec is None:
            continue
        if respect_locked and asgn.manual_override:
            continue
        if abs(sec.depth_mm - sec.width_mm) <= 1e-3:
            continue
        na = node_by_id.get(m.start_node)
        nb = node_by_id.get(m.end_node)
        if na is None or nb is None:
            continue
        key = (round(0.5 * (na.x_m + nb.x_m), 2), round(0.5 * (na.z_m + nb.z_m), 2))
        stacks.setdefault(key, []).append((m.member_id, asgn, sec))

    if not stacks:
        return []

    # Fallback global lateral demand when column moments are near zero (e.g. pure gravity)
    lg = project.load_generation
    seis_sum = lg.seismic_summary
    wind_sum = lg.wind_summary
    lat_x = max((abs(s.fx_kn) for s in seis_sum.stories), default=0.0) if (seis_sum and seis_sum.stories) else 0.0
    lat_z = max((abs(s.fz_kn) for s in seis_sum.stories), default=0.0) if (seis_sum and seis_sum.stories) else 0.0
    if wind_sum is not None:
        lat_x += abs(wind_sum.base_shear_x_kn)
        lat_z += abs(wind_sum.base_shear_z_kn)
    if max(lat_x, lat_z) < 1e-3:
        disp_x = max(
            (abs(v[0]) for v in (results.seismic_displacements_mm or {}).get("EX+", {}).values()),
            default=0.0,
        )
        disp_z = max(
            (abs(v[2]) for v in (results.seismic_displacements_mm or {}).get("EZ+", {}).values()),
            default=0.0,
        )
        lat_x, lat_z = disp_x, disp_z

    notes: list[str] = []
    for stack_key, items in sorted(stacks.items()):
        stack_mx = 0.0
        stack_mz = 0.0
        for mid, asgn, _ in items:
            env = results.column_envelopes.get(mid)
            if env is None:
                continue
            rot = is_col_rotated_90(asgn.beta_angle_deg)
            mx_glob = env.muy_max_knm if rot else env.mux_max_knm
            mz_glob = env.mux_max_knm if rot else env.muy_max_knm
            stack_mx = max(stack_mx, abs(mx_glob))
            stack_mz = max(stack_mz, abs(mz_glob))

        if max(stack_mx, stack_mz) < 1e-3:
            stack_mx, stack_mz = lat_x, lat_z

        if stack_mx > stack_mz * deadband_ratio:
            dominant_axis = "X"
        elif stack_mz > stack_mx * deadband_ratio:
            dominant_axis = "Z"
        else:
            continue

        for mid, asgn, sec in items:
            if dominant_axis == "X":
                target_beta = 0.0 if sec.depth_mm > sec.width_mm else 90.0
            else:
                target_beta = 90.0 if sec.depth_mm > sec.width_mm else 0.0
            cur_beta = float(asgn.beta_angle_deg) % 180.0
            if abs(cur_beta - target_beta) > 1.0:
                old_beta = asgn.beta_angle_deg
                asgn.beta_angle_deg = target_beta
                notes.append(
                    f"Oriented rectangular column M{mid} ({sec.section_id} {sec.width_mm:.0f}x{sec.depth_mm:.0f} mm "
                    f"@ {stack_key[0]:.2f},{stack_key[1]:.2f}): beta {old_beta:.0f}° -> {target_beta:.0f}° "
                    f"along {dominant_axis}-axis (Mx={stack_mx:.1f}, Mz={stack_mz:.1f} kN·m)"
                )
    return notes


def generate_column_bar_candidates(
    b_mm: float,
    h_mm: float,
    min_dia_mm: int,
    clear_cover_mm: float = 40.0,
    tie_dia_mm: int = 10,
    max_rho: float = 0.04,
) -> list[BarCalloutSpec]:
    """
    Generate NSCP 2015 Sec. 425.2.3 spacing-valid column bar candidates in ascending ladder order:
    uniform base bars -> mixed corner-upgraded bars -> next ladder size -> ...
    Never uses bars smaller than `min_dia_mm`.
    """
    ag = max(1.0, float(b_mm) * float(h_mm))
    col_ladder = _active_bar_ladder(min_dia_mm, COL_BAR_LADDER)
    is_sq = abs(float(b_mm) - float(h_mm)) <= 0.12 * max(float(b_mm), float(h_mm), 1.0)
    counts = (4, 8, 12, 16, 20) if is_sq else (4, 6, 8, 10, 12, 14, 16, 18, 20)

    specs: list[BarCalloutSpec] = []
    seen_callouts: set[str] = set()
    for idx, d_lo in enumerate(col_ladder):
        d_hi = col_ladder[idx + 1] if (idx + 1) < len(col_ladder) else None
        for n in counts:
            # Uniform option
            grp_u = [BarGroupSpec(count=n, diameter_mm=d_lo, role="main")]
            area_u = n * bar_area_mm2(d_lo)
            rho_u = area_u / ag
            if 0.01 <= rho_u <= max_rho + 1e-6:
                _, _, _, _, s_clr, s_min, fits = layout_column_perimeter_bars(
                    grp_u, b_mm, h_mm, clear_cover_mm=clear_cover_mm, tie_dia_mm=float(tie_dia_mm)
                )
                if fits:
                    sp = build_bar_callout_spec(grp_u, clear_spacing_mm=s_clr, min_clear_spacing_mm=s_min)
                    if sp.callout not in seen_callouts:
                        seen_callouts.add(sp.callout)
                        specs.append(sp)

            # Mixed corner-upgraded option (4 corner bars @ d_hi + (n-4) side bars @ d_lo)
            if d_hi is not None and n >= 6:
                grp_m = [
                    BarGroupSpec(count=4, diameter_mm=d_hi, role="corner"),
                    BarGroupSpec(count=n - 4, diameter_mm=d_lo, role="side"),
                ]
                area_m = 4 * bar_area_mm2(d_hi) + (n - 4) * bar_area_mm2(d_lo)
                rho_m = area_m / ag
                if 0.01 <= rho_m <= max_rho + 1e-6:
                    _, _, _, _, s_clr, s_min, fits = layout_column_perimeter_bars(
                        grp_m, b_mm, h_mm, clear_cover_mm=clear_cover_mm, tie_dia_mm=float(tie_dia_mm)
                    )
                    if fits:
                        sp = build_bar_callout_spec(grp_m, clear_spacing_mm=s_clr, min_clear_spacing_mm=s_min)
                        if sp.callout not in seen_callouts:
                            seen_callouts.add(sp.callout)
                            specs.append(sp)
    return specs


def design_columns(
    project: ProjectState,
    results: AnalysisResults,
    params: DesignParameters,
) -> list[ColumnDesignResult]:
    """Design all column members for biaxial P-M interaction, NSCP 425.2.3 spacing, and SMRF/IMRF shear confinement."""
    model = project.structural_model
    sizing = project.member_sizing
    mat = sizing.material
    fc = mat.fc_mpa
    fy = mat.fy_main_mpa
    fyt = mat.fy_tie_mpa
    b1 = _beta1(fc)
    is_smrf = _is_smrf_required(project)

    sec_by_id = {s.section_id: s for s in sizing.sections}
    asgn_by_mid = {a.member_id: a for a in sizing.member_assignments}
    db = params.main_bar_dia_col_mm
    ds_min = params.stirrup_tie_dia_mm

    out: list[ColumnDesignResult] = []
    for m in sorted(model.members, key=lambda x: x.member_id):
        if m.member_type != "column":
            continue
        asgn = asgn_by_mid.get(m.member_id)
        sec = sec_by_id.get(asgn.section_id) if asgn else None
        if sec is None:
            continue
        env = results.column_envelopes.get(m.member_id, ColumnForceEnvelope(member_id=m.member_id))

        b_mm = sec.width_mm
        h_mm = sec.depth_mm
        ag = b_mm * h_mm
        notes: list[str] = []

        # Pass 1: 1% <= rho <= 4% practical lap-splice range (uniform base -> mixed corners -> higher bar sizes)
        pass1_cands = generate_column_bar_candidates(
            b_mm, h_mm, db, clear_cover_mm=params.clear_cover_column_mm, tie_dia_mm=ds_min, max_rho=0.04
        )
        # Pass 2: 4% < rho <= 6% NSCP SMRF upper cap
        all_cands_6pct = generate_column_bar_candidates(
            b_mm, h_mm, db, clear_cover_mm=params.clear_cover_column_mm, tie_dia_mm=ds_min, max_rho=0.06
        )
        seen_p1 = {c.callout for c in pass1_cands}
        pass2_cands = [c for c in all_cands_6pct if c.callout not in seen_p1]

        chosen_spec: BarCalloutSpec | None = None
        chosen_dcr = 999.0
        chosen_combo = env.governing_combo or "LRFD"
        spacing_ok = True

        for tier_cands in (pass1_cands, pass2_cands):
            found_pass = False
            for cand in tier_cands:
                params_try = params.model_copy(update={"main_bar_dia_col_mm": cand.max_dia_mm})
                dcr_try, combo_try = _column_pm_dcr(
                    env, b_mm, h_mm, cand.total_area_mm2, fc, fy, b1, params_try
                )
                if dcr_try <= 1.0:
                    chosen_spec = cand
                    chosen_dcr = dcr_try
                    chosen_combo = combo_try
                    found_pass = True
                    break
                if chosen_spec is None or dcr_try < chosen_dcr - 1e-6:
                    chosen_spec = cand
                    chosen_dcr = dcr_try
                    chosen_combo = combo_try
            if found_pass:
                break

        if chosen_spec is None:
            # No 1%-6% combo satisfies NSCP Sec. 425.2.3 spacing (e.g., ultra-small column)
            fallback_n = max(4, int(math.ceil((0.01 * ag) / bar_area_mm2(db) / 2.0) * 2))
            fallback_grp = [BarGroupSpec(count=fallback_n, diameter_mm=db, role="main")]
            _, _, _, _, s_clr, s_min, fits = layout_column_perimeter_bars(
                fallback_grp, b_mm, h_mm, clear_cover_mm=params.clear_cover_column_mm, tie_dia_mm=float(ds_min)
            )
            chosen_spec = build_bar_callout_spec(
                fallback_grp, clear_spacing_mm=s_clr, min_clear_spacing_mm=s_min
            )
            chosen_dcr, chosen_combo = _column_pm_dcr(
                env, b_mm, h_mm, chosen_spec.total_area_mm2, fc, fy, b1, params
            )
            spacing_ok = fits
            if not spacing_ok:
                notes.append(
                    f"NSCP 2015 Sec. 425.2.3 clear-spacing violation (s={s_clr:.1f}mm < {s_min:.1f}mm); enlarge column section"
                )

        assert chosen_spec is not None
        if chosen_spec.max_dia_mm > db:
            notes.append(f"Auto-stepped column bar diameter {db}mm -> {chosen_spec.callout} for capacity/ratio")

        rho_prov = round(chosen_spec.total_area_mm2 / max(ag, 1.0), 4)
        if rho_prov > 0.06:
            notes.append(f"Reinforcement ratio rho={rho_prov*100:.2f}% exceeds NSCP 6% maximum")
        elif rho_prov > 0.04:
            notes.append(f"Reinforcement ratio rho={rho_prov*100:.2f}% exceeds 4% practical lap-splice limit")
        if chosen_dcr > 1.0:
            notes.append("Biaxial P-M demand exceeds capacity at max reinforcement; increase column section")

        # Shear & SMRF/IMRF tie confinement (NSCP 418.7.5.3 / 418.7.6.2.1 vs IMRF 418.4.3.3)
        nu_n = env.pu_min_kn * 1000.0
        axial_mod = (
            (1.0 + nu_n / (14.0 * ag))
            if nu_n >= 0.0
            else max(0.0, 1.0 + nu_n / (3.5 * ag))
        )
        apply_smrf_zero_vc = bool(
            is_smrf and _is_seismic_combo_name(env.governing_combo) and nu_n < (0.05 * ag * fc)
        )
        ds = ds_min
        s_conf = 100
        s_mid = 150
        shear_dcr = 0.0
        vs_req_kn = 0.0
        vs_max_kn = 0.0
        for ds_try in _active_bar_ladder(ds_min, STIRRUP_BAR_LADDER):
            av_try = 2.0 * bar_area_mm2(ds_try)
            d_mm = max(50.0, min(b_mm, h_mm) - params.clear_cover_column_mm - ds_try - 0.5 * chosen_spec.max_dia_mm)
            vc_kn = (
                0.0
                if apply_smrf_zero_vc
                else (0.17 * axial_mod * math.sqrt(fc) * min(b_mm, h_mm) * d_mm / 1000.0)
            )
            if is_smrf:
                s_conf_lim = min(min(b_mm, h_mm) / 4.0, 6.0 * chosen_spec.min_dia_mm, 100.0)
                s_mid_lim = min(6.0 * chosen_spec.min_dia_mm, 150.0)
            else:
                s_conf_lim = min(
                    min(b_mm, h_mm) / 2.0,
                    8.0 * chosen_spec.min_dia_mm,
                    24.0 * ds_try,
                    300.0,
                )
                s_mid_lim = min(
                    16.0 * chosen_spec.min_dia_mm,
                    48.0 * ds_try,
                    min(b_mm, h_mm),
                    300.0,
                )
            s_conf_try = max(50, int(math.floor(s_conf_lim / 25.0) * 25))
            s_mid_try = max(75, int(math.floor(s_mid_lim / 25.0) * 25))
            vs_prov_kn = (av_try * fyt * d_mm / s_conf_try) / 1000.0
            vs_max_kn = 0.66 * math.sqrt(fc) * min(b_mm, h_mm) * d_mm / 1000.0
            phi_vn = 0.75 * (vc_kn + min(vs_prov_kn, vs_max_kn))
            shear_dcr_try = round(env.vu_max_kn / max(phi_vn, 1e-6), 3)
            vs_req_kn = max(0.0, (env.vu_max_kn / 0.75) - vc_kn)
            ds = ds_try
            s_conf = s_conf_try
            s_mid = s_mid_try
            shear_dcr = shear_dcr_try
            if shear_dcr <= 1.0 or vs_req_kn > vs_max_kn:
                break
        if apply_smrf_zero_vc:
            notes.append("NSCP Sec. 418.7.6.2.1 SMRF low-axial seismic shear: Vc = 0 applied")

        if ds > ds_min:
            notes.append(f"Auto-stepped column tie diameter {ds_min}mm -> {ds}mm for shear capacity")
        if shear_dcr > 1.0:
            notes.append("Column shear demand exceeds confined tie shear capacity")

        gov_dcr = round(max(chosen_dcr, shear_dcr), 3)
        status = "PASS" if (gov_dcr <= 1.0 and rho_prov <= 0.06 and spacing_ok) else "FAIL"

        out.append(
            ColumnDesignResult(
                member_id=m.member_id,
                section_id=sec.section_id,
                floor_level=m.floor_level,
                width_mm=b_mm,
                depth_mm=h_mm,
                length_m=round(m.length_m, 3),
                pu_max_kn=round(env.pu_max_kn, 2),
                pu_min_kn=round(env.pu_min_kn, 2),
                mux_max_knm=round(env.mux_max_knm, 2),
                muy_max_knm=round(env.muy_max_knm, 2),
                vu_max_kn=round(env.vu_max_kn, 2),
                governing_combo=chosen_combo,
                rho_provided=rho_prov,
                main_bars=chosen_spec.callout,
                main_bars_spec=chosen_spec,
                ties_confined=f"{ds}mm @ {s_conf}mm o.c.",
                ties_mid=f"{ds}mm @ {s_mid}mm o.c.",
                pm_dcr=chosen_dcr,
                shear_dcr=shear_dcr,
                governing_dcr=gov_dcr,
                status=status,
                notes=notes,
            )
        )
    return out


def design_footings(
    project: ProjectState,
    support_reactions: list[SupportReactionEnvelope],
    params: DesignParameters,
) -> list[FootingDesignResult]:
    """Size isolated square spread footings for bearing, one-way shear, punching shear & flexure."""
    model = project.structural_model
    sizing = project.member_sizing
    mat = sizing.material
    fc = mat.fc_mpa
    fy = mat.fy_main_mpa
    gamma_c = mat.density_kn_m3
    qa = params.soil_bearing_qa_kpa
    df = params.footing_embedment_m
    gamma_s = params.soil_unit_weight_kn_m3
    db = params.main_bar_dia_beam_mm
    ab = _bar_area_mm2(db)

    node_by_id = {n.node_id: n for n in model.nodes}
    sec_by_id = {s.section_id: s for s in sizing.sections}
    asgn_by_mid = {a.member_id: a for a in sizing.member_assignments}

    # Map support node_id -> column dimensions (cx_m, cz_m) aligned with solver.py/staad.py global (X, Z)
    col_dims_by_node: dict[int, tuple[float, float]] = {}
    for m in model.members:
        if m.member_type != "column":
            continue
        asgn = asgn_by_mid.get(m.member_id)
        sec = sec_by_id.get(asgn.section_id) if asgn else None
        if sec is None:
            continue
        beta = asgn.beta_angle_deg if asgn else 0.0
        dx_mm, dz_mm = column_global_dims_mm(sec.width_mm, sec.depth_mm, beta)
        dims = (dx_mm / 1000.0, dz_mm / 1000.0)
        col_dims_by_node.setdefault(m.start_node, dims)
        col_dims_by_node.setdefault(m.end_node, dims)

    merged_nids = {int(nid) for grp in project.merged_footing_groups for nid in grp}
    raw_footings: list[dict] = []
    for rxn in sorted(support_reactions, key=lambda r: r.node_id):
        if rxn.node_id in merged_nids:
            continue
        node = node_by_id.get(rxn.node_id)
        base_elev = node.y_m if node else 0.0
        cx_m, cz_m = col_dims_by_node.get(rxn.node_id, (0.40, 0.40))
        is_rect_col = abs(cx_m - cz_m) > 0.05

        p_serv = max(rxn.max_asd_fy_kn, 1.0)
        pu = max(rxn.max_lrfd_pu_kn, 1.4 * p_serv)

        chosen = None
        for t_mm in range(300, 1250, 50):
            q_net, overburden, qa_eff = compute_net_bearing_kpa(project, float(t_mm), params)
            a_req = p_serv / max(q_net, 5.0)
            if is_rect_col:
                half_diff = 0.5 * (cx_m - cz_m)
                s_avg = math.sqrt(a_req + (half_diff ** 2))
                b_m = max(1.0, math.ceil((s_avg + half_diff) * 10.0) / 10.0)
                l_m = max(1.0, math.ceil((s_avg - half_diff) * 10.0) / 10.0)
            else:
                b_m = max(1.0, math.ceil(math.sqrt(a_req) * 10.0) / 10.0)
                l_m = b_m
            q_actual = p_serv / (b_m * l_m) + overburden
            bearing_dcr = (p_serv / (b_m * l_m)) / max(q_net, 1e-6)

            d_mm = max(100.0, t_mm - params.clear_cover_footing_mm - db)
            d_m = d_mm / 1000.0
            qu_kpa = pu / (b_m * l_m)

            # One-way beam shear along both global X and Z faces
            cant_1w_x = max(0.0, 0.5 * (b_m - cx_m) - d_m)
            vu_1w_x = qu_kpa * l_m * cant_1w_x
            phi_vc_1w_x = 0.75 * 0.17 * math.sqrt(fc) * (l_m * 1000.0) * d_mm / 1000.0
            dcr_1w_x = vu_1w_x / max(phi_vc_1w_x, 1e-6)

            cant_1w_z = max(0.0, 0.5 * (l_m - cz_m) - d_m)
            vu_1w_z = qu_kpa * b_m * cant_1w_z
            phi_vc_1w_z = 0.75 * 0.17 * math.sqrt(fc) * (b_m * 1000.0) * d_mm / 1000.0
            dcr_1w_z = vu_1w_z / max(phi_vc_1w_z, 1e-6)

            dcr_1w = max(dcr_1w_x, dcr_1w_z)

            # Two-way punching shear at d/2 perimeter around column
            bx = cx_m + d_m
            bz = cz_m + d_m
            bo_mm = 2.0 * (bx + bz) * 1000.0
            vu_2w = max(0.0, pu - qu_kpa * bx * bz)
            phi_vc_2w = 0.75 * 0.33 * math.sqrt(fc) * bo_mm * d_mm / 1000.0
            dcr_2w = vu_2w / max(phi_vc_2w, 1e-6)

            chosen = (b_m, l_m, float(t_mm), d_mm, q_actual, bearing_dcr, dcr_1w, dcr_2w, qu_kpa)
            if dcr_1w <= 1.0 and dcr_2w <= 1.0:
                break

        assert chosen is not None
        b_m, l_m, t_mm, d_mm, q_actual, bearing_dcr, dcr_1w, dcr_2w, qu_kpa = chosen

        # Flexural reinforcement at column face along both global X and Z axes
        def _footing_axis_bars(cant_m: float, strip_w_m: float) -> str:
            mu_knm = qu_kpa * strip_w_m * (cant_m ** 2) * 0.5
            w_mm = strip_w_m * 1000.0
            rn = (mu_knm * 1e6) / max(0.90 * w_mm * (d_mm ** 2), 1.0)
            disc = max(0.01, 1.0 - (2.0 * rn) / (0.85 * fc))
            rho_flex = (0.85 * fc / fy) * (1.0 - math.sqrt(disc))
            as_min = 0.0018 * w_mm * t_mm
            as_req = max(rho_flex * w_mm * d_mm, as_min)
            n_bars = max(4, int(math.ceil(as_req / ab)))
            avail_w = max(100.0, w_mm - 2.0 * params.clear_cover_footing_mm)
            spacing = max(75, int(math.floor((avail_w / max(n_bars - 1, 1)) / 25.0) * 25))
            return f"{n_bars}-{db}mm @ {spacing}mm o.c."

        bars_x = _footing_axis_bars(max(0.0, 0.5 * (b_m - cx_m)), l_m)
        bars_z = _footing_axis_bars(max(0.0, 0.5 * (l_m - cz_m)), b_m)

        gov_dcr = round(max(bearing_dcr, dcr_1w, dcr_2w), 3)
        raw_footings.append(
            {
                "key": (round(b_m, 2), round(l_m, 2), int(t_mm)),
                "node_id": rxn.node_id,
                "grid_ref": rxn.grid_ref,
                "base_elevation_m": round(base_elev, 3),
                "p_service_kn": round(p_serv, 2),
                "pu_kn": round(pu, 2),
                "b_m": round(b_m, 2),
                "l_m": round(l_m, 2),
                "thickness_mm": t_mm,
                "q_actual_kpa": round(q_actual, 2),
                "q_allow_kpa": round(qa, 2),
                "bearing_dcr": round(bearing_dcr, 3),
                "one_way_shear_dcr": round(dcr_1w, 3),
                "punching_shear_dcr": round(dcr_2w, 3),
                "governing_dcr": gov_dcr,
                "bottom_bars_x": bars_x,
                "bottom_bars_z": bars_z,
                "status": "PASS" if gov_dcr <= 1.0 else "FAIL",
            }
        )

    # Group identical (B, L, t) footings into F1, F2, ...
    unique_keys = sorted({r["key"] for r in raw_footings})
    tag_map = {k: f"F{i}" for i, k in enumerate(unique_keys, start=1)}

    return [
        FootingDesignResult(
            footing_tag=tag_map[r["key"]],
            **{k: v for k, v in r.items() if k != "key"},
        )
        for r in raw_footings
    ]


def detect_footing_clashes(
    project: ProjectState,
    footings: list[FootingDesignResult],
) -> list[dict]:
    """Detect plan overlaps between isolated footings within |y1 - y2| <= 0.6 m."""
    node_by_id = {n.node_id: n for n in project.structural_model.nodes}
    clashes: list[dict] = []
    n_ftg = len(footings)
    for i in range(n_ftg):
        f1 = footings[i]
        n1 = node_by_id.get(f1.node_id)
        if n1 is None:
            continue
        for j in range(i + 1, n_ftg):
            f2 = footings[j]
            n2 = node_by_id.get(f2.node_id)
            if n2 is None:
                continue
            if abs(n1.y_m - n2.y_m) > 0.6:
                continue
            dx = abs(n1.x_m - n2.x_m)
            dz = abs(n1.z_m - n2.z_m)
            ox = 0.5 * (f1.b_m + f2.b_m) - dx
            oz = 0.5 * (f1.l_m + f2.l_m) - dz
            if ox > 1e-4 and oz > 1e-4:
                area = round(ox * oz, 3)
                lbl_a = f"{f1.footing_tag} (N{f1.node_id})"
                lbl_b = f"{f2.footing_tag} (N{f2.node_id})"
                clashes.append(
                    {
                        "footing_a": lbl_a,
                        "footing_b": lbl_b,
                        "node_a": f1.node_id,
                        "node_b": f2.node_id,
                        "overlap_area_m2": area,
                        "message": (
                            f"Footings {lbl_a} and {lbl_b} overlap by {area:.2f} m² in plan; "
                            "consider a combined or strap footing."
                        ),
                    }
                )
    return clashes


def override_member_design(
    project: ProjectState,
    req: MemberOverrideRequest,
) -> AnalysisDesignState:
    """
    Quickly override rebar/dimensions of a single beam, column, or footing and recompute
    only that element's capacity, DCRs, status, and (for footings) plan clash list.
    """
    ad = project.analysis_design
    if ad.generated_at is None:
        raise ValueError("Run Analysis & RC Design before overriding member reinforcement.")

    mat = project.member_sizing.material
    fc = mat.fc_mpa
    fy = mat.fy_main_mpa
    fyt = mat.fy_tie_mpa
    b1 = _beta1(fc)
    dp = ad.params
    upd = req.updates or {}

    raw_id = str(req.target_id).strip()
    num_id: int | None = None
    digits = "".join(ch for ch in raw_id if ch.isdigit())
    if digits:
        try:
            num_id = int(digits)
        except ValueError:
            num_id = None

    if req.target_type == "beam":
        target = next((b for b in ad.beam_designs if b.member_id == num_id), None)
        if target is None:
            raise ValueError(f"Beam '{req.target_id}' not found in analysis design results.")

        if "width_mm" in upd:
            target.width_mm = max(150.0, float(upd["width_mm"]))
        if "depth_mm" in upd:
            target.depth_mm = max(200.0, float(upd["depth_mm"]))
        if "bars_top_start" in upd or "top_bars_start" in upd:
            target.bars_top_start = str(upd.get("bars_top_start", upd.get("top_bars_start"))).strip()
        if "bars_bot_mid" in upd or "bot_bars_mid" in upd:
            target.bars_bot_mid = str(upd.get("bars_bot_mid", upd.get("bot_bars_mid"))).strip()
        if "bars_top_end" in upd or "top_bars_end" in upd:
            target.bars_top_end = str(upd.get("bars_top_end", upd.get("top_bars_end"))).strip()
        if "stirrups_support" in upd or "stirrups" in upd:
            target.stirrups_support = str(upd.get("stirrups_support", upd.get("stirrups"))).strip()
        if "stirrups_midspan" in upd:
            target.stirrups_midspan = str(upd["stirrups_midspan"]).strip()

        b_mm = target.width_mm
        h_mm = target.depth_mm
        ds, s_sup = parse_spacing_callout(target.stirrups_support, dp.stirrup_tie_dia_mm, 100.0)
        av = 2.0 * _bar_area_mm2(ds)

        def _zone_eval(mu_knm: float, callout: str) -> tuple[float, BarCalloutSpec, bool]:
            grps = parse_bar_groups(callout, fallback_count=2, fallback_dia=dp.main_bar_dia_beam_mm)
            _, dcr_z, sp_z, fits_z, _ = _eval_beam_candidate(
                mu_knm, b_mm, h_mm, fc, fy, b1, grps, dp.clear_cover_beam_mm, ds
            )
            return dcr_z, sp_z, fits_z

        dcr_ts, sp_ts, fits_ts = _zone_eval(target.mu_neg_start_knm, target.bars_top_start)
        dcr_bm, sp_bm, fits_bm = _zone_eval(target.mu_pos_mid_knm, target.bars_bot_mid)
        dcr_te, sp_te, fits_te = _zone_eval(target.mu_neg_end_knm, target.bars_top_end)
        target.bars_top_start_spec = sp_ts
        target.bars_bot_mid_spec = sp_bm
        target.bars_top_end_spec = sp_te
        flex_dcr = max(dcr_ts, dcr_bm, dcr_te)
        spacing_ok = fits_ts and fits_bm and fits_te
        max_long_db = max(sp_ts.max_dia_mm, sp_bm.max_dia_mm, sp_te.max_dia_mm)
        d_shear = max(50.0, h_mm - dp.clear_cover_beam_mm - ds - 0.5 * max_long_db)
        asgn_bm = next(
            (a for a in project.member_sizing.member_assignments if a.member_id == target.member_id),
            None,
        )
        is_pinned_sec = bool(
            asgn_bm is not None and asgn_bm.release_start_moment and asgn_bm.release_end_moment
        )
        zero_vc_bm = bool(
            _is_smrf_required(project)
            and not is_pinned_sec
            and _is_seismic_combo_name(target.governing_combo)
        )
        vc_kn = 0.0 if zero_vc_bm else (0.17 * math.sqrt(fc) * b_mm * d_shear / 1000.0)
        vs_max_kn = 0.66 * math.sqrt(fc) * b_mm * d_shear / 1000.0
        phi_vn_max = 0.75 * (vc_kn + vs_max_kn)
        phi_vs_prov = 0.75 * (av * fyt * d_shear / max(s_sup, 25.0)) / 1000.0
        phi_vn_prov = min(phi_vn_max, 0.75 * vc_kn + phi_vs_prov)
        shear_dcr = max(
            target.vu_max_kn / max(phi_vn_max, 1e-6),
            target.vu_max_kn / max(phi_vn_prov, 1e-6),
        )
        target.flexure_dcr = round(flex_dcr, 3)
        target.shear_dcr = round(shear_dcr, 3)
        target.governing_dcr = round(max(flex_dcr, shear_dcr), 3)
        target.status = "PASS" if (target.governing_dcr <= 1.0 and spacing_ok) else "FAIL"

    elif req.target_type == "column":
        target = next((c for c in ad.column_designs if c.member_id == num_id), None)
        if target is None:
            raise ValueError(f"Column '{req.target_id}' not found in analysis design results.")

        if "width_mm" in upd:
            target.width_mm = max(200.0, float(upd["width_mm"]))
        if "depth_mm" in upd:
            target.depth_mm = max(200.0, float(upd["depth_mm"]))
        if "main_bars" in upd:
            target.main_bars = str(upd["main_bars"]).strip()
        if "ties_confined" in upd or "ties" in upd:
            target.ties_confined = str(upd.get("ties_confined", upd.get("ties"))).strip()
        if "ties_mid" in upd:
            target.ties_mid = str(upd["ties_mid"]).strip()

        b_mm = target.width_mm
        h_mm = target.depth_mm
        ag = b_mm * h_mm
        grps = parse_bar_groups(target.main_bars, fallback_count=8, fallback_dia=dp.main_bar_dia_col_mm)
        ds, s_conf = parse_spacing_callout(target.ties_confined, dp.stirrup_tie_dia_mm, 100.0)
        _, _, _, _, s_clr, s_min, spacing_ok = layout_column_perimeter_bars(
            grps, b_mm, h_mm, clear_cover_mm=dp.clear_cover_column_mm, tie_dia_mm=float(ds)
        )
        col_spec = build_bar_callout_spec(grps, clear_spacing_mm=s_clr, min_clear_spacing_mm=s_min)
        col_spec.callout = target.main_bars
        target.main_bars_spec = col_spec
        d_bar = col_spec.max_dia_mm
        ast_mm2 = col_spec.total_area_mm2
        target.rho_provided = round(ast_mm2 / max(ag, 1.0), 4)

        worst_pm = 0.0
        for pu_val in (target.pu_max_kn, target.pu_min_kn):
            phi_pn_max, phi_pt, phi_mnx = _uniaxial_column_moment_capacity(
                pu_val, b_mm, h_mm, ast_mm2, fc, fy, b1, dp.clear_cover_column_mm, ds, d_bar
            )
            _, _, phi_mny = _uniaxial_column_moment_capacity(
                pu_val, h_mm, b_mm, ast_mm2, fc, fy, b1, dp.clear_cover_column_mm, ds, d_bar
            )
            if pu_val > phi_pn_max:
                dcr = pu_val / max(phi_pn_max, 1e-6)
            elif pu_val < phi_pt:
                dcr = abs(pu_val / min(phi_pt, -1e-6))
            else:
                rx = abs(target.mux_max_knm) / max(phi_mnx, 1e-6)
                ry = abs(target.muy_max_knm) / max(phi_mny, 1e-6)
                biaxial = ((rx ** 1.5) + (ry ** 1.5)) ** (1.0 / 1.5)
                axial = max(0.0, pu_val / max(phi_pn_max, 1e-6))
                dcr = max(biaxial, axial)
            worst_pm = max(worst_pm, dcr)

        d_mm = max(50.0, min(b_mm, h_mm) - dp.clear_cover_column_mm - ds - 0.5 * d_bar)
        nu_n = target.pu_min_kn * 1000.0
        if nu_n < 0.0:
            axial_mod = max(0.0, 1.0 + nu_n / (3.5 * ag))
        else:
            axial_mod = 1.0 + nu_n / (14.0 * ag)
        zero_vc_col = bool(
            _is_smrf_required(project)
            and _is_seismic_combo_name(target.governing_combo)
            and nu_n < (0.05 * ag * fc)
        )
        vc_kn = (
            0.0
            if zero_vc_col
            else (0.17 * axial_mod * math.sqrt(fc) * min(b_mm, h_mm) * d_mm / 1000.0)
        )
        av = 2.0 * _bar_area_mm2(ds)
        vs_prov_kn = (av * fyt * d_mm / max(s_conf, 25.0)) / 1000.0
        vs_max_kn = 0.66 * math.sqrt(fc) * min(b_mm, h_mm) * d_mm / 1000.0
        phi_vn = 0.75 * (vc_kn + min(vs_prov_kn, vs_max_kn))
        shear_dcr = target.vu_max_kn / max(phi_vn, 1e-6)

        target.pm_dcr = round(worst_pm, 3)
        target.shear_dcr = round(shear_dcr, 3)
        target.governing_dcr = round(max(target.pm_dcr, target.shear_dcr), 3)
        target.status = "PASS" if (target.governing_dcr <= 1.0 and target.rho_provided <= 0.06 and spacing_ok) else "FAIL"

    elif req.target_type == "footing":
        target = next(
            (f for f in ad.footing_designs if f.node_id == num_id or f.footing_tag == raw_id),
            None,
        )
        if target is None:
            raise ValueError(f"Footing '{req.target_id}' not found in analysis design results.")

        if "b_m" in upd:
            target.b_m = max(0.6, round(float(upd["b_m"]), 2))
        if "l_m" in upd:
            target.l_m = max(0.6, round(float(upd["l_m"]), 2))
        if "thickness_mm" in upd:
            target.thickness_mm = max(250.0, float(upd["thickness_mm"]))
        if "bottom_bars_x" in upd or "bars_x" in upd:
            target.bottom_bars_x = str(upd.get("bottom_bars_x", upd.get("bars_x"))).strip()
        if "bottom_bars_z" in upd or "bars_z" in upd:
            target.bottom_bars_z = str(upd.get("bottom_bars_z", upd.get("bars_z"))).strip()

        sec_by_id = {s.section_id: s for s in project.member_sizing.sections}
        asgn_by_mid = {a.member_id: a for a in project.member_sizing.member_assignments}
        cx_m, cz_m = 0.40, 0.40
        for m in project.structural_model.members:
            if m.member_type == "column" and (m.start_node == target.node_id or m.end_node == target.node_id):
                asgn = asgn_by_mid.get(m.member_id)
                sec = sec_by_id.get(asgn.section_id) if asgn else None
                if sec is not None:
                    dx_mm, dz_mm = column_global_dims_mm(sec.width_mm, sec.depth_mm, asgn.beta_angle_deg)
                    cx_m, cz_m = dx_mm / 1000.0, dz_mm / 1000.0
                    break

        t_m = target.thickness_mm / 1000.0
        overburden = dp.footing_embedment_m * dp.soil_unit_weight_kn_m3 + t_m * max(
            mat.density_kn_m3 - dp.soil_unit_weight_kn_m3, 0.0
        )
        area = max(target.b_m * target.l_m, 0.1)
        q_actual = target.p_service_kn / area + overburden
        bearing_dcr = q_actual / max(target.q_allow_kpa, 1e-6)

        d_mm = max(100.0, target.thickness_mm - dp.clear_cover_footing_mm - dp.main_bar_dia_beam_mm)
        d_m = d_mm / 1000.0
        qu_kpa = target.pu_kn / area
        cant_1w_x = max(0.0, 0.5 * (target.b_m - cx_m) - d_m)
        vu_1w_x = qu_kpa * target.l_m * cant_1w_x
        phi_vc_1w_x = 0.75 * 0.17 * math.sqrt(fc) * (target.l_m * 1000.0) * d_mm / 1000.0
        dcr_1w_x = vu_1w_x / max(phi_vc_1w_x, 1e-6)

        cant_1w_z = max(0.0, 0.5 * (target.l_m - cz_m) - d_m)
        vu_1w_z = qu_kpa * target.b_m * cant_1w_z
        phi_vc_1w_z = 0.75 * 0.17 * math.sqrt(fc) * (target.b_m * 1000.0) * d_mm / 1000.0
        dcr_1w_z = vu_1w_z / max(phi_vc_1w_z, 1e-6)

        dcr_1w = max(dcr_1w_x, dcr_1w_z)

        bx = cx_m + d_m
        bz = cz_m + d_m
        bo_mm = 2.0 * (bx + bz) * 1000.0
        vu_2w = max(0.0, target.pu_kn - qu_kpa * bx * bz)
        phi_vc_2w = 0.75 * 0.33 * math.sqrt(fc) * bo_mm * d_mm / 1000.0
        dcr_2w = vu_2w / max(phi_vc_2w, 1e-6)

        target.q_actual_kpa = round(q_actual, 2)
        target.bearing_dcr = round(bearing_dcr, 3)
        target.one_way_shear_dcr = round(dcr_1w, 3)
        target.punching_shear_dcr = round(dcr_2w, 3)
        target.governing_dcr = round(max(bearing_dcr, dcr_1w, dcr_2w), 3)
        target.status = "PASS" if target.governing_dcr <= 1.0 else "FAIL"
        ad.footing_clashes = detect_footing_clashes(project, ad.footing_designs)
    else:
        raise ValueError(f"Unsupported target_type: {req.target_type}")

    ad.validation_issues = _collect_design_issues(
        ad.story_drifts,
        ad.support_reactions,
        ad.beam_designs,
        ad.column_designs,
        ad.footing_designs,
        ad.smrf_joint_checks,
    )
    return ad


def _collect_design_issues(
    drifts: list[StoryDriftResult],
    reactions: list[SupportReactionEnvelope],
    beams: list[BeamDesignResult],
    columns: list[ColumnDesignResult],
    footings: list[FootingDesignResult],
    smrf_joints: list[SmrfJointCheckResult] | None = None,
    project: ProjectState | None = None,
    results: AnalysisResults | None = None,
) -> list[DesignCheckIssue]:
    issues: list[DesignCheckIssue] = []

    fail_drifts = [d for d in drifts if d.status == "FAIL"]
    if fail_drifts:
        issues.append(
            DesignCheckIssue(
                severity="error",
                code="DRIFT_LIMIT_EXCEEDED",
                message=(
                    f"{len(fail_drifts)} story level(s) exceed NSCP 2015 inelastic drift limit "
                    f"(max ratio = {max(max(d.drift_ratio_x, d.drift_ratio_z) for d in fail_drifts):.2f}). "
                    "Stiffen columns/beams in Module 04."
                ),
                entity_ids=[d.floor_level for d in fail_drifts],
            )
        )

    soft_stories = [d for d in drifts if d.soft_story_flag]
    # NSCP 2015 Table 208-10 Torsional Irregularity Check (Delta_max > 1.2 * Delta_avg)
    if project is not None and results is not None:
        disp_x_map = results.seismic_displacements_mm.get("EX+", {})
        disp_z_map = results.seismic_displacements_mm.get("EZ+", {})
        tor_floors: list[str] = []
        max_ax_val = 1.0
        for d in drifts:
            lvl_nodes = [
                n for n in project.structural_model.nodes
                if not n.floor_level.startswith("FTG_") and abs(n.y_m - d.elevation_m) <= 0.15
            ]
            if len(lvl_nodes) < 4:
                continue
            dx_vals = [abs(disp_x_map[n.node_id][0]) for n in lvl_nodes if n.node_id in disp_x_map]
            dz_vals = [abs(disp_z_map[n.node_id][2]) for n in lvl_nodes if n.node_id in disp_z_map]
            rx = (max(dx_vals) / max(sum(dx_vals) / len(dx_vals), 1e-6)) if dx_vals else 1.0
            rz = (max(dz_vals) / max(sum(dz_vals) / len(dz_vals), 1e-6)) if dz_vals else 1.0
            rmax = max(rx, rz)
            if rmax > 1.20:
                ax = min(3.0, max(1.0, (rmax / 1.20) ** 2))
                max_ax_val = max(max_ax_val, ax)
                tor_floors.append(f"{d.floor_level} (ratio={rmax:.2f}, Ax={ax:.2f})")
        if tor_floors:
            applied_ax = any(
                (v.get("ax_x", 1.0) > 1.001 or v.get("ax_z", 1.0) > 1.001)
                for v in (results.torsional_ax_by_floor or {}).values()
            )
            ax_action_note = (
                f"Accidental torsion M_ta was automatically amplified by Ax (max {max_ax_val:.2f}) inside the 3D DSM solve (NSCP Eq. 208-18)."
                if applied_ax
                else f"Amplify accidental torsion by Ax = {max_ax_val:.2f} in STAAD/ETABS (NSCP Eq. 208-18)."
            )
            issues.append(
                DesignCheckIssue(
                    severity="warning",
                    code="TORSIONAL_IRREGULARITY",
                    message=(
                        f"Torsional irregularity detected (Delta_max > 1.2*Delta_avg, NSCP Table 208-10) at "
                        f"{', '.join(tor_floors)}. {ax_action_note}"
                    ),
                    entity_ids=[f.split(" ")[0] for f in tor_floors],
                )
            )

    if soft_stories:
        sorted_dr = sorted(drifts, key=lambda x: x.elevation_m)
        dr_idx = {d.floor_level: idx for idx, d in enumerate(sorted_dr)}
        split_notes = []
        for d in soft_stories:
            i_d = dr_idx.get(d.floor_level, -1)
            if 0 <= i_d < len(sorted_dr) - 1:
                above = sorted_dr[i_d + 1]
                if above.story_height_m > 0 and above.story_height_m <= 0.65 * d.story_height_m:
                    split_notes.append(
                        f"{d.floor_level} (h={d.story_height_m:.2f}m) below short split-level/mezzanine {above.floor_level} (h={above.story_height_m:.2f}m)"
                    )
        split_suffix = (
            f" Split-level / mezzanine step detected: {'; '.join(split_notes)} — short upper columns increase K_above via 1/L^3; verify dynamic/diaphragm response."
            if split_notes
            else ""
        )
        issues.append(
            DesignCheckIssue(
                severity="warning",
                code="SOFT_STORY_IRREGULARITY",
                message=(
                    f"Soft-story stiffness irregularity flagged at {', '.join(d.floor_level for d in soft_stories)} "
                    f"(NSCP 2015 Table 208-9: Ki < 70% K_above or < 80% 3-story avg).{split_suffix}"
                ),
                entity_ids=[d.floor_level for d in soft_stories],
            )
        )

    uplift_nodes = sorted([r for r in reactions if r.min_asd_fy_kn < -1.0], key=lambda r: r.min_asd_fy_kn)
    if uplift_nodes:
        top_uplift_str = ", ".join(
            f"N{r.node_id}{' (' + r.grid_ref + ')' if r.grid_ref else ''}: {r.min_asd_fy_kn:.1f} kN"
            for r in uplift_nodes[:5]
        )
        if len(uplift_nodes) > 5:
            top_uplift_str += f" (+{len(uplift_nodes) - 5} more)"
        issues.append(
            DesignCheckIssue(
                severity="warning",
                code="SUPPORT_UPLIFT_DETECTED",
                message=(
                    f"{len(uplift_nodes)} support node(s) experience net service uplift [{top_uplift_str}]. "
                    "Provide footing top mat (min 12mm @ 200mm o.c. B.W.), hooked column tension dowels, and grade tie-beam counterweight."
                ),
                entity_ids=[f"N{r.node_id}" for r in uplift_nodes],
            )
        )

    # Surface DSM solver stability / conditioning diagnostics explicitly
    if results is not None:
        st_status = getattr(results, "solver_stability_status", "STABLE")
        st_diag = getattr(results, "solver_diagnostics", {}) or {}
        if st_status in ("MECHANISM_DETECTED", "UNSTABLE"):
            issues.append(
                DesignCheckIssue(
                    severity="error",
                    code="SOLVER_MECHANISM_DETECTED",
                    message=(
                        f"DSM solver detected structural instability ({st_status}): "
                        f"used_reg={st_diag.get('used_tikhonov_reg')}, "
                        f"pruned_translational_dofs={st_diag.get('pruned_translational_dofs', 0)}. "
                        "Inspect supports, member connectivity, and end releases before approving."
                    ),
                )
            )
        elif st_status == "ILL_CONDITIONED":
            issues.append(
                DesignCheckIssue(
                    severity="warning",
                    code="SOLVER_ILL_CONDITIONED",
                    message=(
                        f"DSM stiffness matrix is numerically ill-conditioned "
                        f"(min_pivot={st_diag.get('min_pivot')}). Verify weak-axis framing and supports."
                    ),
                )
            )

    # NSCP 2015 Sec. 208.5.3.2: Dynamic RSA modal mass participation must reach >= 90% in each axis
    if results is not None and results.response_spectrum_summary is not None:
        rsa = results.response_spectrum_summary
        if rsa.active and (
            rsa.total_mass_participation_x_pct < 90.0
            or rsa.total_mass_participation_z_pct < 90.0
        ):
            issues.append(
                DesignCheckIssue(
                    severity="error",
                    code="RSA_LOW_MODAL_MASS",
                    message=(
                        f"Dynamic RSA cumulative modal mass participation is below NSCP Sec. 208.5.3.2 "
                        f"90% threshold (X={rsa.total_mass_participation_x_pct:.1f}%, "
                        f"Z={rsa.total_mass_participation_z_pct:.1f}%). Verify floor connectivity and diaphragm supports."
                    ),
                )
            )

    fail_beams = [b for b in beams if b.status == "FAIL"]
    if fail_beams:
        issues.append(
            DesignCheckIssue(
                severity="error",
                code="BEAM_DESIGN_FAIL",
                message=(
                    f"{len(fail_beams)} beam(s) failed NSCP 2015 flexure/shear checks "
                    f"(max DCR = {max(b.governing_dcr for b in fail_beams):.2f}). Upsize section in Module 04."
                ),
                entity_ids=[f"M{b.member_id}" for b in fail_beams[:12]],
            )
        )

    slender_beams = [
        b for b in beams if any("NSCP Table 409.3.1.1" in n for n in b.notes)
    ]
    if slender_beams:
        issues.append(
            DesignCheckIssue(
                severity="warning",
                code="BEAM_SLENDERNESS_DEFLECTION",
                message=(
                    f"{len(slender_beams)} beam(s) are shallower than NSCP Table 409.3.1.1 minimum depth "
                    f"(e.g. M{slender_beams[0].member_id} {slender_beams[0].section_id} {slender_beams[0].length_m:.1f} m). "
                    "Deepen beam sections or verify computed long-term deflections."
                ),
                entity_ids=[f"M{b.member_id}" for b in slender_beams[:12]],
            )
        )

    fail_cols = [c for c in columns if c.status == "FAIL"]
    if fail_cols:
        issues.append(
            DesignCheckIssue(
                severity="error",
                code="COLUMN_DESIGN_FAIL",
                message=(
                    f"{len(fail_cols)} column(s) failed biaxial P-M or shear checks "
                    f"(max DCR = {max(c.governing_dcr for c in fail_cols):.2f}). Upsize column section in Module 04."
                ),
                entity_ids=[f"M{c.member_id}" for c in fail_cols[:12]],
            )
        )

    fail_ftgs = [f for f in footings if f.status == "FAIL"]
    if fail_ftgs:
        issues.append(
            DesignCheckIssue(
                severity="error",
                code="FOOTING_DESIGN_FAIL",
                message=(
                    f"{len(fail_ftgs)} footing(s) failed bearing or punching/one-way shear checks "
                    f"(max DCR = {max(f.governing_dcr for f in fail_ftgs):.2f})."
                ),
                entity_ids=[f"N{f.node_id}" for f in fail_ftgs[:12]],
            )
        )

    if smrf_joints:
        fail_scwb = [j for j in smrf_joints if j.scwb_status == "FAIL"]
        if fail_scwb:
            issues.append(
                DesignCheckIssue(
                    severity="warning",
                    code="SMRF_SCWB_FAIL",
                    message=(
                        f"{len(fail_scwb)} beam-column joint(s) failed NSCP Sec. 418.7.3 Strong-Column/Weak-Beam "
                        f"check (min Sum(Mnc)/Sum(Mnb) = {min(j.scwb_ratio for j in fail_scwb):.2f} < 1.20). "
                        "Use Auto-Resolve with Enforce SCWB >= 1.20 or upsize columns."
                    ),
                    entity_ids=[f"N{j.joint_node_id}" for j in fail_scwb[:12]],
                )
            )
        fail_js = [j for j in smrf_joints if j.joint_shear_status == "FAIL"]
        if fail_js:
            issues.append(
                DesignCheckIssue(
                    severity="warning",
                    code="SMRF_JOINT_SHEAR_FAIL",
                    message=(
                        f"{len(fail_js)} beam-column joint(s) exceeded NSCP Sec. 418.8.4 horizontal joint shear "
                        f"capacity (max DCR = {max(j.joint_shear_dcr for j in fail_js):.2f})."
                    ),
                    entity_ids=[f"N{j.joint_node_id}" for j in fail_js[:12]],
                )
            )

    return issues


def _build_state_from_results(
    project: ProjectState,
    results: AnalysisResults,
    params: DesignParameters,
    source: str,
    source_filename: str = "",
) -> AnalysisDesignState:
    drifts = compute_story_drifts(project, results)
    beams = design_beams(project, results, params)
    columns = design_columns(project, results, params)
    if project.foundation_system == "mat_raft":
        footings = []
        combined_footings = []
        mat_design = design_mat_foundation(project, results.support_reactions, params)
        footing_clashes = []
        coverage_ratio = 1.0
    else:
        footings = design_footings(project, results.support_reactions, params)
        combined_footings = design_combined_footings(project, results.support_reactions, params)
        mat_design = None
        footing_clashes = detect_footing_clashes(project, footings)
        coverage_ratio = compute_footing_coverage_ratio(project, footings, combined_footings)

    smrf_joints = (
        evaluate_smrf_joints(project, beams, columns, params)
        if _is_smrf_required(project)
        else []
    )
    slabs = design_slabs(project, params)
    prev_ad = project.analysis_design
    pinned_views = list(prev_ad.pinned_design_views)
    rw_inputs = [rw.model_copy(deep=True) for rw in prev_ad.retaining_wall_inputs]
    for rw in rw_inputs:
        if rw.inherit_project_soil_qa:
            rw.allowable_bearing_kpa = float(params.soil_bearing_qa_kpa)
    rw_designs = [design_retaining_wall(project, rw, params=params) for rw in rw_inputs]
    st_inputs = list(prev_ad.stair_inputs)
    st_designs = [design_stair(project, st) for st in st_inputs]
    tr_inputs = list(prev_ad.roof_truss_inputs)
    tr_designs = [design_roof_truss(project, tr) for tr in tr_inputs]
    strap_designs = list(prev_ad.strap_footing_designs)
    issues = _collect_design_issues(
        drifts,
        results.support_reactions,
        beams,
        columns,
        footings,
        smrf_joints,
        project=project,
        results=results,
    )
    if project.foundation_system == "isolated_combined" and coverage_ratio > 0.50:
        issues.append(
            DesignCheckIssue(
                severity="warning",
                code="HIGH_FOOTING_COVERAGE_MAT_ADVISORY",
                message=(
                    f"Shallow footing plan coverage is {coverage_ratio * 100:.0f}% (> 50% of building footprint). "
                    "Consider switching to a Mat / Raft Foundation system."
                ),
            )
        )

    fail_slab_ids = [f"{s.panel_id} ({s.floor_level})" for s in slabs if s.status == "FAIL"]
    if fail_slab_ids:
        issues.append(
            DesignCheckIssue(
                severity="error",
                code="SLAB_FAIL",
                message=(
                    f"{len(fail_slab_ids)} slab panel(s) failed thickness/flexure check "
                    f"({', '.join(fail_slab_ids[:5])}). Run Auto-Resolve or thicken slab(s) in Module 04."
                ),
            )
        )

    fail_rw_ids = [r.wall_id for r in rw_designs if r.status == "FAIL"]
    if fail_rw_ids:
        issues.append(
            DesignCheckIssue(
                severity="error",
                code="RETAINING_WALL_FAIL",
                message=(
                    f"{len(fail_rw_ids)} retaining wall(s) failed stability/structural check "
                    f"({', '.join(fail_rw_ids[:5])}). Run Auto-Resolve or adjust dimensions in Tab 8."
                ),
            )
        )

    nodal_disps: dict[str, dict[str, list[float]]] = {}
    for case_key, node_map in (results.seismic_displacements_mm or {}).items():
        nodal_disps[str(case_key)] = {
            str(nid): [round(float(dx), 3), round(float(dy), 3), round(float(dz), 3)]
            for nid, (dx, dy, dz) in node_map.items()
        }

    return AnalysisDesignState(
        generated_at=_utc_now(),
        source=source,
        source_filename=source_filename,
        params=params,
        story_drifts=drifts,
        response_spectrum_summary=results.response_spectrum_summary,
        nodal_displacements_mm=nodal_disps,
        support_reactions=results.support_reactions,
        beam_designs=beams,
        column_designs=columns,
        footing_designs=footings,
        combined_footing_designs=combined_footings,
        mat_foundation_design=mat_design,
        footing_coverage_ratio=coverage_ratio,
        footing_clashes=footing_clashes,
        pinned_design_views=pinned_views,
        smrf_joint_checks=smrf_joints,
        retaining_wall_inputs=rw_inputs,
        retaining_wall_designs=rw_designs,
        slab_designs=slabs,
        stair_inputs=st_inputs,
        stair_designs=st_designs,
        strap_footing_designs=strap_designs,
        roof_truss_inputs=tr_inputs,
        roof_truss_designs=tr_designs,
        validation_issues=issues,
        engineer_approved=False,
        solver_stability_status=getattr(results, "solver_stability_status", None),
        solver_diagnostics=dict(getattr(results, "solver_diagnostics", {}) or {}),
    )


def recompute_foundations_in_place(project: ProjectState) -> AnalysisDesignState:
    """Re-design isolated, combined, or mat foundations + clashes using existing support reactions."""
    ad = project.analysis_design
    if ad.generated_at is None:
        return ad
    params = ad.params
    if project.foundation_system == "mat_raft":
        ad.footing_designs = []
        ad.combined_footing_designs = []
        ad.mat_foundation_design = design_mat_foundation(project, ad.support_reactions, params)
        ad.footing_clashes = []
        ad.footing_coverage_ratio = 1.0
    else:
        ad.footing_designs = design_footings(project, ad.support_reactions, params)
        ad.combined_footing_designs = design_combined_footings(project, ad.support_reactions, params)
        ad.mat_foundation_design = None
        ad.footing_clashes = detect_footing_clashes(project, ad.footing_designs)
        ad.footing_coverage_ratio = compute_footing_coverage_ratio(
            project, ad.footing_designs, ad.combined_footing_designs
        )
    ad.validation_issues = _collect_design_issues(
        ad.story_drifts,
        ad.support_reactions,
        ad.beam_designs,
        ad.column_designs,
        ad.footing_designs,
        ad.smrf_joint_checks,
    )
    if project.foundation_system == "isolated_combined" and ad.footing_coverage_ratio > 0.50:
        ad.validation_issues.append(
            DesignCheckIssue(
                severity="warning",
                code="HIGH_FOOTING_COVERAGE_MAT_ADVISORY",
                message=(
                    f"Shallow footing plan coverage is {ad.footing_coverage_ratio * 100:.0f}% "
                    "(> 50% of building footprint). Consider switching to a Mat / Raft Foundation system."
                ),
            )
        )
    return ad


def run_analysis_and_design(
    project: ProjectState,
    params: DesignParameters | None = None,
    auto_orient_columns: bool = True,
    respect_locked_beta: bool = True,
) -> tuple[AnalysisDesignState, AnalysisResults]:
    """Run internal 3D DSM solver + rectangular column auto-orientation + NSCP 2015 RC design."""
    if params is not None:
        active_params = params.model_copy(deep=True)
    else:
        active_params = project.analysis_design.params.model_copy(deep=True)
        pedestal_drop = project.structural_model.options.footing_depth_m
        if pedestal_drop > 1e-4 and project.analysis_design.generated_at is None:
            active_params.footing_embedment_m = pedestal_drop
    results = solve_frame_dsm(project)
    if auto_orient_columns:
        orient_notes = auto_orient_rectangular_columns(
            project,
            results,
            respect_locked=respect_locked_beta,
        )
        if orient_notes:
            results = solve_frame_dsm(project)
    state = _build_state_from_results(project, results, active_params, source="internal_dsm")
    return state, results


def run_design_from_anl(
    project: ProjectState,
    anl_text: str,
    filename: str = "uploaded.anl",
    params: DesignParameters | None = None,
) -> tuple[AnalysisDesignState, AnalysisResults]:
    """Parse uploaded STAAD.Pro .anl results and run NSCP 2015 drift & RC design."""
    if not project.structural_model.nodes or not project.member_sizing.sections:
        raise ValueError("Phase 3 geometry and Phase 4 member sizing must exist before importing a STAAD .anl file.")
    active_params = (
        params.model_copy(deep=True)
        if params is not None
        else project.analysis_design.params.model_copy(deep=True)
    )
    results = parse_staad_anl(anl_text, project)
    state = _build_state_from_results(
        project,
        results,
        active_params,
        source="staad_anl",
        source_filename=filename,
    )
    return state, results


def export_schedules_csv(project: ProjectState) -> str:
    """Export Beam, Column, and Footing reinforcement schedules as a clean CSV string."""
    ad = project.analysis_design
    buf = io.StringIO()
    w = csv.writer(buf)

    w.writerow(["=== BEAM REINFORCEMENT SCHEDULE ==="])
    w.writerow(
        [
            "Member ID",
            "Section",
            "Floor",
            "Width (mm)",
            "Depth (mm)",
            "Length (m)",
            "Mu- Start (kNm)",
            "Mu+ Mid (kNm)",
            "Mu- End (kNm)",
            "Vu Max (kN)",
            "Top Start Bars",
            "Bot Mid Bars",
            "Top End Bars",
            "Stirrups (Support)",
            "Stirrups (Midspan)",
            "Flexure DCR",
            "Shear DCR",
            "Governing DCR",
            "Status",
        ]
    )
    for b in ad.beam_designs:
        w.writerow(
            [
                b.member_id,
                b.section_id,
                b.floor_level,
                b.width_mm,
                b.depth_mm,
                b.length_m,
                b.mu_neg_start_knm,
                b.mu_pos_mid_knm,
                b.mu_neg_end_knm,
                b.vu_max_kn,
                b.bars_top_start,
                b.bars_bot_mid,
                b.bars_top_end,
                b.stirrups_support,
                b.stirrups_midspan,
                b.flexure_dcr,
                b.shear_dcr,
                b.governing_dcr,
                b.status,
            ]
        )

    w.writerow([])
    w.writerow(["=== COLUMN REINFORCEMENT SCHEDULE ==="])
    w.writerow(
        [
            "Member ID",
            "Section",
            "Floor",
            "Width (mm)",
            "Depth (mm)",
            "Height (m)",
            "Pu Max (kN)",
            "Pu Min (kN)",
            "Mux Max (kNm)",
            "Muy Max (kNm)",
            "Vu Max (kN)",
            "Main Bars",
            "Rho (%)",
            "Ties (Confined)",
            "Ties (Mid)",
            "P-M DCR",
            "Shear DCR",
            "Governing DCR",
            "Status",
        ]
    )
    for c in ad.column_designs:
        w.writerow(
            [
                c.member_id,
                c.section_id,
                c.floor_level,
                c.width_mm,
                c.depth_mm,
                c.length_m,
                c.pu_max_kn,
                c.pu_min_kn,
                c.mux_max_knm,
                c.muy_max_knm,
                c.vu_max_kn,
                c.main_bars,
                round(c.rho_provided * 100.0, 2),
                c.ties_confined,
                c.ties_mid,
                c.pm_dcr,
                c.shear_dcr,
                c.governing_dcr,
                c.status,
            ]
        )

    w.writerow([])
    w.writerow(["=== ISOLATED FOOTING SCHEDULE ==="])
    w.writerow(
        [
            "Tag",
            "Node ID",
            "Grid Ref",
            "Base Elev (m)",
            "P Service (kN)",
            "Pu (kN)",
            "B (m)",
            "L (m)",
            "Thickness (mm)",
            "q Actual (kPa)",
            "q Allow (kPa)",
            "Bearing DCR",
            "1-Way Shear DCR",
            "Punching DCR",
            "Governing DCR",
            "Bottom Bars X",
            "Bottom Bars Z",
            "Status",
        ]
    )
    for f in ad.footing_designs:
        w.writerow(
            [
                f.footing_tag,
                f.node_id,
                f.grid_ref,
                f.base_elevation_m,
                f.p_service_kn,
                f.pu_kn,
                f.b_m,
                f.l_m,
                f.thickness_mm,
                f.q_actual_kpa,
                f.q_allow_kpa,
                f.bearing_dcr,
                f.one_way_shear_dcr,
                f.punching_shear_dcr,
                f.governing_dcr,
                f.bottom_bars_x,
                f.bottom_bars_z,
                f.status,
            ]
        )

    return buf.getvalue()
