from __future__ import annotations

import math
import re
from typing import Iterable, Sequence

from ..models import BarCalloutSpec, BarGroupSpec

_BAR_GROUP_RE = re.compile(
    r"(\d+)\s*[-xX]\s*(?:[ØøDd])?\s*(\d+(?:\.\d+)?)\s*(?:mm)?(?:\s*\(([^)]+)\))?",
    re.IGNORECASE,
)

_ROLE_TAG_MAP: dict[str, str] = {
    "corner": "C",
    "c": "C",
    "side": "S",
    "s": "S",
    "inner": "I",
    "i": "I",
    "outer": "O",
    "o": "O",
}

_TAG_ROLE_MAP: dict[str, str] = {
    "c": "corner",
    "corner": "corner",
    "s": "side",
    "side": "side",
    "i": "inner",
    "inner": "inner",
    "o": "outer",
    "outer": "outer",
    "main": "main",
}


def bar_area_mm2(dia_mm: float) -> float:
    return math.pi * (float(dia_mm) ** 2) / 4.0


def beam_min_clear_spacing_mm(max_bar_dia_mm: float, max_agg_mm: float = 19.0) -> float:
    """NSCP 2015 Sec. 425.2.1 (ACI 318-14 Sec. 25.2.1) minimum horizontal clear spacing in beams."""
    return max(25.0, float(max_bar_dia_mm), (4.0 / 3.0) * float(max_agg_mm))


def column_min_clear_spacing_mm(max_bar_dia_mm: float, max_agg_mm: float = 19.0) -> float:
    """NSCP 2015 Sec. 425.2.3 (ACI 318-14 Sec. 25.2.3) minimum clear spacing in columns."""
    return max(40.0, 1.5 * float(max_bar_dia_mm), (4.0 / 3.0) * float(max_agg_mm))


def _normalize_role(raw_tag: str | None) -> str:
    if not raw_tag:
        return "main"
    key = raw_tag.strip().lower()
    return _TAG_ROLE_MAP.get(key, "main")


def parse_bar_groups(
    callout: str,
    fallback_count: int = 2,
    fallback_dia: int = 16,
) -> list[BarGroupSpec]:
    """
    Parse uniform or mixed rebar callouts into a list of BarGroupSpec.

    Supported formats include:
      - '3-16mm', '9-16mm @ 175mm o.c.', '4-Ø20'
      - '4-20mm (C) + 4-16mm (S)'
      - '2-20mm (C) + 2-16mm (I)'
      - '4-Ø20 (corner) + 4-Ø16 (side)'
      - '4-20mm + 4-16mm'
    """
    text = str(callout or "").strip()
    groups: list[BarGroupSpec] = []
    for m in _BAR_GROUP_RE.finditer(text):
        cnt = max(1, int(m.group(1)))
        dia = max(8, min(40, int(round(float(m.group(2))))))
        role = _normalize_role(m.group(3))
        groups.append(BarGroupSpec(count=cnt, diameter_mm=dia, role=role))  # type: ignore[arg-type]

    if not groups:
        return [
            BarGroupSpec(
                count=max(1, int(fallback_count)),
                diameter_mm=max(8, min(40, int(fallback_dia))),
                role="main",
            )
        ]

    # When multiple groups have no explicit role tags, assign corner/inner hints cleanly
    if len(groups) > 1 and all(g.role == "main" for g in groups):
        ordered = sorted(range(len(groups)), key=lambda i: groups[i].diameter_mm, reverse=True)
        for rank, idx in enumerate(ordered):
            groups[idx].role = "corner" if rank == 0 else "side"
    return groups


def format_bar_callout(groups: Sequence[BarGroupSpec]) -> str:
    """Format uniform ('8-20mm') or mixed ('4-20mm (C) + 4-16mm (S)') bar groups into ASCII callouts."""
    if not groups:
        return "2-16mm"
    if len(groups) == 1:
        g = groups[0]
        return f"{g.count}-{g.diameter_mm}mm"
    parts: list[str] = []
    for idx, g in enumerate(groups):
        tag = _ROLE_TAG_MAP.get(g.role)
        if not tag:
            tag = "C" if idx == 0 else "I"
        parts.append(f"{g.count}-{g.diameter_mm}mm ({tag})")
    return " + ".join(parts)


def bar_callout_summary(
    callout: str,
    fallback_count: int = 2,
    fallback_dia: int = 16,
) -> tuple[int, int, int, float, list[BarGroupSpec]]:
    """Return (total_bars, max_dia_mm, min_dia_mm, total_area_mm2, groups)."""
    groups = parse_bar_groups(callout, fallback_count=fallback_count, fallback_dia=fallback_dia)
    total_bars = sum(g.count for g in groups)
    max_dia = max(g.diameter_mm for g in groups)
    min_dia = min(g.diameter_mm for g in groups)
    total_area = sum(g.count * bar_area_mm2(g.diameter_mm) for g in groups)
    return total_bars, max_dia, min_dia, total_area, groups


def build_bar_callout_spec(
    groups: Sequence[BarGroupSpec],
    clear_spacing_mm: float = 0.0,
    min_clear_spacing_mm: float = 0.0,
    layers: Iterable[int] | None = None,
) -> BarCalloutSpec:
    grp_list = [g.model_copy() for g in groups]
    total_bars = sum(g.count for g in grp_list)
    total_area = round(sum(g.count * bar_area_mm2(g.diameter_mm) for g in grp_list), 1)
    dias = [g.diameter_mm for g in grp_list] or [16]
    unique_dias = {g.diameter_mm for g in grp_list}
    return BarCalloutSpec(
        callout=format_bar_callout(grp_list),
        groups=grp_list,
        total_bars=total_bars,
        total_area_mm2=total_area,
        min_dia_mm=min(dias),
        max_dia_mm=max(dias),
        is_mixed=len(unique_dias) > 1 or len(grp_list) > 1,
        clear_spacing_mm=round(max(0.0, float(clear_spacing_mm)), 1),
        min_clear_spacing_mm=round(max(0.0, float(min_clear_spacing_mm)), 1),
        layers=[int(x) for x in (layers or [])],
    )


def _arrange_symmetrical_row(row_dias: list[int]) -> list[int]:
    """Place larger diameter bars at the outermost positions of a horizontal beam bar row."""
    if len(row_dias) <= 2:
        return list(row_dias)
    sorted_desc = sorted(row_dias, reverse=True)
    left: list[int] = []
    right: list[int] = []
    for idx, d in enumerate(sorted_desc):
        if idx % 2 == 0:
            left.append(d)
        else:
            right.append(d)
    return left + list(reversed(right))


def _row_clear_spacing_mm(row_dias: Sequence[int], avail_w_mm: float) -> float:
    if not row_dias:
        return float(avail_w_mm)
    if len(row_dias) == 1:
        return float(avail_w_mm) - float(row_dias[0])
    return (float(avail_w_mm) - sum(float(d) for d in row_dias)) / float(len(row_dias) - 1)


def layout_beam_bar_rows(
    groups: Sequence[BarGroupSpec],
    b_mm: float,
    clear_cover_mm: float = 40.0,
    stirrup_dia_mm: float = 10.0,
    max_agg_mm: float = 19.0,
    max_layers: int = 2,
) -> tuple[list[list[int]], float, float, bool]:
    """
    Lay out beam longitudinal bars (uniform or mixed corner/inner) into horizontal rows
    ordered from extreme tension face inward, checking NSCP 2015 Sec. 425.2.1 & 425.2.2.

    Returns (rows_of_diameters_mm, min_clear_spacing_mm, req_min_clear_spacing_mm, fits_nscp).
    """
    if not groups:
        return [], 0.0, beam_min_clear_spacing_mm(16.0, max_agg_mm), False

    all_dias: list[int] = []
    corner_dias: list[int] = []
    inner_dias: list[int] = []
    for g in groups:
        vals = [int(g.diameter_mm)] * int(g.count)
        all_dias.extend(vals)
        if g.role in ("corner", "outer"):
            corner_dias.extend(vals)
        else:
            inner_dias.extend(vals)

    if not corner_dias:
        max_d = max(all_dias)
        if len({d for d in all_dias}) > 1:
            corner_dias = [d for d in all_dias if d == max_d]
            inner_dias = [d for d in all_dias if d < max_d]

    max_d = max(all_dias)
    s_min = beam_min_clear_spacing_mm(max_d, max_agg_mm)
    avail_w = float(b_mm) - 2.0 * (float(clear_cover_mm) + float(stirrup_dia_mm))
    if avail_w <= 0.0:
        return [all_dias], 0.0, s_min, False

    n_total = len(all_dias)
    if n_total == 1:
        s_clr = _row_clear_spacing_mm(all_dias, avail_w)
        return [all_dias], s_clr, s_min, s_clr >= s_min - 1e-6

    # Check if all bars fit in a single horizontal row
    s_single = _row_clear_spacing_mm(all_dias, avail_w)
    if s_single >= s_min - 1e-6:
        return [_arrange_symmetrical_row(all_dias)], s_single, s_min, True

    # Multi-row split: reserve up to 2 outer/corner bars for Row 0, remainder for Row 1+
    corner_pool = sorted(corner_dias, reverse=True)
    inner_pool = sorted(inner_dias if inner_dias else all_dias[len(corner_pool):], reverse=True)
    if not corner_pool and not inner_pool:
        inner_pool = sorted(all_dias, reverse=True)

    rows: list[list[int]] = []
    rem_corners = list(corner_pool)
    rem_inners = list(inner_pool)

    # First row takes up to 2 corner bars + as many inner bars as clear spacing allows
    while rem_corners or rem_inners:
        row: list[int] = []
        take_c = min(2, len(rem_corners))
        for _ in range(take_c):
            row.append(rem_corners.pop(0))

        # Greedily add bars that still preserve s_clr >= s_min
        pool = rem_inners if rem_inners else rem_corners
        while pool:
            cand_row = row + [pool[0]]
            if _row_clear_spacing_mm(cand_row, avail_w) >= s_min - 1e-6:
                row.append(pool.pop(0))
                if not pool and pool is rem_inners:
                    pool = rem_corners
            else:
                break

        # If not even the initial 2 corner bars fit cleanly, still include up to 2 bars so spacing fails visibly
        if not row:
            pool = rem_corners if rem_corners else rem_inners
            row.append(pool.pop(0))
        if len(row) == 1 and (rem_corners or rem_inners) and not rows:
            pool = rem_corners if rem_corners else rem_inners
            if len(row) + 1 <= 2 and _row_clear_spacing_mm(row + [pool[0]], avail_w) >= -1e-6:
                row.append(pool.pop(0))

        rows.append(_arrange_symmetrical_row(row))
        if len(rows) >= 6:
            # Safety guard against degenerate narrow sections
            rest = rem_corners + rem_inners
            if rest:
                rows[-1].extend(rest)
            break

    # Avoid a lone 1-bar inner layer by moving 1 inner bar from previous row if possible (e.g. [5, 2] vs [6, 1])
    if len(rows) >= 2 and len(rows[-1]) == 1 and len(rows[-2]) >= 3:
        prev = rows[-2]
        # Pull smallest bar from middle of previous row
        mid_idx = len(prev) // 2
        moved = prev.pop(mid_idx)
        rows[-1] = _arrange_symmetrical_row(rows[-1] + [moved])
        rows[-2] = _arrange_symmetrical_row(prev)

    # NSCP 2015 Sec. 425.2.2: upper/inner layers align directly over outer row bars (len(row[i]) <= len(row[0]))
    aligned_ok = all(len(rows[i]) <= len(rows[0]) for i in range(1, len(rows)))
    row_spacings = [_row_clear_spacing_mm(r, avail_w) for r in rows]
    min_s_clr = min(row_spacings) if row_spacings else 0.0
    fits_nscp = (
        1 <= len(rows) <= max_layers
        and aligned_ok
        and all(len(r) >= 2 for r in rows[:-1] or [rows[0]])
        and (len(rows) == 1 or len(rows[-1]) >= 2)
        and min_s_clr >= s_min - 1e-6
    )
    return rows, min_s_clr, s_min, fits_nscp


def layout_column_perimeter_bars(
    groups: Sequence[BarGroupSpec],
    b_mm: float,
    h_mm: float,
    clear_cover_mm: float = 40.0,
    tie_dia_mm: float = 10.0,
    max_agg_mm: float = 19.0,
) -> tuple[int, int, int, int, float, float, bool]:
    """
    Compute optimal symmetric perimeter bar layout for a column cross-section (b_mm x h_mm).

    Corner positions carry the largest diameter group (or explicit `role='corner'`);
    intermediate face bars carry `d_side`. Evaluates NSCP 2015 Sec. 425.2.3 clear spacing
    on both b and h faces.

    Returns:
      (nx_intermediate_b, ny_intermediate_h, d_corner_mm, d_side_mm, min_clear_spacing_mm, req_min_clear_spacing_mm, fits_nscp)
    """
    if not groups:
        s_min = column_min_clear_spacing_mm(16.0, max_agg_mm)
        return 0, 0, 16, 16, 0.0, s_min, False

    all_dias: list[int] = []
    corner_dias: list[int] = []
    side_dias: list[int] = []
    for g in groups:
        vals = [int(g.diameter_mm)] * int(g.count)
        all_dias.extend(vals)
        if g.role == "corner":
            corner_dias.extend(vals)
        elif g.role in ("side", "inner"):
            side_dias.extend(vals)

    n_total = len(all_dias)
    max_d = max(all_dias)
    d_corner = max(corner_dias) if corner_dias else max_d
    if side_dias:
        d_side = int(round(max(side_dias)))
    else:
        smaller = [d for d in all_dias if d < d_corner]
        d_side = max(smaller) if smaller else d_corner

    s_min = column_min_clear_spacing_mm(max_d, max_agg_mm)
    w_b = float(b_mm) - 2.0 * (float(clear_cover_mm) + float(tie_dia_mm))
    w_h = float(h_mm) - 2.0 * (float(clear_cover_mm) + float(tie_dia_mm))
    if w_b <= 0.0 or w_h <= 0.0 or n_total < 4 or n_total % 2 != 0:
        return 0, 0, d_corner, d_side, 0.0, s_min, False

    pairs = (n_total - 4) // 2
    if pairs == 0:
        s_b = w_b - 2.0 * d_corner
        s_h = w_h - 2.0 * d_corner
        min_s = min(s_b, s_h)
        return 0, 0, d_corner, d_side, min_s, s_min, min_s >= s_min - 1e-6

    target_nx = pairs * (float(b_mm) / max(float(b_mm) + float(h_mm), 1.0))
    best: tuple[float, float, int, int] | None = None
    for nx in range(pairs + 1):
        ny = pairs - nx
        s_b = (w_b - 2.0 * d_corner - nx * d_side) / float(nx + 1)
        s_h = (w_h - 2.0 * d_corner - ny * d_side) / float(ny + 1)
        min_s = min(s_b, s_h)
        # Rank primarily by maximizing minimum clear spacing; break near-ties toward proportional spacing
        score = (round(min_s, 3), -abs(nx - target_nx), -abs(s_b - s_h))
        if best is None or score > (best[0], best[1], -abs(best[2] - target_nx)):
            best = (round(min_s, 3), -abs(nx - target_nx), nx, ny)

    assert best is not None
    nx, ny = best[2], best[3]
    s_b = (w_b - 2.0 * d_corner - nx * d_side) / float(nx + 1)
    s_h = (w_h - 2.0 * d_corner - ny * d_side) / float(ny + 1)
    min_s = min(s_b, s_h)
    return nx, ny, d_corner, d_side, min_s, s_min, min_s >= s_min - 1e-6
