from datetime import datetime, timezone
import math

from ..models import (
    MaterialProperties,
    MemberPropertyAssignment,
    MemberSizingState,
    ProjectState,
    PropertyCheckIssue,
    SectionDefinition,
    SizingOptions,
    SlabPropertyAssignment,
)
from ..geometry.generator import _is_roof_framing_level_id
from .validator import validate_member_sizing

COL_COLORS = ("#38bdf8", "#0ea5e9", "#7dd3fc", "#0284c7")
PRIMARY_BEAM_COLORS = ("#45c9a8", "#10b981", "#34d399", "#14b8a6", "#2dd4bf")
TIE_BEAM_COLORS = ("#f59e0b", "#d97706")
SEC_BEAM_COLORS = ("#fb923c", "#c084fc", "#f97316")


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def compute_ec_kn_m2(fc_mpa: float) -> float:
    """NSCP 2015 / ACI 318 normal-weight concrete elastic modulus Ec = 4700 * sqrt(f'c) MPa in kN/m^2."""
    return round(4700.0 * math.sqrt(max(fc_mpa, 1.0)) * 1000.0, 2)


def _floating_tip_node_ids(model) -> set[int]:
    """
    Identify unsupported free-end cantilever tip / leaf nodes that lack any column
    or ground support and must never receive a moment release on an attached beam end.
    """
    sup_nids = {n.node_id for n in model.nodes if n.is_support or n.support_type != "NONE"}
    col_nids: set[int] = set()
    degree: dict[int, int] = {}
    cant_tips: set[int] = set()
    for m in model.members:
        degree[m.start_node] = degree.get(m.start_node, 0) + 1
        degree[m.end_node] = degree.get(m.end_node, 0) + 1
        if m.member_type == "column":
            col_nids.add(m.start_node)
            col_nids.add(m.end_node)
        elif m.member_type == "cantilever_beam":
            cant_tips.add(m.end_node)

    floating: set[int] = set()
    for n in model.nodes:
        if n.node_id in sup_nids or n.node_id in col_nids:
            continue
        if n.node_id in cant_tips or degree.get(n.node_id, 0) <= 1:
            floating.add(n.node_id)
    return floating


def _resolve_beam_releases(
    member,
    model,
    pin_secondary_beams: bool,
    floating_tip_nodes: set[int],
) -> tuple[bool, bool]:
    """
    Hybrid end-release guardrails:
      - In 'all_rigid' mode, all beam ends remain rigid (False, False).
      - In 'hybrid' mode with pin_secondary_beams=True, release ONLY secondary_beam
        ends that frame into valid supporting beams/columns (never cantilever_beam,
        edge_beam, primary_beam, or any end touching a floating tip node).
    """
    mode = getattr(model.options, "end_release_mode", "hybrid")
    if mode == "all_rigid" or not pin_secondary_beams:
        return False, False
    if member.member_type != "secondary_beam":
        return False, False
    return (
        member.start_node not in floating_tip_nodes,
        member.end_node not in floating_tip_nodes,
    )


def _round_up(value: float, increment: float) -> float:
    inc = max(float(increment), 1.0)
    return float(math.ceil(value / inc) * inc)


def auto_size_members(
    project: ProjectState,
    material: MaterialProperties | None = None,
    options: SizingOptions | None = None,
    preserve_manual_overrides: bool = False,
) -> MemberSizingState:
    """
    Generate preliminary NSCP 2015 concrete sections, member assignments, cracked section modifiers,
    moment releases, and slab panel thicknesses from Phase 3 analytical geometry.
    """
    model = project.structural_model
    if not model.members:
        raise ValueError(
            "Structural geometry has not been generated yet. Run Module 03 (Generate 3D Frame) first."
        )

    mat = (
        material.model_copy(deep=True)
        if material is not None
        else project.member_sizing.material.model_copy(deep=True)
    )
    mat.ec_kn_m2 = compute_ec_kn_m2(mat.fc_mpa)
    opts = (
        options.model_copy(deep=True)
        if options is not None
        else project.member_sizing.options.model_copy(deep=True)
    )
    inc = float(opts.round_increment_mm)

    levels = sorted(project.levels, key=lambda lv: lv.elevation_m)
    level_idx_by_id = {lv.id: idx for idx, lv in enumerate(levels)}
    num_stories = max(1, len(levels) - 1)
    node_by_id = {n.node_id: n for n in model.nodes}
    floating_tip_nodes = _floating_tip_node_ids(model)

    prev_sizing = project.member_sizing
    prev_sec_by_id = {s.section_id: s for s in prev_sizing.sections}
    prev_manual_members = (
        {a.member_id: a for a in prev_sizing.member_assignments if a.manual_override}
        if preserve_manual_overrides
        else {}
    )
    prev_manual_slabs = (
        {s.panel_id: s for s in prev_sizing.slab_assignments if s.manual_override}
        if preserve_manual_overrides
        else {}
    )

    sections: list[SectionDefinition] = []
    section_ids_seen: set[str] = set()
    member_assignments: list[MemberPropertyAssignment] = []
    extra_issues: list[PropertyCheckIssue] = []

    def add_section(sec: SectionDefinition) -> None:
        if sec.section_id not in section_ids_seen:
            sections.append(sec)
            section_ids_seen.add(sec.section_id)

    def calc_beam_dims(length_m: float, min_h: float, min_b: float, span_depth_ratio: float | None = None) -> tuple[float, float]:
        ratio = span_depth_ratio if span_depth_ratio is not None else opts.beam_span_depth_ratio
        h = _round_up(max(min_h, (length_m * 1000.0) / ratio), inc)
        req_b = max(min_b, 0.5 * h)
        if opts.seismic_smrf_zone4:
            req_b = max(req_b, 0.30 * h)
        b = _round_up(req_b, inc)
        return b, h

    primary_beams = [
        m for m in model.members if m.member_type in ("primary_beam", "cantilever_beam", "edge_beam")
    ]
    min_b_primary = 250.0 if opts.seismic_smrf_zone4 else 200.0
    min_h_primary = 400.0 if (opts.seismic_smrf_zone4 and num_stories >= 2) else 350.0
    beam_dim_map = {
        m.member_id: calc_beam_dims(
            m.length_m,
            min_h_primary,
            min_b_primary,
            span_depth_ratio=min(opts.beam_span_depth_ratio, 8.0) if m.member_type == "cantilever_beam" else None,
        )
        for m in primary_beams
    }
    framing_beams_by_node: dict[int, list[tuple[float, float]]] = {}
    for m in primary_beams:
        dims_bh = beam_dim_map[m.member_id]
        framing_beams_by_node.setdefault(m.start_node, []).append(dims_bh)
        framing_beams_by_node.setdefault(m.end_node, []).append(dims_bh)

    # --- 1. Column Preliminary Sizing (tiered by story elevation + optional SCWB pre-sizing) ---
    col_members = [m for m in model.members if m.member_type == "column"]
    if col_members:
        num_tiers = 3 if num_stories >= 4 else (2 if num_stories >= 2 else 1)

        def col_story_index(m) -> int:
            if getattr(m, "is_pedestal", False):
                return 0
            if m.floor_level in level_idx_by_id:
                return min(level_idx_by_id[m.floor_level], num_stories - 1)
            na = node_by_id.get(m.start_node)
            nb = node_by_id.get(m.end_node)
            low_y = min(na.y_m if na else 0.0, nb.y_m if nb else 0.0)
            best_i = min(range(len(levels)), key=lambda i: abs(levels[i].elevation_m - low_y), default=0)
            return min(best_i, num_stories - 1)

        def story_to_tier(s_idx: int) -> int:
            if num_tiers == 1:
                return 0
            return min(num_tiers - 1, int((s_idx * num_tiers) / num_stories))

        tier_members: dict[int, list] = {}
        for m in col_members:
            t_idx = story_to_tier(col_story_index(m))
            tier_members.setdefault(t_idx, []).append(m)

        # Compute practical square column sizes per tier (monotonically non-increasing going upward),
        # then apply local SCWB-aware bumping per framing column + vertical stack propagation.
        min_col = 300.0 if opts.seismic_smrf_zone4 else 250.0
        col_dim: dict[int, float] = {}
        base_col_dim: dict[int, float] = {}
        for t_idx in sorted(tier_members.keys()):
            max_above = max(max(1, num_stories - col_story_index(m)) for m in tier_members[t_idx])
            raw_dim = 250.0 + 35.0 * max_above
            dim = max(min_col, _round_up(raw_dim, inc))
            for m in tier_members[t_idx]:
                base_col_dim[m.member_id] = dim
                col_dim[m.member_id] = dim

        if opts.seismic_smrf_zone4 and opts.scwb_aware_column_sizing and primary_beams:
            max_h_seen = 0.0
            for m in col_members:
                framing_dims = [
                    dims_bh
                    for nid in (m.start_node, m.end_node)
                    for dims_bh in framing_beams_by_node.get(nid, ())
                ]
                if framing_dims:
                    max_b = max(b for b, _ in framing_dims)
                    max_h = max(h for _, h in framing_dims)
                    max_h_seen = max(max_h_seen, max_h)
                    scwb_req = min(800.0, max(max_b, _round_up(0.65 * max_h, inc)))
                    col_dim[m.member_id] = max(col_dim[m.member_id], scwb_req)

            # Group columns into vertical (x, z) stacks and propagate upper requirements downward
            stacks: dict[tuple[int, int], list[tuple[float, int]]] = {}
            for m in col_members:
                na = node_by_id.get(m.start_node)
                nb = node_by_id.get(m.end_node)
                cx = 0.5 * ((na.x_m if na else 0.0) + (nb.x_m if nb else 0.0))
                cz = 0.5 * ((na.z_m if na else 0.0) + (nb.z_m if nb else 0.0))
                top_y = max(na.y_m if na else 0.0, nb.y_m if nb else 0.0)
                stack_key = (int(round(cx / 0.15)), int(round(cz / 0.15)))
                stacks.setdefault(stack_key, []).append((top_y, m.member_id))

            for stack_items in stacks.values():
                stack_items.sort(key=lambda item: -item[0])  # top-to-bottom
                running_max = 0.0
                for _, mid in stack_items:
                    running_max = max(running_max, col_dim[mid])
                    col_dim[mid] = running_max

            bumped_cols = [m.member_id for m in col_members if col_dim[m.member_id] > base_col_dim[m.member_id]]
            if bumped_cols:
                extra_issues.append(
                    PropertyCheckIssue(
                        severity="info",
                        code="SCWB_COLUMN_PRE_SIZED",
                        message=(
                            f"SCWB-aware Zone 4 sizing increased {len(bumped_cols)} framing column(s) "
                            f"up to {int(max(col_dim[mid] for mid in bumped_cols))} mm to balance deep "
                            f"framing girders (max depth {int(max_h_seen)} mm)."
                        ),
                    )
                )

        # Group unique column dimensions descending into C1, C2, C3...
        dim_to_sec_id: dict[float, str] = {}
        for c_counter, dim in enumerate(sorted(set(col_dim.values()), reverse=True), start=1):
            sid = f"C{c_counter}"
            dim_to_sec_id[dim] = sid
            add_section(
                SectionDefinition(
                    section_id=sid,
                    label=f"{sid} ({int(dim)}x{int(dim)})",
                    category="column",
                    width_mm=dim,
                    depth_mm=dim,
                    material_name=mat.name,
                    color_hex=COL_COLORS[(c_counter - 1) % len(COL_COLORS)],
                    cracked_ix=0.70,
                    cracked_iy=0.70,
                    cracked_iz=0.70,
                )
            )

        for m in col_members:
            sid = dim_to_sec_id[col_dim[m.member_id]]
            if m.member_id in prev_manual_members:
                kept = prev_manual_members[m.member_id].model_copy(deep=True)
                if kept.section_id in prev_sec_by_id:
                    add_section(prev_sec_by_id[kept.section_id].model_copy(deep=True))
                member_assignments.append(kept)
            else:
                member_assignments.append(
                    MemberPropertyAssignment(
                        member_id=m.member_id,
                        section_id=sid,
                        beta_angle_deg=0.0,
                        release_start_moment=False,
                        release_end_moment=False,
                        manual_override=False,
                    )
                )

    # 2a. Primary, cantilever & edge beams -> B1, B2, ... (sorted descending by depth, then width)
    if primary_beams:
        unique_dims = sorted(set(beam_dim_map.values()), key=lambda pair: (-pair[1], -pair[0]))
        dim_to_bid: dict[tuple[float, float], str] = {}
        for idx, (b, h) in enumerate(unique_dims, start=1):
            sid = f"B{idx}"
            dim_to_bid[(b, h)] = sid
            add_section(
                SectionDefinition(
                    section_id=sid,
                    label=f"{sid} ({int(b)}x{int(h)})",
                    category="primary_beam",
                    width_mm=b,
                    depth_mm=h,
                    material_name=mat.name,
                    color_hex=PRIMARY_BEAM_COLORS[(idx - 1) % len(PRIMARY_BEAM_COLORS)],
                    cracked_ix=0.35,
                    cracked_iy=0.35,
                    cracked_iz=0.35,
                )
            )
        for m in primary_beams:
            if m.member_id in prev_manual_members:
                kept = prev_manual_members[m.member_id].model_copy(deep=True)
                if m.member_type == "cantilever_beam":
                    kept.release_start_moment = False
                    kept.release_end_moment = False
                if kept.section_id in prev_sec_by_id:
                    add_section(prev_sec_by_id[kept.section_id].model_copy(deep=True))
                member_assignments.append(kept)
            else:
                member_assignments.append(
                    MemberPropertyAssignment(
                        member_id=m.member_id,
                        section_id=dim_to_bid[beam_dim_map[m.member_id]],
                        beta_angle_deg=0.0,
                        release_start_moment=False,
                        release_end_moment=False,
                        manual_override=False,
                    )
                )

    # 2b. Tie beams -> TB1, TB2, ...
    tie_beams = [m for m in model.members if m.member_type == "tie_beam"]
    if tie_beams:
        min_b_tie = 300.0 if opts.seismic_smrf_zone4 else 250.0
        tie_dim_map = {m.member_id: calc_beam_dims(m.length_m, 400.0, min_b_tie) for m in tie_beams}
        unique_ties = sorted(set(tie_dim_map.values()), key=lambda pair: (-pair[1], -pair[0]))
        dim_to_tid: dict[tuple[float, float], str] = {}
        for idx, (b, h) in enumerate(unique_ties, start=1):
            sid = f"TB{idx}"
            dim_to_tid[(b, h)] = sid
            add_section(
                SectionDefinition(
                    section_id=sid,
                    label=f"{sid} ({int(b)}x{int(h)})",
                    category="tie_beam",
                    width_mm=b,
                    depth_mm=h,
                    material_name=mat.name,
                    color_hex=TIE_BEAM_COLORS[(idx - 1) % len(TIE_BEAM_COLORS)],
                    cracked_ix=0.35,
                    cracked_iy=0.35,
                    cracked_iz=0.35,
                )
            )
        for m in tie_beams:
            if m.member_id in prev_manual_members:
                kept = prev_manual_members[m.member_id].model_copy(deep=True)
                if kept.section_id in prev_sec_by_id:
                    add_section(prev_sec_by_id[kept.section_id].model_copy(deep=True))
                member_assignments.append(kept)
            else:
                member_assignments.append(
                    MemberPropertyAssignment(
                        member_id=m.member_id,
                        section_id=dim_to_tid[tie_dim_map[m.member_id]],
                        beta_angle_deg=0.0,
                        release_start_moment=False,
                        release_end_moment=False,
                        manual_override=False,
                    )
                )

    # 2c. Secondary & trimmer beams -> SB1, SB2, ... (pinned if pin_secondary_beams=True)
    sec_beams = [m for m in model.members if m.member_type in ("secondary_beam", "trimmer_beam")]
    if sec_beams:
        min_b_sec = 250.0 if opts.seismic_smrf_zone4 else 200.0
        sec_dim_map = {m.member_id: calc_beam_dims(m.length_m, 350.0, min_b_sec) for m in sec_beams}
        unique_secs = sorted(set(sec_dim_map.values()), key=lambda pair: (-pair[1], -pair[0]))
        dim_to_sbid: dict[tuple[float, float], str] = {}
        for idx, (b, h) in enumerate(unique_secs, start=1):
            sid = f"SB{idx}"
            dim_to_sbid[(b, h)] = sid
            add_section(
                SectionDefinition(
                    section_id=sid,
                    label=f"{sid} ({int(b)}x{int(h)})",
                    category="secondary_beam",
                    width_mm=b,
                    depth_mm=h,
                    material_name=mat.name,
                    color_hex=SEC_BEAM_COLORS[(idx - 1) % len(SEC_BEAM_COLORS)],
                    cracked_ix=0.35,
                    cracked_iy=0.35,
                    cracked_iz=0.35,
                )
            )
        for m in sec_beams:
            if m.member_id in prev_manual_members:
                kept = prev_manual_members[m.member_id].model_copy(deep=True)
                if kept.section_id in prev_sec_by_id:
                    add_section(prev_sec_by_id[kept.section_id].model_copy(deep=True))
                member_assignments.append(kept)
            else:
                rel_s, rel_e = _resolve_beam_releases(
                    m, model, opts.pin_secondary_beams, floating_tip_nodes
                )
                member_assignments.append(
                    MemberPropertyAssignment(
                        member_id=m.member_id,
                        section_id=dim_to_sbid[sec_dim_map[m.member_id]],
                        beta_angle_deg=0.0,
                        release_start_moment=rel_s,
                        release_end_moment=rel_e,
                        manual_override=False,
                    )
                )

    member_assignments.sort(key=lambda a: a.member_id)

    # --- 3. Slab Panel Preliminary Thickness ---
    include_roof_slab = bool(getattr(model.options, "include_roof_slab", False))
    raw_slabs: list[tuple[str, str, float, float, bool]] = []
    for panel in model.slab_panels:
        if not include_roof_slab and _is_roof_framing_level_id(panel.floor_level):
            continue
        if panel.slab_action == "void":
            raw_slabs.append((panel.panel_id, panel.floor_level, 0.0, 0.0, True))
        elif panel.slab_action == "one_way":
            short_mm = min(panel.lx_m, panel.ly_m) * 1000.0
            min_code = round(max(100.0, short_mm / 20.0), 1)
            t_mm = max(125.0, float(math.ceil(min_code / 10.0) * 10.0))
            raw_slabs.append((panel.panel_id, panel.floor_level, t_mm, min_code, False))
        else:
            perim_mm = 2.0 * (panel.lx_m + panel.ly_m) * 1000.0
            min_code = round(max(100.0, perim_mm / 180.0), 1)
            t_mm = max(125.0, float(math.ceil(min_code / 10.0) * 10.0))
            raw_slabs.append((panel.panel_id, panel.floor_level, t_mm, min_code, False))

    unique_slab_t = sorted({t for _, _, t, _, is_void in raw_slabs if not is_void})
    t_to_tag = {t: f"S{idx}" for idx, t in enumerate(unique_slab_t, start=1)}

    slab_assignments: list[SlabPropertyAssignment] = []
    for panel_id, floor_level, t_mm, min_code, is_void in raw_slabs:
        if panel_id in prev_manual_slabs:
            kept_slab = prev_manual_slabs[panel_id].model_copy(deep=True)
            kept_slab.min_code_thickness_mm = min_code
            slab_assignments.append(kept_slab)
        else:
            slab_assignments.append(
                SlabPropertyAssignment(
                    panel_id=panel_id,
                    floor_level=floor_level,
                    slab_tag="VOID" if is_void else t_to_tag[t_mm],
                    thickness_mm=t_mm,
                    min_code_thickness_mm=min_code,
                    manual_override=False,
                )
            )

    sizing_state = MemberSizingState(
        generated_at=_utc_now(),
        material=mat,
        options=opts,
        sections=sections,
        member_assignments=member_assignments,
        slab_assignments=slab_assignments,
        validation_issues=[],
        engineer_approved=False,
    )

    temp_project = project.model_copy(update={"member_sizing": sizing_state})
    sizing_state.validation_issues = validate_member_sizing(temp_project) + extra_issues

    # --- 4. Preliminary Retaining Wall Sizing (synchronized with Module 06/08) ---
    rw_inputs = project.analysis_design.retaining_wall_inputs
    if rw_inputs:
        from ..design.retaining_wall import design_retaining_wall

        for rw in rw_inputs:
            h_ret = max(float(rw.retained_height_m), 0.5)
            prelim_base_w = max(1.20, round(math.ceil((0.60 * h_ret) * 10.0) / 10.0, 2))
            prelim_toe_w = round(max(0.30, 0.25 * prelim_base_w), 2)
            prelim_stem_t = _round_up(max(250.0, h_ret * 100.0), 50.0)
            prelim_base_t = _round_up(max(300.0, prelim_stem_t + 50.0), 50.0)

            if preserve_manual_overrides:
                if rw.base_width_m < prelim_base_w:
                    rw.base_width_m = prelim_base_w
                if rw.toe_width_m < prelim_toe_w:
                    rw.toe_width_m = prelim_toe_w
                if rw.stem_thickness_mm < prelim_stem_t:
                    rw.stem_thickness_mm = prelim_stem_t
                if rw.base_thickness_mm < prelim_base_t:
                    rw.base_thickness_mm = prelim_base_t
            else:
                rw.base_width_m = prelim_base_w
                rw.toe_width_m = prelim_toe_w
                rw.stem_thickness_mm = prelim_stem_t
                rw.base_thickness_mm = prelim_base_t

        project.analysis_design.retaining_wall_designs = [
            design_retaining_wall(temp_project, rw) for rw in rw_inputs
        ]

    return sizing_state


def ensure_all_members_sized(project: ProjectState) -> bool:
    """
    Guarantee every analytical member in project.structural_model.members (including
    beams added manually in Module 03 after running Module 04/05) has a valid section
    definition and MemberPropertyAssignment in project.member_sizing.
    Returns True if any missing assignment or default section was created.
    """
    model = project.structural_model
    if not model.members:
        return False

    sizing = project.member_sizing
    mat = sizing.material
    if mat.ec_kn_m2 <= 0:
        mat.ec_kn_m2 = compute_ec_kn_m2(mat.fc_mpa)
    opts = sizing.options

    sec_by_id = {s.section_id: s for s in sizing.sections}
    asgn_by_mid = {a.member_id: a for a in sizing.member_assignments}
    changed = False

    def _find_or_create_default_section(member_type: str) -> str:
        nonlocal changed
        if member_type == "column":
            existing = next((s for s in sizing.sections if s.category == "column"), None)
            if existing is not None:
                return existing.section_id
            sid = "C-AUTO"
            if sid not in sec_by_id:
                dim = 350.0 if opts.seismic_smrf_zone4 else 300.0
                sec = SectionDefinition(
                    section_id=sid,
                    label=f"{sid} ({int(dim)}x{int(dim)})",
                    category="column",
                    width_mm=dim,
                    depth_mm=dim,
                    material_name=mat.name,
                    color_hex=COL_COLORS[0],
                    cracked_ix=0.70,
                    cracked_iy=0.70,
                    cracked_iz=0.70,
                )
                sizing.sections.append(sec)
                sec_by_id[sid] = sec
                changed = True
            return sid

        if member_type == "tie_beam":
            existing = next((s for s in sizing.sections if s.category == "tie_beam"), None)
            if existing is not None:
                return existing.section_id
            sid = "TB-AUTO"
            if sid not in sec_by_id:
                b = 300.0 if opts.seismic_smrf_zone4 else 250.0
                h = 400.0
                sec = SectionDefinition(
                    section_id=sid,
                    label=f"{sid} ({int(b)}x{int(h)})",
                    category="tie_beam",
                    width_mm=b,
                    depth_mm=h,
                    material_name=mat.name,
                    color_hex=TIE_BEAM_COLORS[0],
                    cracked_ix=0.35,
                    cracked_iy=0.35,
                    cracked_iz=0.35,
                )
                sizing.sections.append(sec)
                sec_by_id[sid] = sec
                changed = True
            return sid

        if member_type in ("secondary_beam", "trimmer_beam"):
            existing = next((s for s in sizing.sections if s.category == "secondary_beam"), None)
            if existing is not None:
                return existing.section_id
            sid = "SB-AUTO"
            if sid not in sec_by_id:
                b = 250.0 if opts.seismic_smrf_zone4 else 200.0
                h = 350.0
                sec = SectionDefinition(
                    section_id=sid,
                    label=f"{sid} ({int(b)}x{int(h)})",
                    category="secondary_beam",
                    width_mm=b,
                    depth_mm=h,
                    material_name=mat.name,
                    color_hex=SEC_BEAM_COLORS[0],
                    cracked_ix=0.35,
                    cracked_iy=0.35,
                    cracked_iz=0.35,
                )
                sizing.sections.append(sec)
                sec_by_id[sid] = sec
                changed = True
            return sid

        # primary_beam (default)
        existing = next((s for s in sizing.sections if s.category == "primary_beam"), None)
        if existing is not None:
            return existing.section_id
        sid = "B-AUTO"
        if sid not in sec_by_id:
            b = 250.0 if opts.seismic_smrf_zone4 else 200.0
            h = 400.0
            sec = SectionDefinition(
                section_id=sid,
                label=f"{sid} ({int(b)}x{int(h)})",
                category="primary_beam",
                width_mm=b,
                depth_mm=h,
                material_name=mat.name,
                color_hex=PRIMARY_BEAM_COLORS[0],
                cracked_ix=0.35,
                cracked_iy=0.35,
                cracked_iz=0.35,
            )
            sizing.sections.append(sec)
            sec_by_id[sid] = sec
            changed = True
        return sid

    floating_tip_nodes = _floating_tip_node_ids(model)
    for m in model.members:
        existing_asgn = asgn_by_mid.get(m.member_id)
        if existing_asgn is not None and existing_asgn.section_id in sec_by_id:
            continue
        sec_id = _find_or_create_default_section(m.member_type)
        rel_s, rel_e = _resolve_beam_releases(
            m, model, opts.pin_secondary_beams, floating_tip_nodes
        )
        new_asgn = MemberPropertyAssignment(
            member_id=m.member_id,
            section_id=sec_id,
            beta_angle_deg=0.0,
            release_start_moment=rel_s,
            release_end_moment=rel_e,
            manual_override=False,
        )
        if existing_asgn is not None:
            sizing.member_assignments = [
                new_asgn if a.member_id == m.member_id else a for a in sizing.member_assignments
            ]
        else:
            sizing.member_assignments.append(new_asgn)
        asgn_by_mid[m.member_id] = new_asgn
        changed = True

    if changed:
        sizing.member_assignments.sort(key=lambda a: a.member_id)
        if sizing.generated_at is None:
            sizing.generated_at = _utc_now()
    return changed
