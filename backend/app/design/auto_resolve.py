from __future__ import annotations

import math
from typing import Callable

from pydantic import BaseModel, ConfigDict, Field

from ..loads.engine import generate_loads
from ..models import AnalysisDesignState, ColumnDesignResult, ProjectState
from ..sizing.validator import validate_member_sizing
from .bar_callouts import bar_area_mm2, parse_bar_groups
from .rc_design import (
    STIRRUP_BAR_LADDER,
    _active_bar_ladder,
    _beta1,
    _collect_design_issues,
    _column_pm_dcr,
    _uniaxial_column_moment_capacity,
    generate_column_bar_candidates,
    run_analysis_and_design,
)
from .retaining_wall import design_retaining_wall
from .smrf_joints import evaluate_smrf_joints, smrf_scwb_auto_resolve_hook
from .solver import AnalysisResults, ColumnForceEnvelope


class AutoResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    max_iterations: int = Field(default=6, ge=1, le=15)
    upsize_beams: bool = True
    upsize_columns: bool = True
    upsize_footings: bool = True
    upsize_retaining_walls: bool = True
    upsize_slabs: bool = True
    control_story_drift: bool = True
    respect_locked_sections: bool = True
    enforce_scwb: bool = True


class AutoResolveResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")
    converged: bool
    iterations_run: int
    history: list[dict] = Field(default_factory=list)
    analysis_design: AnalysisDesignState


ExtraCheckHook = Callable[[ProjectState, AnalysisDesignState], dict]


def _locked_section_ids(project: ProjectState) -> set[str]:
    """Return section IDs where ALL assigned members are explicitly marked manual_override=True."""
    asgns = project.member_sizing.member_assignments
    by_sec: dict[str, list[bool]] = {}
    for a in asgns:
        by_sec.setdefault(a.section_id, []).append(a.manual_override)
    return {sid for sid, flags in by_sec.items() if flags and all(flags)}


def sanitize_member_section_roles(project: ProjectState) -> list[str]:
    """
    Prevent cross-contamination where a column receives a beam section ID (e.g. B2/TB1/EB)
    or a beam receives a column section ID (e.g. C1/C2). Re-assigns any mismatched member
    to an appropriate role-matched section (cloning one if needed) so Auto-Resolve never
    upsizes beams and columns under the same section ID.
    """
    ms = project.member_sizing
    sm = project.structural_model
    sec_by_id = {s.section_id: s for s in ms.sections}
    mem_by_id = {m.member_id: m for m in sm.members}
    notes: list[str] = []

    default_col_sec = next((s for s in ms.sections if s.category == "column"), None)
    default_beam_sec = next((s for s in ms.sections if s.category != "column"), None)
    repaired_cols = 0
    repaired_beams = 0

    for asgn in ms.member_assignments:
        m = mem_by_id.get(asgn.member_id)
        sec = sec_by_id.get(asgn.section_id)
        if m is None or sec is None:
            continue
        if m.member_type == "column" and sec.category != "column":
            if default_col_sec is None:
                from ..models import SectionDefinition
                default_col_sec = SectionDefinition(
                    section_id="C1",
                    label="C1 (400x400)",
                    category="column",
                    width_mm=400.0,
                    depth_mm=400.0,
                    cracked_ix=0.70,
                    cracked_iy=0.70,
                    cracked_iz=0.70,
                )
                ms.sections.append(default_col_sec)
                sec_by_id["C1"] = default_col_sec
            asgn.section_id = default_col_sec.section_id
            repaired_cols += 1
        elif m.member_type != "column" and sec.category == "column":
            if default_beam_sec is None:
                from ..models import SectionDefinition
                default_beam_sec = SectionDefinition(
                    section_id="B1",
                    label="B1 (300x500)",
                    category="primary_beam",
                    width_mm=300.0,
                    depth_mm=500.0,
                    cracked_ix=0.35,
                    cracked_iy=0.35,
                    cracked_iz=0.35,
                )
                ms.sections.append(default_beam_sec)
                sec_by_id["B1"] = default_beam_sec
            asgn.section_id = default_beam_sec.section_id
            repaired_beams += 1

    if repaired_cols:
        notes.append(f"Role-mismatch guard repaired {repaired_cols} column(s) assigned beam section tags -> {default_col_sec.section_id}.")
    if repaired_beams:
        notes.append(f"Role-mismatch guard repaired {repaired_beams} beam(s) assigned column section tags -> {default_beam_sec.section_id}.")
    return notes


def _recompute_column_metrics_with_spec(
    c: ColumnDesignResult,
    spec,
    project: ProjectState,
    ad_state: AnalysisDesignState,
    results: AnalysisResults | None,
) -> bool:
    """Apply `spec` to `c` and recompute P-M, ties, and shear DCR. Return True if still PASS."""
    dp = ad_state.params
    mat = project.member_sizing.material
    fc = mat.fc_mpa
    fy = mat.fy_main_mpa
    fyt = mat.fy_tie_mpa
    b1 = _beta1(fc)
    b_mm = c.width_mm
    h_mm = c.depth_mm
    ag = max(1.0, b_mm * h_mm)

    if results is not None and c.member_id in results.column_envelopes:
        env = results.column_envelopes[c.member_id]
        params_try = dp.model_copy(update={"main_bar_dia_col_mm": spec.max_dia_mm})
        pm_dcr, combo = _column_pm_dcr(env, b_mm, h_mm, spec.total_area_mm2, fc, fy, b1, params_try)
    else:
        worst_pm = 0.0
        for pu_val in (c.pu_max_kn, c.pu_min_kn):
            phi_pn_max, phi_pt, phi_mnx = _uniaxial_column_moment_capacity(
                pu_val,
                b_mm,
                h_mm,
                spec.total_area_mm2,
                fc,
                fy,
                b1,
                dp.clear_cover_column_mm,
                dp.stirrup_tie_dia_mm,
                spec.max_dia_mm,
            )
            _, _, phi_mny = _uniaxial_column_moment_capacity(
                pu_val,
                h_mm,
                b_mm,
                spec.total_area_mm2,
                fc,
                fy,
                b1,
                dp.clear_cover_column_mm,
                dp.stirrup_tie_dia_mm,
                spec.max_dia_mm,
            )
            if pu_val > phi_pn_max:
                dcr = pu_val / max(phi_pn_max, 1e-6)
            elif pu_val < phi_pt:
                dcr = abs(pu_val / min(phi_pt, -1e-6))
            else:
                rx = abs(c.mux_max_knm) / max(phi_mnx, 1e-6)
                ry = abs(c.muy_max_knm) / max(phi_mny, 1e-6)
                biaxial = ((rx ** 1.5) + (ry ** 1.5)) ** (1.0 / 1.5)
                axial = max(0.0, pu_val / max(phi_pn_max, 1e-6))
                dcr = max(biaxial, axial)
            worst_pm = max(worst_pm, dcr)
        pm_dcr = round(worst_pm, 3)
        combo = c.governing_combo

    nu_n = c.pu_min_kn * 1000.0
    axial_mod = (1.0 + nu_n / (14.0 * ag)) if nu_n >= 0.0 else max(0.0, 1.0 + nu_n / (3.5 * ag))
    ds = dp.stirrup_tie_dia_mm
    s_conf = 100
    s_mid = 150
    shear_dcr = c.shear_dcr
    for ds_try in _active_bar_ladder(dp.stirrup_tie_dia_mm, STIRRUP_BAR_LADDER):
        av_try = 2.0 * bar_area_mm2(ds_try)
        d_mm = max(50.0, min(b_mm, h_mm) - dp.clear_cover_column_mm - ds_try - 0.5 * spec.max_dia_mm)
        vc_kn = 0.17 * axial_mod * math.sqrt(fc) * min(b_mm, h_mm) * d_mm / 1000.0
        s_conf_try = max(
            50, int(math.floor(min(min(b_mm, h_mm) / 4.0, 6.0 * spec.min_dia_mm, 100.0) / 25.0) * 25)
        )
        s_mid_try = max(75, int(math.floor(min(6.0 * spec.min_dia_mm, 150.0) / 25.0) * 25))
        vs_prov_kn = (av_try * fyt * d_mm / s_conf_try) / 1000.0
        vs_max_kn = 0.66 * math.sqrt(fc) * min(b_mm, h_mm) * d_mm / 1000.0
        phi_vn = 0.75 * (vc_kn + min(vs_prov_kn, vs_max_kn))
        shear_dcr_try = round(c.vu_max_kn / max(phi_vn, 1e-6), 3)
        vs_req_kn = max(0.0, (c.vu_max_kn / 0.75) - vc_kn)
        ds = ds_try
        s_conf = s_conf_try
        s_mid = s_mid_try
        shear_dcr = shear_dcr_try
        if shear_dcr <= 1.0 or vs_req_kn > vs_max_kn:
            break

    rho_prov = round(spec.total_area_mm2 / ag, 4)
    gov_dcr = round(max(pm_dcr, shear_dcr), 3)
    status = "PASS" if (gov_dcr <= 1.0 and rho_prov <= 0.06) else "FAIL"

    c.main_bars = spec.callout
    c.main_bars_spec = spec
    c.rho_provided = rho_prov
    c.governing_combo = combo
    c.ties_confined = f"{ds}mm @ {s_conf}mm o.c."
    c.ties_mid = f"{ds}mm @ {s_mid}mm o.c."
    c.pm_dcr = pm_dcr
    c.shear_dcr = shear_dcr
    c.governing_dcr = gov_dcr
    c.status = status
    return status == "PASS"


def try_upgrade_columns_for_scwb(
    project: ProjectState,
    ad_state: AnalysisDesignState,
    results: AnalysisResults | None = None,
    respect_locked_sections: bool = True,
    max_rho: float = 0.04,
) -> list[str]:
    """
    Rebar-first SMRF SCWB remediation: upgrade longitudinal reinforcement (including mixed
    corner-bar layouts within NSCP 2015 Sec. 425.2.3 spacing and <= `max_rho`) on columns
    framing into SCWB-failing joints BEFORE resorting to +50 mm concrete section growth.
    """
    node_y = {n.node_id: n.y_m for n in project.structural_model.nodes}
    nodes_with_col_above: set[int] = set()
    cols_by_node: dict[int, list[int]] = {}
    for m in project.structural_model.members:
        if m.member_type != "column":
            continue
        cols_by_node.setdefault(m.start_node, []).append(m.member_id)
        cols_by_node.setdefault(m.end_node, []).append(m.member_id)
        ya = node_y.get(m.start_node)
        yb = node_y.get(m.end_node)
        if ya is not None and yb is not None:
            if yb > ya + 1e-4:
                nodes_with_col_above.add(m.start_node)
            elif ya > yb + 1e-4:
                nodes_with_col_above.add(m.end_node)

    failing_joints = [
        j
        for j in ad_state.smrf_joint_checks
        if j.scwb_status == "FAIL"
        and j.joint_shear_status == "PASS"
        and j.joint_node_id in nodes_with_col_above
    ]
    if not failing_joints:
        return []

    dp = ad_state.params
    col_by_mid = {c.member_id: c for c in ad_state.column_designs}
    asgn_by_mid = {a.member_id: a for a in project.member_sizing.member_assignments}
    locked_secs = _locked_section_ids(project) if respect_locked_sections else set()

    # Build ascending-area upgrade queues for eligible columns
    upgrade_queues: dict[int, list] = {}
    initial_bars: dict[int, str] = {}
    for j in failing_joints:
        for mid in cols_by_node.get(j.joint_node_id, []):
            if mid in upgrade_queues:
                continue
            c = col_by_mid.get(mid)
            asgn = asgn_by_mid.get(mid)
            if c is None or c.status != "PASS":
                continue
            if respect_locked_sections and (
                c.section_id in locked_secs or (asgn is not None and asgn.manual_override)
            ):
                continue
            cur_area = (
                c.main_bars_spec.total_area_mm2
                if c.main_bars_spec is not None
                else sum(
                    g.count * bar_area_mm2(g.diameter_mm)
                    for g in parse_bar_groups(c.main_bars, fallback_count=4, fallback_dia=dp.main_bar_dia_col_mm)
                )
            )
            cands = generate_column_bar_candidates(
                c.width_mm,
                c.depth_mm,
                dp.main_bar_dia_col_mm,
                clear_cover_mm=dp.clear_cover_column_mm,
                tie_dia_mm=dp.stirrup_tie_dia_mm,
                max_rho=max_rho,
            )
            higher = sorted(
                (sp for sp in cands if sp.total_area_mm2 > cur_area + 1.0),
                key=lambda sp: (sp.total_area_mm2, sp.max_dia_mm, sp.total_bars),
            )
            if higher:
                upgrade_queues[mid] = higher
                initial_bars[mid] = c.main_bars

    if not upgrade_queues:
        return []

    upgraded_mids: set[int] = set()
    # Step columns one rebar increment at a time until SCWB passes or candidates are exhausted
    for j in sorted(failing_joints, key=lambda x: x.scwb_ratio):
        inc_mids = [mid for mid in cols_by_node.get(j.joint_node_id, []) if mid in upgrade_queues]
        if not inc_mids:
            continue
        while True:
            cur_j = next(
                (x for x in ad_state.smrf_joint_checks if x.joint_node_id == j.joint_node_id),
                None,
            )
            if cur_j is None or cur_j.scwb_status == "PASS":
                break
            progressed = False
            for mid in inc_mids:
                queue = upgrade_queues.get(mid) or []
                c = col_by_mid[mid]
                while queue:
                    cand = queue.pop(0)
                    snapshot = c.model_copy(deep=True)
                    if _recompute_column_metrics_with_spec(c, cand, project, ad_state, results):
                        upgraded_mids.add(mid)
                        progressed = True
                        break
                    # Restore if candidate somehow pushed DCR > 1.0
                    c.main_bars = snapshot.main_bars
                    c.main_bars_spec = snapshot.main_bars_spec
                    c.rho_provided = snapshot.rho_provided
                    c.governing_combo = snapshot.governing_combo
                    c.ties_confined = snapshot.ties_confined
                    c.ties_mid = snapshot.ties_mid
                    c.pm_dcr = snapshot.pm_dcr
                    c.shear_dcr = snapshot.shear_dcr
                    c.governing_dcr = snapshot.governing_dcr
                    c.status = snapshot.status
            if not progressed:
                break
            ad_state.smrf_joint_checks = evaluate_smrf_joints(
                project, ad_state.beam_designs, ad_state.column_designs, dp
            )

    if not upgraded_mids:
        return []

    ad_state.smrf_joint_checks = evaluate_smrf_joints(
        project, ad_state.beam_designs, ad_state.column_designs, dp
    )
    ad_state.validation_issues = _collect_design_issues(
        ad_state.story_drifts,
        ad_state.support_reactions,
        ad_state.beam_designs,
        ad_state.column_designs,
        ad_state.footing_designs,
        ad_state.smrf_joint_checks,
        project=project,
        results=results,
    )

    notes: list[str] = []
    for mid in sorted(upgraded_mids):
        c = col_by_mid[mid]
        old_bars = initial_bars.get(mid, "")
        note = (
            f"Rebar-first SCWB upgrade on column M{c.member_id} ({c.section_id}): "
            f"{old_bars} -> {c.main_bars} (rho={c.rho_provided * 100:.2f}%) before concrete resize"
        )
        c.notes.append(note)
        notes.append(note)
    return notes


def run_auto_resolve(
    project: ProjectState,
    req: AutoResolveRequest,
    extra_check_hooks: list[ExtraCheckHook] | None = None,
) -> AutoResolveResponse:
    """
    Iteratively runs Analysis & RC Design, upsizes failing beam/column/drift/footing sections
    in +50 mm increments, refreshes Phase 5 gravity self-weight & seismic weights, and re-runs
    Phase 6 until 0 failures remain or `max_iterations` is reached.

    Modular `extra_check_hooks` allow Sprint C checks (e.g., SMRF SCWB) to flag additional
    section IDs for upsizing without modifying this loop.
    """
    role_guard_notes = sanitize_member_section_roles(project)
    hooks = list(extra_check_hooks or [])
    if req.enforce_scwb and smrf_scwb_auto_resolve_hook not in hooks:
        hooks.append(smrf_scwb_auto_resolve_hook)
    history: list[dict] = []
    converged = False
    sec_by_id = {s.section_id: s for s in project.member_sizing.sections}
    member_by_id = {m.member_id: m for m in project.structural_model.members}
    asgn_by_mid = {a.member_id: a for a in project.member_sizing.member_assignments}
    locked_secs = _locked_section_ids(project) if req.respect_locked_sections else set()
    n_above_grade = max(1, sum(1 for lv in project.levels if lv.elevation_m > 0.05))
    max_beam_h = 900.0 if n_above_grade <= 6 else 1100.0
    max_beam_w = 600.0 if n_above_grade <= 6 else 750.0
    max_col_dim = 900.0 if n_above_grade <= 6 else 1200.0

    need_frame_rerun = True
    last_results: AnalysisResults | None = None
    for iteration in range(1, req.max_iterations + 1):
        orient_iter_notes: list[str] = []
        scwb_rebar_notes: list[str] = []
        if need_frame_rerun:
            before_betas = {
                a.member_id: float(a.beta_angle_deg)
                for a in project.member_sizing.member_assignments
            }
            ad_state, last_results = run_analysis_and_design(
                project,
                respect_locked_beta=req.respect_locked_sections,
            )
            project.analysis_design = ad_state
            for a in project.member_sizing.member_assignments:
                old_b = before_betas.get(a.member_id)
                if old_b is not None and abs((old_b % 180.0) - (float(a.beta_angle_deg) % 180.0)) > 1.0:
                    orient_iter_notes.append(
                        f"Auto-oriented column M{a.member_id} ({a.section_id}): beta {old_b:.0f}° -> {a.beta_angle_deg:.0f}°"
                    )
            if req.enforce_scwb:
                scwb_rebar_notes = try_upgrade_columns_for_scwb(
                    project,
                    ad_state,
                    results=last_results,
                    respect_locked_sections=req.respect_locked_sections,
                    max_rho=0.04,
                )
        else:
            ad_state = project.analysis_design

        if req.upsize_retaining_walls and ad_state.retaining_wall_inputs:
            ad_state.retaining_wall_designs = [
                design_retaining_wall(project, rw) for rw in ad_state.retaining_wall_inputs
            ]

        fail_beams = [b for b in ad_state.beam_designs if b.status == "FAIL"]
        fail_cols = [c for c in ad_state.column_designs if c.status == "FAIL"]
        fail_ftgs = [f for f in ad_state.footing_designs if f.status == "FAIL"]
        fail_comb_ftgs = [cf for cf in ad_state.combined_footing_designs if cf.status == "FAIL"]
        fail_mat_cnt = 1 if (ad_state.mat_foundation_design is not None and ad_state.mat_foundation_design.status == "FAIL") else 0
        fail_drifts = [d for d in ad_state.story_drifts if d.status == "FAIL"]
        fail_rws = (
            [rw_d for rw_d in ad_state.retaining_wall_designs if rw_d.status != "PASS"]
            if (req.upsize_retaining_walls and ad_state.retaining_wall_inputs)
            else []
        )
        fail_slabs = (
            [s for s in ad_state.slab_designs if s.status != "PASS"]
            if req.upsize_slabs
            else []
        )

        extra_beam_secs: set[str] = set()
        extra_col_secs: set[str] = set()
        extra_fail_cnt = 0
        hook_notes: list[str] = []
        for hook in hooks:
            res = hook(project, ad_state) or {}
            extra_beam_secs.update(res.get("fail_beam_sections") or [])
            extra_col_secs.update(res.get("fail_col_sections") or [])
            extra_fail_cnt += int(res.get("extra_fail_count") or 0)
            hook_notes.extend(res.get("notes") or [])

        total_fails = (
            len(fail_beams)
            + len(fail_cols)
            + len(fail_ftgs)
            + len(fail_comb_ftgs)
            + fail_mat_cnt
            + len(fail_drifts)
            + len(fail_rws)
            + len(fail_slabs)
            + extra_fail_cnt
        )
        max_b_dcr = max((b.governing_dcr for b in ad_state.beam_designs), default=0.0)
        max_c_dcr = max((c.governing_dcr for c in ad_state.column_designs), default=0.0)
        max_dr = max(
            (max(d.drift_ratio_x, d.drift_ratio_z) for d in ad_state.story_drifts),
            default=0.0,
        )

        iter_actions = list(role_guard_notes) if iteration == 1 else []
        iter_actions.extend(orient_iter_notes)
        iter_actions.extend(scwb_rebar_notes)
        iter_actions.extend(hook_notes)
        iter_entry = {
            "iteration": iteration,
            "fail_beams": len(fail_beams),
            "fail_columns": len(fail_cols),
            "fail_footings": len(fail_ftgs),
            "fail_combined_footings": len(fail_comb_ftgs),
            "fail_mat": fail_mat_cnt,
            "fail_drifts": len(fail_drifts),
            "fail_retaining_walls": len(fail_rws),
            "fail_slabs": len(fail_slabs),
            "extra_failures": extra_fail_cnt,
            "max_beam_dcr": round(max_b_dcr, 3),
            "max_col_dcr": round(max_c_dcr, 3),
            "max_drift_ratio": round(max_dr, 3),
            "actions": iter_actions,
        }
        history.append(iter_entry)

        if total_fails == 0:
            converged = True
            break

        if iteration >= req.max_iterations:
            break

        beam_secs_to_bump: set[str] = set(extra_beam_secs)
        col_secs_to_bump: set[str] = set(extra_col_secs)
        shear_beam_secs: set[str] = set()

        if req.upsize_beams:
            for b in fail_beams:
                beam_secs_to_bump.add(b.section_id)
                if b.shear_dcr > 1.0 or any("clear-spacing" in n.lower() for n in (b.notes or [])):
                    shear_beam_secs.add(b.section_id)

        if req.upsize_columns:
            for c in fail_cols:
                col_secs_to_bump.add(c.section_id)

        if req.control_story_drift and fail_drifts:
            # Stiffen columns and beams at failing stories (and supporting stories below)
            fail_elevs = {d.elevation_m for d in fail_drifts}
            max_fail_elev = max(fail_elevs)
            lvl_elev = {lv.id: lv.elevation_m for lv in project.levels}
            for c in ad_state.column_designs:
                if lvl_elev.get(c.floor_level, 0.0) <= max_fail_elev + 0.25:
                    col_secs_to_bump.add(c.section_id)
            for b in ad_state.beam_designs:
                if lvl_elev.get(b.floor_level, 0.0) in fail_elevs or any(
                    abs(lvl_elev.get(b.floor_level, -999.0) - fe) <= 0.25 for fe in fail_elevs
                ):
                    beam_secs_to_bump.add(b.section_id)

        if req.upsize_footings and fail_ftgs:
            # Upsize column/pedestal sections on shear-failing footings to increase punching perimeter bo,
            # and surface clear diagnostics for bearing-failing footings.
            shear_fail_ftgs = [
                f for f in fail_ftgs if f.one_way_shear_dcr > 1.0 or f.punching_shear_dcr > 1.0
            ]
            bearing_fail_ftgs = [f for f in fail_ftgs if f.bearing_dcr > 1.0]
            for f in shear_fail_ftgs:
                ftg_col_secs: set[str] = set()
                for m in project.structural_model.members:
                    if m.member_type == "column" and (m.start_node == f.node_id or m.end_node == f.node_id):
                        asgn = asgn_by_mid.get(m.member_id)
                        if asgn:
                            col_secs_to_bump.add(asgn.section_id)
                            ftg_col_secs.add(asgn.section_id)
                if ftg_col_secs:
                    iter_entry["actions"].append(
                        f"Footing {f.footing_tag} (N{f.node_id}) shear DCR={max(f.one_way_shear_dcr, f.punching_shear_dcr):.2f}: "
                        f"targeting supporting column(s) {sorted(ftg_col_secs)} to enlarge punching perimeter"
                    )
            for f in bearing_fail_ftgs:
                iter_entry["actions"].append(
                    f"Footing {f.footing_tag} (N{f.node_id}) bearing DCR={f.bearing_dcr:.2f} exceeds qa={f.q_allow_kpa:.0f} kPa: "
                    "switch to combined/mat footing or review allowable soil bearing qa"
                )

        if req.upsize_footings and fail_comb_ftgs:
            for cf in fail_comb_ftgs:
                if cf.one_way_shear_dcr > 1.0 or cf.punching_shear_dcr > 1.0:
                    cf_col_secs: set[str] = set()
                    for m in project.structural_model.members:
                        if m.member_type == "column" and (
                            m.start_node in cf.merged_node_ids or m.end_node in cf.merged_node_ids
                        ):
                            asgn = asgn_by_mid.get(m.member_id)
                            if asgn:
                                col_secs_to_bump.add(asgn.section_id)
                                cf_col_secs.add(asgn.section_id)
                    if cf_col_secs:
                        iter_entry["actions"].append(
                            f"Combined footing {cf.combined_id} shear DCR={max(cf.one_way_shear_dcr, cf.punching_shear_dcr):.2f}: "
                            f"targeting supporting column(s) {sorted(cf_col_secs)} to enlarge punching perimeter"
                        )
                if cf.bearing_dcr > 1.0:
                    iter_entry["actions"].append(
                        f"Combined footing {cf.combined_id} bearing DCR={cf.bearing_dcr:.2f} exceeds q_net={cf.q_net_allow_kpa:.0f} kPa: "
                        "switch to mat foundation or review allowable soil bearing qa"
                    )
                elif cf.one_way_shear_dcr <= 1.0 and cf.punching_shear_dcr <= 1.0:
                    iter_entry["actions"].append(
                        f"Combined footing {cf.combined_id} failed flexure at max thickness ({cf.thickness_mm:.0f} mm): "
                        "increase concrete f'c, adjust column layout, or switch to a mat foundation"
                    )

        if req.upsize_footings and fail_mat_cnt and ad_state.mat_foundation_design is not None:
            mat_d = ad_state.mat_foundation_design
            if mat_d.max_punching_dcr > 1.0 and mat_d.governing_punching_node_id is not None:
                mat_col_secs: set[str] = set()
                for m in project.structural_model.members:
                    if m.member_type == "column" and (
                        m.start_node == mat_d.governing_punching_node_id
                        or m.end_node == mat_d.governing_punching_node_id
                    ):
                        asgn = asgn_by_mid.get(m.member_id)
                        if asgn:
                            col_secs_to_bump.add(asgn.section_id)
                            mat_col_secs.add(asgn.section_id)
                if mat_col_secs:
                    iter_entry["actions"].append(
                        f"Mat foundation punching DCR={mat_d.max_punching_dcr:.2f} at N{mat_d.governing_punching_node_id}: "
                        f"targeting column(s) {sorted(mat_col_secs)} to enlarge punching perimeter"
                    )
            if mat_d.bearing_dcr > 1.0:
                iter_entry["actions"].append(
                    f"Mat foundation bearing DCR={mat_d.bearing_dcr:.2f} exceeds q_net={mat_d.q_net_allow_kpa:.0f} kPa: "
                    "review allowable soil bearing qa or deep foundation options"
                )

        resized_frame = False
        for sid in sorted(beam_secs_to_bump):
            if sid in locked_secs or sid not in sec_by_id:
                continue
            sec = sec_by_id[sid]
            if sec.category == "column":
                continue
            old_w, old_h = sec.width_mm, sec.depth_mm
            sec.depth_mm = min(max_beam_h, sec.depth_mm + 50.0)
            if sid in shear_beam_secs or (sec.depth_mm / max(sec.width_mm, 1.0) > 2.2):
                sec.width_mm = min(max_beam_w, sec.width_mm + 50.0)
            if sec.width_mm != old_w or sec.depth_mm != old_h:
                sec.label = f"{sec.section_id} ({sec.width_mm:.0f}x{sec.depth_mm:.0f})"
                iter_entry["actions"].append(
                    f"Upsized beam {sid}: {old_w:.0f}x{old_h:.0f} -> {sec.width_mm:.0f}x{sec.depth_mm:.0f} mm"
                )
                resized_frame = True
            else:
                iter_entry["actions"].append(
                    f"Beam {sid} reached engineering cap ({max_beam_w:.0f}x{max_beam_h:.0f} mm); review span/loads."
                )

        for sid in sorted(col_secs_to_bump):
            if sid in locked_secs or sid not in sec_by_id:
                continue
            sec = sec_by_id[sid]
            if sec.category != "column":
                continue
            old_w, old_h = sec.width_mm, sec.depth_mm
            sec.width_mm = min(max_col_dim, sec.width_mm + 50.0)
            sec.depth_mm = min(max_col_dim, sec.depth_mm + 50.0)
            if sec.width_mm != old_w or sec.depth_mm != old_h:
                sec.label = f"{sec.section_id} ({sec.width_mm:.0f}x{sec.depth_mm:.0f})"
                iter_entry["actions"].append(
                    f"Upsized column {sid}: {old_w:.0f}x{old_h:.0f} -> {sec.width_mm:.0f}x{sec.depth_mm:.0f} mm"
                )
                resized_frame = True
            else:
                iter_entry["actions"].append(
                    f"Column {sid} reached engineering cap ({max_col_dim:.0f}x{max_col_dim:.0f} mm); review framing/loads."
                )

        if req.upsize_slabs and fail_slabs:
            sa_by_key = {
                (sa.floor_level, sa.panel_id): sa for sa in project.member_sizing.slab_assignments
            }
            sa_by_pid = {sa.panel_id: sa for sa in project.member_sizing.slab_assignments}
            for sl in fail_slabs:
                sa = sa_by_key.get((sl.floor_level, sl.panel_id)) or sa_by_pid.get(sl.panel_id)
                if sa is None:
                    continue
                if req.respect_locked_sections and sa.manual_override:
                    continue
                old_t = sa.thickness_mm
                sa.thickness_mm = min(350.0, sa.thickness_mm + 25.0)
                if sa.thickness_mm != old_t:
                    iter_entry["actions"].append(
                        f"Thickened slab {sa.panel_id} ({sa.floor_level}): {old_t:.0f} -> {sa.thickness_mm:.0f} mm"
                    )
                    resized_frame = True

        resized_rw = False
        if req.upsize_retaining_walls and fail_rws:
            fc = project.member_sizing.material.fc_mpa
            rw_inp_by_id = {rw.wall_id: rw for rw in ad_state.retaining_wall_inputs}
            for rw_des in fail_rws:
                rw_inp = rw_inp_by_id.get(rw_des.wall_id)
                if rw_inp is None:
                    continue
                old_b = rw_inp.base_width_m
                old_toe = rw_inp.toe_width_m
                old_stem = rw_inp.stem_thickness_mm
                old_base_t = rw_inp.base_thickness_mm

                # Check stem structural flexure/shear demand against capacity
                d_stem = max(80.0, rw_inp.stem_thickness_mm - 50.0 - 8.0)
                phi_vc_stem = 0.75 * 0.17 * math.sqrt(max(fc, 1.0)) * 1000.0 * d_stem / 1000.0
                rn = (rw_des.stem_mu_knm_per_m * 1e6) / max(0.90 * 1000.0 * (d_stem ** 2), 1.0)
                disc = 1.0 - (2.0 * rn) / (0.85 * max(fc, 1.0))
                stem_struct_fail = (rw_des.stem_vu_kn_per_m > phi_vc_stem) or (disc <= 0.05)

                bearing_fail = rw_des.max_toe_bearing_kpa > rw_inp.allowable_bearing_kpa
                stab_fail = (
                    (rw_des.fs_overturning < 1.5)
                    or (rw_des.fs_sliding < 1.5)
                    or bearing_fail
                    or (not stem_struct_fail)
                )

                if stab_fail:
                    max_base = max(6.0, 2.5 * rw_inp.retained_height_m)
                    new_base = round(min(max_base, rw_inp.base_width_m + 0.25), 2)
                    rw_inp.base_width_m = new_base
                    rw_inp.toe_width_m = round(max(0.30, 0.25 * new_base), 2)

                if stem_struct_fail or bearing_fail or (stab_fail and rw_inp.base_width_m == old_b):
                    rw_inp.stem_thickness_mm = min(800.0, rw_inp.stem_thickness_mm + 50.0)
                    rw_inp.base_thickness_mm = min(900.0, rw_inp.base_thickness_mm + 50.0)

                if (
                    rw_inp.base_width_m != old_b
                    or rw_inp.toe_width_m != old_toe
                    or rw_inp.stem_thickness_mm != old_stem
                    or rw_inp.base_thickness_mm != old_base_t
                ):
                    iter_entry["actions"].append(
                        f"Upsized retaining wall {rw_inp.wall_id}: "
                        f"B={old_b:.2f}->{rw_inp.base_width_m:.2f}m, "
                        f"toe={old_toe:.2f}->{rw_inp.toe_width_m:.2f}m, "
                        f"stem={old_stem:.0f}->{rw_inp.stem_thickness_mm:.0f}mm, "
                        f"base={old_base_t:.0f}->{rw_inp.base_thickness_mm:.0f}mm"
                    )
                    resized_rw = True

            if resized_rw:
                ad_state.retaining_wall_designs = [
                    design_retaining_wall(project, rw) for rw in ad_state.retaining_wall_inputs
                ]

        if not resized_frame and not resized_rw:
            iter_entry["actions"].append("No eligible unlocked sections or retaining walls left to upsize.")
            break

        if resized_frame:
            # Re-validate Phase 4 sizing & refresh Phase 5 gravity self-weight & seismic weights
            project.member_sizing.validation_issues = validate_member_sizing(project)
            project.load_generation = generate_loads(project)
            need_frame_rerun = True
        else:
            need_frame_rerun = False

    return AutoResolveResponse(
        converged=converged,
        iterations_run=len(history),
        history=history,
        analysis_design=project.analysis_design,
    )
