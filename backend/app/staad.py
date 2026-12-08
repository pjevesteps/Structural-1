import math
from pathlib import Path
import re
from .models import (
    AnalyticalMember,
    AnalyticalNode,
    BeamDistributedLoad,
    ProjectState,
    StrapFootingDesign,
)
from .geometry import build_node_map

_SOIL_STYP = {"SA": 1, "SB": 2, "SC": 3, "SD": 4, "SE": 5}

_COMBO_CASE_ID = {
    "EX+": 1,
    "EX-": 2,
    "EZ+": 3,
    "EZ-": 4,
    "WX+": 5,
    "WX-": 6,
    "WZ+": 7,
    "WZ-": 8,
    "DL": 9,
    "LL": 10,
    "LR": 11,
}


def _safe_group_name(prefix: str, label: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "_", label.upper()).strip("_")
    return f"{prefix}{slug or 'GROUP'}"


def _wrap_staad_ids(
    ids: list[int],
    prefix: str = "",
    suffix: str = "",
    max_len: int = 72,
) -> list[str]:
    """
    Format a STAAD.Pro member/joint ID command with '-' line continuations
    whenever a line would exceed max_len (72) characters.
    """
    tokens = [str(x) for x in ids]
    if not tokens:
        return []

    lines: list[str] = []
    cur = prefix.rstrip()

    for tok in tokens:
        candidate = f"{cur} {tok}" if cur else tok
        # Leave 2 chars room for trailing ' -' when more tokens or suffix may follow
        if cur and len(candidate) > max_len - 2:
            lines.append(f"{cur} -")
            cur = tok
        else:
            cur = candidate

    if suffix:
        cand_with_suffix = f"{cur} {suffix}" if cur else suffix
        if cur and len(cand_with_suffix) > max_len:
            lines.append(f"{cur} -")
            lines.append(suffix)
        else:
            lines.append(cand_with_suffix)
    elif cur:
        lines.append(cur)

    return lines


def _wrap_staad_tokens(tokens: list[str], max_len: int = 72) -> list[str]:
    """Wrap arbitrary STAAD token list onto lines <= max_len using '-' continuations."""
    if not tokens:
        return []
    lines: list[str] = []
    cur = ""
    for tok in tokens:
        cand = f"{cur} {tok}" if cur else tok
        if cur and len(cand) > max_len - 2:
            lines.append(f"{cur} -")
            cur = tok
        else:
            cur = cand
    if cur:
        lines.append(cur)
    return lines


def _format_member_loads_block(
    loads: list[BeamDistributedLoad],
    scale: float = 1.0,
    member_len_by_id: dict[int, float] | None = None,
) -> list[str]:
    """
    Group identical UNI / TRAP member loads cleanly with 72-char wrapping.
    Clamps all TRAP (and partial UNI) distances strictly inside each member's 3-decimal
    STAAD Euclidean length (d2 <= floor((L_actual - 0.001)*1000)/1000) and only groups
    members whose L_actual >= d2 + 0.001 so STAAD never emits TRAP LOAD BEYOND MEMBER LENGTH.
    """
    if not loads or abs(scale) <= 1e-6:
        return []
    grouped: dict[str, list[int]] = {}
    for ld in loads:
        w1 = ld.w1_kn_m * scale
        w2 = ld.w2_kn_m * scale
        l_actual = member_len_by_id.get(ld.member_id) if member_len_by_id else None

        if ld.load_shape == "UNI":
            if abs(ld.d1_m) <= 1e-4 and abs(ld.d2_m) <= 1e-4:
                spec = f"UNI GY {w1:.3f}"
            else:
                d1, d2 = round(ld.d1_m, 3), round(ld.d2_m, 3)
                if l_actual is not None:
                    max_d2 = math.floor((l_actual - 0.001) * 1000.0) / 1000.0
                    d1 = max(0.0, min(d1, max(0.0, round(l_actual - 0.002, 3))))
                    d2 = min(d2, max_d2)
                    if d2 - d1 < 0.005 or l_actual < d2 + 0.001 - 1e-9:
                        continue
                spec = f"UNI GY {w1:.3f} {d1:.3f} {d2:.3f}"
        else:
            d1, d2 = round(ld.d1_m, 3), round(ld.d2_m, 3)
            if l_actual is not None:
                max_d2 = math.floor((l_actual - 0.001) * 1000.0) / 1000.0
                d1 = max(0.0, min(d1, max(0.0, round(l_actual - 0.002, 3))))
                d2 = min(d2, max_d2)
                if d2 - d1 < 0.005 or l_actual < d2 + 0.001 - 1e-9:
                    continue
            spec = f"TRAP GY {w1:.3f} {w2:.3f} {d1:.3f} {d2:.3f}"
        grouped.setdefault(spec, []).append(ld.member_id)

    if not grouped:
        return []

    out: list[str] = ["MEMBER LOAD"]
    for spec, mids in grouped.items():
        # Preserve multiplicity if a member receives identical loads from adjacent panels
        counts: dict[int, int] = {}
        for mid in mids:
            counts[mid] = counts.get(mid, 0) + 1
        max_mult = max(counts.values())
        for layer in range(1, max_mult + 1):
            layer_mids = sorted(mid for mid, c in counts.items() if c >= layer)
            out.extend(_wrap_staad_ids(layer_mids, suffix=spec))
    return out


def _explicit_strap_support_map(
    project: ProjectState,
    node_by_id: dict[int, AnalyticalNode],
) -> dict[tuple[int, int], StrapFootingDesign]:
    """Map sorted support node-ID pairs to any explicit StrapFootingDesign linking them."""
    strap_designs = project.analysis_design.strap_footing_designs
    if not strap_designs:
        return {}
    support_nodes = [n for n in node_by_id.values() if n.is_support]

    def _resolve_sup(nid: int) -> AnalyticalNode | None:
        cand = node_by_id.get(nid)
        if cand is not None and cand.is_support:
            return cand
        if cand is not None and support_nodes:
            near = min(
                (n for n in support_nodes if math.hypot(n.x_m - cand.x_m, n.z_m - cand.z_m) <= 0.25),
                key=lambda n: math.hypot(n.x_m - cand.x_m, n.z_m - cand.z_m),
                default=None,
            )
            if near is not None:
                return near
        return None

    out: dict[tuple[int, int], StrapFootingDesign] = {}
    for sf in strap_designs:
        na = _resolve_sup(sf.exterior_node_id)
        nb = _resolve_sup(sf.interior_node_id)
        if na is None or nb is None or na.node_id == nb.node_id:
            continue
        pair = (min(na.node_id, nb.node_id), max(na.node_id, nb.node_id))
        out[pair] = sf
    return out


def _is_support_level_beam(m: AnalyticalMember, node_by_id: dict[int, AnalyticalNode]) -> bool:
    """Return True if a non-column member connects two support nodes at foundation elevation."""
    if m.member_type == "column":
        return False
    na = node_by_id.get(m.start_node)
    nb = node_by_id.get(m.end_node)
    if na is None or nb is None:
        return False
    return bool(na.is_support and nb.is_support and abs(na.y_m - nb.y_m) <= 0.15)


def _append_phase5_loads(
    lines: list[str],
    project: ProjectState,
    export_members: list[AnalyticalMember] | None = None,
) -> None:
    """Append Phase 5 NSCP 2015 reference mass loads, diaphragms, UBC/explicit seismic, wind, gravity, and combos."""
    model = project.structural_model
    members_to_use = export_members if export_members is not None else model.members
    lg = project.load_generation
    seis = lg.seismic
    seis_sum = lg.seismic_summary
    wind_sum = lg.wind_summary
    opts = lg.options

    levels = sorted(project.levels, key=lambda lv: lv.elevation_m)
    base_elev = levels[0].elevation_m if levels else min(n.y_m for n in model.nodes)
    elevated_levels = [lv for lv in levels if lv.elevation_m > base_elev + 1e-4]
    valid_mids = {m.member_id for m in members_to_use}

    # Exact Euclidean length computed from 3-decimal STAAD JOINT COORDINATES
    node_3dp = {n.node_id: (round(n.x_m, 3), round(n.y_m, 3), round(n.z_m, 3)) for n in model.nodes}
    member_len_3dp: dict[int, float] = {}
    for m in members_to_use:
        pa = node_3dp.get(m.start_node)
        pb = node_3dp.get(m.end_node)
        if pa and pb:
            member_len_3dp[m.member_id] = math.sqrt(
                (pb[0] - pa[0]) ** 2 + (pb[1] - pa[1]) ** 2 + (pb[2] - pa[2]) ** 2
            )
        else:
            member_len_3dp[m.member_id] = m.length_m

    dl_loads = [b for b in lg.beam_loads if b.load_case == "DL" and b.member_id in valid_mids]
    ll_loads = [b for b in lg.beam_loads if b.load_case == "LL" and b.member_id in valid_mids]
    lr_loads = [b for b in lg.beam_loads if b.load_case == "LR" and b.member_id in valid_mids]

    # 1. DEFINE REFERENCE LOADS (must precede FLOOR DIAPHRAGM & DEFINE UBC LOAD for mass modeling)
    lines.append("DEFINE REFERENCE LOADS")
    lines.append("LOAD R1 LOADTYPE Dead TITLE REF DEAD MASS (DL)")
    lines.append("SELFWEIGHT Y -1.0")
    lines.extend(_format_member_loads_block(dl_loads, member_len_by_id=member_len_3dp))
    if seis.live_load_seismic_fraction > 1e-6 and ll_loads:
        lines.append("LOAD R2 LOADTYPE Live TITLE REF LIVE MASS (LL)")
        lines.extend(
            _format_member_loads_block(
                ll_loads,
                scale=seis.live_load_seismic_fraction,
                member_len_by_id=member_len_3dp,
            )
        )
    lines.append("END DEFINE REFERENCE LOADS")

    # 2. Rigid Floor Diaphragms (strictly AFTER END DEFINE REFERENCE LOADS, excluding supported nodes)
    if opts.include_rigid_diaphragm and elevated_levels:
        dia_lines: list[str] = []
        dia_idx = 1
        for lv in elevated_levels:
            all_at_y = [n for n in model.nodes if abs(n.y_m - lv.elevation_m) <= 0.05]
            lvl_nodes = [n for n in all_at_y if not n.floor_level.startswith("FTG_")]
            has_excluded_at_y = any(
                n.is_support or n.support_type != "NONE" or n.floor_level.startswith("FTG_")
                for n in all_at_y
            )
            unsupported_ids = sorted(
                n.node_id for n in lvl_nodes if not n.is_support and n.support_type == "NONE"
            )
            if len(unsupported_ids) < 2:
                continue
            if has_excluded_at_y:
                dia_lines.extend(
                    _wrap_staad_ids(
                        unsupported_ids,
                        prefix=f"DIA {dia_idx} TYPE RIG HEI {lv.elevation_m:.3f} JOI",
                    )
                )
            else:
                dia_lines.append(f"DIA {dia_idx} TYPE RIG HEI {lv.elevation_m:.3f}")
            dia_idx += 1
        if dia_lines:
            lines.append("FLOOR DIAPHRAGM")
            lines.extend(dia_lines)

    # 3. DEFINE UBC LOAD (parameters only; seismic mass comes from Reference Load R1/R2 to avoid double-counting)
    if seis.staad_seismic_method == "ubc_auto" and seis_sum is not None:
        styp = _SOIL_STYP.get(seis.soil_profile, 4)
        period_t = max(seis_sum.period_t_sec, 0.05)
        if seis.use_method_b_period:
            px_t = max(seis.computed_rayleigh_tx_sec or period_t, 0.05)
            pz_t = max(seis.computed_rayleigh_tz_sec or period_t, 0.05)
        else:
            px_t = period_t
            pz_t = period_t
        lines.append("DEFINE UBC LOAD")
        lines.append(
            f"ZONE {seis_sum.z_factor:.2f} I {seis.importance_factor_i:.2f} "
            f"RWX {seis.r_factor_x:.2f} RWZ {seis.r_factor_z:.2f} STYP {styp} -"
        )
        lines.append(
            f"NA {seis_sum.na:.3f} NV {seis_sum.nv:.3f} CT {seis.ct_coeff:.4f} "
            f"PX {px_t:.3f} PZ {pz_t:.3f}"
        )

    # 4. Primary Load Cases — SEISMIC FIRST (STAAD-safe ordering)
    seismic_specs = [
        (1, "SEISMIC +X (NSCP 2015)", "X", 1.0),
        (2, "SEISMIC -X (NSCP 2015)", "X", -1.0),
        (3, "SEISMIC +Z (NSCP 2015)", "Z", 1.0),
        (4, "SEISMIC -Z (NSCP 2015)", "Z", -1.0),
    ]
    for cid, title, axis, sign in seismic_specs:
        lines.append(f"LOAD {cid} LOADTYPE Seismic TITLE {title}")
        if seis.staad_seismic_method == "ubc_auto":
            lines.append(f"UBC LOAD {axis} {sign:.1f}")
            lines.append("PERFORM ANALYSIS")
            lines.append("CHANGE")
        else:
            if seis_sum is not None and seis_sum.stories:
                joint_lines: list[str] = []
                for st in seis_sum.stories:
                    story_nodes = sorted(
                        n.node_id
                        for n in model.nodes
                        if not n.floor_level.startswith("FTG_")
                        and not n.is_support
                        and n.support_type == "NONE"
                        and abs(n.y_m - st.elevation_m) <= 0.15
                    )
                    if not story_nodes:
                        continue
                    total_f = (st.fx_kn if axis == "X" else st.fz_kn) * sign
                    if abs(total_f) <= 1e-6:
                        continue
                    f_per = total_f / len(story_nodes)
                    joint_lines.extend(
                        _wrap_staad_ids(story_nodes, suffix=f"F{axis} {f_per:.3f}")
                    )
                if joint_lines:
                    lines.append("JOINT LOAD")
                    lines.extend(joint_lines)

    # 5. Wind Primary Load Cases (5..8) — distributed to windward perimeter nodes per story
    wind_specs = [
        (5, "WX+", "WIND +X (NSCP 2015)", "X", 1.0),
        (6, "WX-", "WIND -X (NSCP 2015)", "X", -1.0),
        (7, "WZ+", "WIND +Z (NSCP 2015)", "Z", 1.0),
        (8, "WZ-", "WIND -Z (NSCP 2015)", "Z", -1.0),
    ]
    for cid, w_case, title, axis, sign in wind_specs:
        lines.append(f"LOAD {cid} LOADTYPE Wind TITLE {title}")
        if wind_sum is not None and wind_sum.stories:
            joint_lines = []
            for st in wind_sum.stories:
                story_nodes = [
                    n
                    for n in model.nodes
                    if not n.floor_level.startswith("FTG_") and abs(n.y_m - st.elevation_m) <= 0.15
                ]
                if not story_nodes:
                    continue
                total_f = (st.fx_kn if axis == "X" else st.fz_kn) * sign
                if abs(total_f) <= 1e-6:
                    continue
                if axis == "X":
                    target_coord = (
                        min(n.x_m for n in story_nodes)
                        if sign > 0
                        else max(n.x_m for n in story_nodes)
                    )
                    face_nids = sorted(
                        n.node_id for n in story_nodes if abs(n.x_m - target_coord) <= 0.25
                    )
                else:
                    target_coord = (
                        min(n.z_m for n in story_nodes)
                        if sign > 0
                        else max(n.z_m for n in story_nodes)
                    )
                    face_nids = sorted(
                        n.node_id for n in story_nodes if abs(n.z_m - target_coord) <= 0.25
                    )
                if not face_nids:
                    face_nids = sorted(n.node_id for n in story_nodes)
                f_per = total_f / len(face_nids)
                joint_lines.extend(_wrap_staad_ids(face_nids, suffix=f"F{axis} {f_per:.3f}"))
            if joint_lines:
                lines.append("JOINT LOAD")
                lines.extend(joint_lines)
        w_member_loads = [b for b in lg.beam_loads if b.load_case == w_case and b.member_id in valid_mids]
        if w_member_loads:
            lines.extend(_format_member_loads_block(w_member_loads, member_len_by_id=member_len_3dp))

    # 6. Gravity Primary Load Cases (9: DL via Reference Load R1, 10: LL, 11: LR)
    lines.append("LOAD 9 LOADTYPE Dead TITLE DEAD LOAD (DL)")
    lines.append("REFERENCE LOAD")
    lines.append("R1 1.0")

    lines.append("LOAD 10 LOADTYPE Live TITLE FLOOR LIVE LOAD (LL)")
    ll_block = _format_member_loads_block(ll_loads, member_len_by_id=member_len_3dp)
    if ll_block:
        lines.extend(ll_block)
    else:
        lines.append("* No floor live loads assigned")

    lines.append("LOAD 11 LOADTYPE Roof Live TITLE ROOF LIVE LOAD (LR)")
    lr_block = _format_member_loads_block(lr_loads, member_len_by_id=member_len_3dp)
    if lr_block:
        lines.extend(lr_block)
    else:
        lines.append("* No roof live loads assigned")

    # 6. Load Combinations (LRFD 101+ & ASD 201+)
    for combo in lg.combinations:
        pair_tokens: list[str] = []
        for key, factor in combo.factors.items():
            ref_id = _COMBO_CASE_ID.get(key)
            if ref_id is not None and abs(factor) > 1e-6:
                pair_tokens.append(f"{ref_id} {factor:.3f}")
        if not pair_tokens:
            continue
        if opts.use_repeat_load_combos or seis.use_pdelta:
            lines.append(f"LOAD {combo.combo_id} LOADTYPE None TITLE {combo.name}")
            lines.append("REPEAT LOAD")
            lines.extend(_wrap_staad_tokens(pair_tokens))
        else:
            lines.append(f"LOAD COMB {combo.combo_id} {combo.name}")
            lines.extend(_wrap_staad_tokens(pair_tokens))

    # 7. Analysis Trailer & Readable .anl Output Tables for Module 06 Bridge
    if lg.seismic.use_pdelta:
        lines.append(f"PDELTA {lg.seismic.pdelta_iterations} ANALYSIS PRINT STATICS CHECK")
    else:
        lines.append("PERFORM ANALYSIS PRINT STATICS CHECK")
    lines.append("LOAD LIST ALL")
    lines.append("PRINT SUPPORT REACTIONS")
    lines.append("PRINT JOINT DISPLACEMENTS")
    lines.append("PRINT MEMBER FORCES")

    # 8. Phase 6: ACI / NSCP Concrete Design Block (optional, enabled by default)
    ad_params = project.analysis_design.params
    if ad_params.include_staad_concrete_design:
        mat = project.member_sizing.material
        beam_ids = sorted(
            m.member_id
            for m in members_to_use
            if m.member_type in ("primary_beam", "secondary_beam", "tie_beam", "trimmer_beam", "cantilever_beam", "edge_beam")
        )
        col_ids = sorted(m.member_id for m in members_to_use if m.member_type == "column")
        max_bar_m = max(ad_params.main_bar_dia_beam_mm, ad_params.main_bar_dia_col_mm) / 1000.0
        min_bar_m = min(ad_params.main_bar_dia_beam_mm, ad_params.main_bar_dia_col_mm) / 1000.0

        lines.append("START CONCRETE DESIGN")
        lines.append("CODE ACI")
        lines.append(f"FC {mat.fc_mpa * 1000.0:.0f} ALL")
        lines.append(f"FYMAIN {mat.fy_main_mpa * 1000.0:.0f} ALL")
        lines.append(f"FYSEC {mat.fy_tie_mpa * 1000.0:.0f} ALL")
        lines.append(f"MAXMAIN {max_bar_m:.3f} ALL")
        lines.append(f"MINMAIN {min_bar_m:.3f} ALL")
        lines.append("TRACK 1 ALL")
        if beam_ids:
            lines.extend(_wrap_staad_ids(beam_ids, prefix="DESIGN BEAM"))
        if col_ids:
            lines.extend(_wrap_staad_ids(col_ids, prefix="DESIGN COLUMN"))
        lines.append("END CONCRETE DESIGN")


def write_staad_preview(project: ProjectState, destination: Path):
    """
    Write STAAD.Pro .std file with real newlines and 72-character '-' line continuations.
    - When Phase 5 load_generation is populated (with Phase 3 + Phase 4), emits complete
      analysis-ready STAAD.Pro input including FLOOR DIAPHRAGM, DEFINE UBC LOAD, Seismic/Wind/
      Gravity primary cases, LRFD/ASD LOAD COMB or REPEAT LOAD, and PERFORM ANALYSIS PRINT STATICS CHECK.
    - When Phase 4 member_sizing is populated without loads, emits geometry + material/sections/
      cracked modifiers/releases + supports.
    - When Phase 3 structural_model is populated without sizing, emits Phase 3 geometry + groups + supports.
    - Falls back cleanly to Phase 1 column/beam mapping when structural_model is empty.
    """
    model = project.structural_model
    sizing = project.member_sizing
    lg = project.load_generation
    has_sizing = bool(
        model.nodes
        and model.members
        and sizing.sections
        and sizing.member_assignments
    )
    has_loads = bool(has_sizing and lg.generated_at is not None)

    if model.nodes and model.members:
        node_by_id = {n.node_id: n for n in model.nodes}
        strap_map = _explicit_strap_support_map(project, node_by_id)
        allow_auto_base_ties = bool(model.options.include_base_tie_beams)

        export_members: list[AnalyticalMember] = []
        for m in model.members:
            pair = (min(m.start_node, m.end_node), max(m.start_node, m.end_node))
            if (
                not allow_auto_base_ties
                and _is_support_level_beam(m, node_by_id)
                and pair not in strap_map
                and not m.manual_override
            ):
                continue
            export_members.append(m)

        exported_pairs = {(min(m.start_node, m.end_node), max(m.start_node, m.end_node)) for m in export_members}
        next_mid = max((m.member_id for m in export_members), default=0) + 1
        synth_strap_specs: dict[int, StrapFootingDesign] = {}
        for pair, sf in sorted(strap_map.items()):
            if pair in exported_pairs:
                continue
            na, nb = node_by_id[pair[0]], node_by_id[pair[1]]
            dist_strap = round(
                math.sqrt((nb.x_m - na.x_m) ** 2 + (nb.y_m - na.y_m) ** 2 + (nb.z_m - na.z_m) ** 2),
                4,
            )
            if dist_strap < 0.05:
                continue
            export_members.append(
                AnalyticalMember(
                    member_id=next_mid,
                    start_node=pair[0],
                    end_node=pair[1],
                    member_type="tie_beam",
                    floor_level=na.floor_level,
                    grid_ref=sf.strap_id,
                    length_m=dist_strap,
                    manual_override=True,
                )
            )
            synth_strap_specs[next_mid] = sf
            exported_pairs.add(pair)
            next_mid += 1

        lines = ["STAAD SPACE", "UNIT METER KN", "JOINT COORDINATES"]
        for n in sorted(model.nodes, key=lambda x: x.node_id):
            lines.append(f"{n.node_id} {n.x_m:.3f} {n.y_m:.3f} {n.z_m:.3f};")

        lines.append("MEMBER INCIDENCES")
        for m in sorted(export_members, key=lambda x: x.member_id):
            lines.append(f"{m.member_id} {m.start_node} {m.end_node};")

        # Member groups
        strap_member_ids = sorted(
            m.member_id
            for m in export_members
            if (min(m.start_node, m.end_node), max(m.start_node, m.end_node)) in strap_map
        )
        strap_member_set = set(strap_member_ids)
        col_ids = sorted(m.member_id for m in export_members if m.member_type == "column")
        beam_ids = sorted(
            m.member_id
            for m in export_members
            if m.member_type in ("primary_beam", "secondary_beam", "trimmer_beam", "cantilever_beam", "edge_beam")
        )
        tie_ids = sorted(
            m.member_id
            for m in export_members
            if m.member_type == "tie_beam" and m.member_id not in strap_member_set
        )

        level_groups: dict[str, list[int]] = {}
        for m in sorted(export_members, key=lambda x: x.member_id):
            if m.floor_level:
                level_groups.setdefault(m.floor_level, []).append(m.member_id)

        sec_by_id = {s.section_id: s for s in sizing.sections}
        valid_mids = {m.member_id for m in export_members}
        section_member_map: dict[str, list[int]] = {}
        assigned_mids: set[int] = set()
        if has_sizing:
            for asgn in sorted(sizing.member_assignments, key=lambda a: a.member_id):
                if asgn.member_id in valid_mids and asgn.section_id in sec_by_id:
                    section_member_map.setdefault(asgn.section_id, []).append(asgn.member_id)
                    assigned_mids.add(asgn.member_id)

        if col_ids or beam_ids or tie_ids or strap_member_ids or level_groups or section_member_map:
            lines.append("START GROUP DEFINITION")
            lines.append("MEMBER")
            if col_ids:
                lines.extend(_wrap_staad_ids(col_ids, prefix="_COLUMNS"))
            if beam_ids:
                lines.extend(_wrap_staad_ids(beam_ids, prefix="_BEAMS"))
            if tie_ids:
                lines.extend(_wrap_staad_ids(tie_ids, prefix="_TIE_BEAMS"))
            if strap_member_ids:
                lines.extend(_wrap_staad_ids(strap_member_ids, prefix="_STRAP_BEAMS"))
            for lvl_name, mids in level_groups.items():
                lines.extend(_wrap_staad_ids(mids, prefix=_safe_group_name("_LVL_", lvl_name)))
            if has_sizing:
                for sec in sizing.sections:
                    mids = section_member_map.get(sec.section_id, [])
                    if mids:
                        lines.extend(_wrap_staad_ids(mids, prefix=_safe_group_name("_SEC_", sec.section_id)))
            lines.append("END GROUP DEFINITION")

        # Phase 4: Material, Section Properties, Constants/Beta, Cracked Modifiers, Releases
        if has_sizing:
            mat = sizing.material
            mat_name = re.sub(r"[^A-Za-z0-9_]+", "_", (mat.name or "CONCRETE").upper()).strip("_") or "CONCRETE"
            lines.append("DEFINE MATERIAL START")
            lines.append(f"ISOTROPIC {mat_name}")
            lines.append(f"E {mat.ec_kn_m2:.2f}")
            lines.append(f"POISSON {mat.poisson:.3f}")
            lines.append(f"DENSITY {mat.density_kn_m3:.3f}")
            lines.append(f"ALPHA {mat.alpha:.1e}")
            lines.append(f"DAMP {mat.damp:.3f}")
            lines.append("TYPE CONCRETE")
            lines.append(f"STRENGTH FCU {mat.fc_mpa * 1000.0:.1f}")
            lines.append("END DEFINE MATERIAL")

            lines.append("MEMBER PROPERTY")
            for sec in sizing.sections:
                mids = section_member_map.get(sec.section_id, [])
                if not mids:
                    continue
                yd_m = sec.depth_mm / 1000.0
                zd_m = sec.width_mm / 1000.0
                lines.append(f"* Section {sec.section_id}: {sec.width_mm:.0f}x{sec.depth_mm:.0f} mm")
                lines.extend(
                    _wrap_staad_ids(
                        mids,
                        suffix=f"PRIS YD {yd_m:.3f} ZD {zd_m:.3f}",
                    )
                )
            for m in export_members:
                if m.member_id in strap_member_set and m.member_id not in assigned_mids:
                    pair = (min(m.start_node, m.end_node), max(m.start_node, m.end_node))
                    sf = synth_strap_specs.get(m.member_id) or strap_map.get(pair)
                    if sf is not None:
                        lines.append(f"* Explicit Strap Beam {sf.strap_id}: {sf.strap_b_mm:.0f}x{sf.strap_h_mm:.0f} mm")
                        lines.append(
                            f"{m.member_id} PRIS YD {sf.strap_h_mm / 1000.0:.3f} ZD {sf.strap_b_mm / 1000.0:.3f}"
                        )

            lines.append("CONSTANTS")
            lines.append(f"MATERIAL {mat_name} ALL")
            beta_groups: dict[float, list[int]] = {}
            for asgn in sorted(sizing.member_assignments, key=lambda a: a.member_id):
                if asgn.member_id in valid_mids and abs(asgn.beta_angle_deg) > 1e-6:
                    beta_groups.setdefault(round(asgn.beta_angle_deg, 2), []).append(asgn.member_id)
            for deg, mids in sorted(beta_groups.items()):
                deg_str = f"{deg:g}"
                lines.extend(_wrap_staad_ids(mids, prefix=f"BETA {deg_str} MEMB"))

            if sizing.options.include_cracked_modifiers:
                cracked_groups: dict[tuple[float, float, float], list[int]] = {}
                for asgn in sorted(sizing.member_assignments, key=lambda a: a.member_id):
                    if asgn.member_id not in valid_mids:
                        continue
                    sec = sec_by_id.get(asgn.section_id)
                    if sec is None:
                        continue
                    key = (round(sec.cracked_ix, 2), round(sec.cracked_iy, 2), round(sec.cracked_iz, 2))
                    cracked_groups.setdefault(key, []).append(asgn.member_id)
                if cracked_groups:
                    lines.append("MEMBER CRACKED")
                    for (ix, iy, iz), mids in cracked_groups.items():
                        lines.extend(
                            _wrap_staad_ids(
                                mids,
                                suffix=f"REDUCTION RIX {ix:.2f} RIY {iy:.2f} RIZ {iz:.2f}",
                            )
                        )

            start_rel = sorted(
                a.member_id
                for a in sizing.member_assignments
                if a.member_id in valid_mids and a.release_start_moment
            )
            end_rel = sorted(
                a.member_id
                for a in sizing.member_assignments
                if a.member_id in valid_mids and a.release_end_moment
            )
            if start_rel or end_rel:
                lines.append("MEMBER RELEASE")
                if start_rel:
                    lines.extend(_wrap_staad_ids(start_rel, suffix="START MY MZ"))
                if end_rel:
                    lines.extend(_wrap_staad_ids(end_rel, suffix="END MY MZ"))

        # Supports
        fixed_ids = sorted(n.node_id for n in model.nodes if n.is_support and n.support_type == "FIXED")
        pinned_ids = sorted(n.node_id for n in model.nodes if n.is_support and n.support_type == "PINNED")
        all_sup_ids = sorted(set(fixed_ids + pinned_ids))
        if all_sup_ids:
            if project.foundation_system == "mat_raft":
                ks = project.soil_investigation.subgrade_modulus_ks_kn_m3
                mat_d = project.analysis_design.mat_foundation_design
                if mat_d is not None:
                    mat_area = mat_d.width_bx_m * mat_d.length_lz_m
                else:
                    sup_nodes = [n for n in model.nodes if n.is_support]
                    sx = max(n.x_m for n in sup_nodes) - min(n.x_m for n in sup_nodes) + 1.5
                    sz = max(n.z_m for n in sup_nodes) - min(n.z_m for n in sup_nodes) + 1.5
                    mat_area = max(sx * sz, 4.0)
                a_trib = mat_area / max(len(all_sup_ids), 1)
                k_spring = round(ks * a_trib, 1)
                lines.append(
                    f"* WINKLER MAT SPRINGS: ks={ks:.0f} kN/m3, A_trib={a_trib:.2f} m2/node"
                )
                lines.append("SUPPORTS")
                lines.extend(
                    _wrap_staad_ids(all_sup_ids, suffix=f"FIXED BUT FY KFY {k_spring:.1f}")
                )
            else:
                lines.append("SUPPORTS")
                if fixed_ids:
                    lines.extend(_wrap_staad_ids(fixed_ids, suffix="FIXED"))
                if pinned_ids:
                    lines.extend(_wrap_staad_ids(pinned_ids, suffix="PINNED"))

        # Phase 5: NSCP 2015 Diaphragms, Loads, Combinations & Analysis
        if has_loads:
            _append_phase5_loads(lines, project, export_members=export_members)

        lines += ["FINISH", ""]
        content = "\n".join(lines)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(content, encoding="utf-8")

        if has_loads:
            source = "structural_model_full_analysis"
            notice = (
                "Full analysis-ready STAAD.Pro .std exported (geometry, material, cracked sections, "
                "releases, diaphragms, NSCP 2015 seismic/wind/gravity loads & LRFD/ASD combinations). "
                "Engineer review required prior to STAAD.Pro execution."
            )
        elif has_sizing:
            source = "structural_model_with_sizing"
            notice = (
                "STAAD.Pro geometry + preliminary member properties, material, cracked modifiers & releases exported; "
                "loads and design parameters required before analysis."
            )
        else:
            source = "structural_model"
            notice = "Geometry-only STAAD.Pro preview from analytical model; sections and loads required before analysis."

        return {
            "path": str(destination),
            "nodes": len(model.nodes),
            "members": len(export_members),
            "supports": len(fixed_ids) + len(pinned_ids),
            "source": source,
            "std_preview": content,
            "notice": notice,
        }

    # Phase 1 fallback when structural_model is empty
    levels, node_map, joints = build_node_map(project)
    base_lvl_id = levels[0].id if levels else None
    allow_base_ties_fallback = bool(project.structural_model.options.include_base_tie_beams)
    lines = ["STAAD SPACE", "UNIT METER KN", "JOINT COORDINATES"]
    lines += [j + ";" for j in joints]
    lines.append("MEMBER INCIDENCES")
    member_id, count = 1, 0
    for lower, upper in zip(levels, levels[1:]):
        for col in project.columns:
            lines.append(f"{member_id} {node_map[(col.id, lower.id)]} {node_map[(col.id, upper.id)]};")
            member_id += 1
            count += 1
    for beam in project.beams:
        if not allow_base_ties_fallback and base_lvl_id is not None and beam.level == base_lvl_id:
            continue
        lines.append(f"{member_id} {node_map[(beam.start_col, beam.level)]} {node_map[(beam.end_col, beam.level)]};")
        member_id += 1
        count += 1
    lines += ["FINISH", ""]
    content = "\n".join(lines)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(content, encoding="utf-8")
    return {
        "path": str(destination),
        "nodes": len(joints),
        "members": count,
        "source": "phase1_fallback",
        "std_preview": content,
        "notice": "Geometry-only preview; not ready for engineering analysis.",
    }


def build_staad_text(project: ProjectState) -> str:
    """Render STAAD.Pro .std input text in memory without persisting to workspace exports."""
    import tempfile

    with tempfile.TemporaryDirectory() as tmpdir:
        res = write_staad_preview(project, Path(tmpdir) / "snippet.std")
        return res["std_preview"]


def simulate_placeholder(project: ProjectState):
    return {
        "mode": "PLACEHOLDER",
        "status": "NOT_ANALYZED",
        "project_id": project.project_info.project_id,
        "message": "No solver was run. No engineering results are available.",
    }
