from datetime import datetime, timezone
from math import ceil, hypot, sqrt
import re

from ..models import (
    AnalyticalMember,
    AnalyticalNode,
    FloorOpening,
    GeometryCheckIssue,
    GeometryGenerationOptions,
    Level,
    OmittedBeamOverride,
    ProjectState,
    SlabPanel,
    StructuralModelState,
)
from .validator import validate_structural_model

FLOOR_ALIAS_GROUPS: tuple[tuple[str, ...], ...] = (
    ("B1", "BASEMENT", "BSMT", "BASEMENT 1", "BASEMENT FLOOR", "BASEMENT FLOOR FINISHED LINE"),
    ("GF", "GROUND", "GROUND FLOOR", "GL"),
    ("L1", "1F", "F1", "FIRST", "FIRST FLOOR", "1ST", "1ST FLOOR", "LEVEL 1"),
    ("L2", "2F", "F2", "SECOND", "SECOND FLOOR", "2ND", "2ND FLOOR", "LEVEL 2"),
    ("L3", "3F", "F3", "THIRD", "THIRD FLOOR", "3RD", "3RD FLOOR", "LEVEL 3"),
    ("L4", "4F", "F4", "FOURTH", "FOURTH FLOOR", "4TH", "4TH FLOOR", "LEVEL 4"),
    ("L5", "5F", "F5", "FIFTH", "FIFTH FLOOR", "5TH", "5TH FLOOR", "LEVEL 5"),
    ("L6", "6F", "F6", "SIXTH", "SIXTH FLOOR", "6TH", "6TH FLOOR", "LEVEL 6"),
    ("MEZZ", "MEZZANINE"),
    ("PH", "PENTHOUSE"),
    ("RD", "ROOF DECK", "ROOF", "ROOF LINE", "ROOF BEAM", "RB"),
)
NUMERIC_LEVEL_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*(?:m)?\s*$", re.IGNORECASE)
NTH_LEVEL_RE = re.compile(
    r"^(?:L\s*(\d+)|(\d+)\s*F|F\s*(\d+)|LEVEL\s*(\d+)|(\d+)(?:ST|ND|RD|TH)(?:\s+FLOOR)?)$",
    re.IGNORECASE,
)


def _canonical_floor_key(label: str) -> str | None:
    norm = re.sub(r"\s+", " ", label.strip().upper())
    if not norm:
        return None
    for idx, group in enumerate(FLOOR_ALIAS_GROUPS):
        if norm in group:
            return f"ALIAS_{idx}"
    # Substring fallback for verbose architectural names like "FOURTH FLOOR FINISHED FLOOR LINE"
    for idx, group in enumerate(FLOOR_ALIAS_GROUPS):
        for alias in group:
            if len(alias) >= 4 and re.search(rf"\b{re.escape(alias)}\b", norm):
                return f"ALIAS_{idx}"
    m = NTH_LEVEL_RE.match(norm)
    if m:
        num = next(g for g in m.groups() if g is not None)
        return f"FLOOR_NUM_{int(num)}"
    return None


def _resolve_level_index(raw_level: str, levels: list[Level]) -> int | None:
    """
    Resolve a column/opening floor_level string against project.levels:
      1. Case-insensitive trimmed match against level.id or level.name.
      2. Common floor aliases (B1/BASEMENT, L1/1F/FIRST, L2/2F/SECOND, L3/3F/THIRD,
         L4/4F/FOURTH, RD/ROOF DECK, plus generic L<n>/<n>F/LEVEL <n>).
      3. Numeric string match (e.g. "14" or "14.0") within 0.05 m of level.elevation_m.
    """
    cleaned = raw_level.strip()
    if not cleaned:
        return None
    upper = cleaned.upper()

    # 1. Exact case-insensitive match against level.id and optional level.name
    for idx, lv in enumerate(levels):
        if lv.id.strip().upper() == upper:
            return idx
        lv_name = str(getattr(lv, "name", "") or "").strip()
        if lv_name and lv_name.upper() == upper:
            return idx

    # 2. Common floor alias match
    target_key = _canonical_floor_key(cleaned)
    if target_key is not None:
        for idx, lv in enumerate(levels):
            if _canonical_floor_key(lv.id) == target_key:
                return idx
            lv_name = str(getattr(lv, "name", "") or "").strip()
            if lv_name and _canonical_floor_key(lv_name) == target_key:
                return idx

    # 3. Numeric elevation match within 0.05 m
    m_num = NUMERIC_LEVEL_RE.match(cleaned)
    if m_num:
        target_elev = float(m_num.group(1))
        best_idx: int | None = None
        best_diff = float("inf")
        for idx, lv in enumerate(levels):
            diff = abs(lv.elevation_m - target_elev)
            if diff <= 0.05 + 1e-9 and diff < best_diff:
                best_diff = diff
                best_idx = idx
        if best_idx is not None:
            return best_idx

    return None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _polygon_area(poly: list[tuple[float, float]]) -> float:
    n = len(poly)
    if n < 3:
        return 0.0
    total = 0.0
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        total += x1 * y2 - x2 * y1
    return abs(total) * 0.5


def _point_on_segment(px: float, py: float, x1: float, y1: float, x2: float, y2: float, tol: float = 1e-4) -> bool:
    cross = abs((px - x1) * (y2 - y1) - (py - y1) * (x2 - x1))
    seg_len = hypot(x2 - x1, y2 - y1)
    if seg_len <= 1e-9:
        return hypot(px - x1, py - y1) <= tol
    if cross / seg_len > tol:
        return False
    dot = (px - x1) * (x2 - x1) + (py - y1) * (y2 - y1)
    return -tol * seg_len <= dot <= seg_len * seg_len + tol * seg_len


def _point_strictly_inside_polygon(px: float, py: float, polygon: list[list[float]], boundary_tol: float = 0.02) -> bool:
    """Return True if (px, py) lies strictly inside the polygon (not on its boundary edges)."""
    n = len(polygon)
    if n < 3:
        return False
    for i in range(n):
        x1, y1 = polygon[i]
        x2, y2 = polygon[(i + 1) % n]
        if _point_on_segment(px, py, x1, y1, x2, y2, tol=boundary_tol):
            return False

    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = polygon[i]
        xj, yj = polygon[j]
        if ((yi > py) != (yj > py)) and (px < (xj - xi) * (py - yi) / (yj - yi + 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _clip_polygon_to_rect(
    polygon: list[list[float]],
    rx0: float,
    rz0: float,
    rx1: float,
    rz1: float,
) -> list[tuple[float, float]]:
    """
    Clip an arbitrary (convex or concave) polygon against an axis-aligned rectangle
    [rx0, rx1] x [rz0, rz1] using Sutherland-Hodgman clipping.
    """
    pts: list[tuple[float, float]] = [(float(p[0]), float(p[1])) for p in polygon]
    if len(pts) < 3:
        return []

    def clip_edge(poly: list[tuple[float, float]], inside_fn, intersect_fn) -> list[tuple[float, float]]:
        if not poly:
            return []
        out: list[tuple[float, float]] = []
        s = poly[-1]
        for e in poly:
            e_in = inside_fn(e)
            s_in = inside_fn(s)
            if e_in:
                if not s_in:
                    out.append(intersect_fn(s, e))
                out.append(e)
            elif s_in:
                out.append(intersect_fn(s, e))
            s = e
        return out

    # Left: x >= rx0
    pts = clip_edge(
        pts,
        lambda p: p[0] >= rx0,
        lambda s, e: (rx0, s[1] + (e[1] - s[1]) * (rx0 - s[0]) / (e[0] - s[0] + 1e-12)),
    )
    # Right: x <= rx1
    pts = clip_edge(
        pts,
        lambda p: p[0] <= rx1,
        lambda s, e: (rx1, s[1] + (e[1] - s[1]) * (rx1 - s[0]) / (e[0] - s[0] + 1e-12)),
    )
    # Bottom: z >= rz0
    pts = clip_edge(
        pts,
        lambda p: p[1] >= rz0,
        lambda s, e: (s[0] + (e[0] - s[0]) * (rz0 - s[1]) / (e[1] - s[1] + 1e-12), rz0),
    )
    # Top: z <= rz1
    pts = clip_edge(
        pts,
        lambda p: p[1] <= rz1,
        lambda s, e: (s[0] + (e[0] - s[0]) * (rz1 - s[1]) / (e[1] - s[1] + 1e-12), rz1),
    )
    return pts


def _cluster_coords(values: list[float], tol: float) -> list[float]:
    if not values:
        return []
    ordered = sorted(values)
    groups: list[list[float]] = [[ordered[0]]]
    for v in ordered[1:]:
        mean = sum(groups[-1]) / len(groups[-1])
        if abs(v - mean) <= tol:
            groups[-1].append(v)
        else:
            groups.append([v])
    return [round(sum(g) / len(g), 4) for g in groups]


def _openings_for_level(
    openings: list[FloorOpening],
    level_id: str,
    levels: list[Level] | None = None,
) -> list[FloorOpening]:
    lvl_upper = level_id.strip().upper()
    target_idx = _resolve_level_index(level_id, levels) if levels else None
    matched: list[FloorOpening] = []
    for op in openings:
        raw = op.floor_level.strip()
        if not raw or raw.upper() == "ALL" or raw.upper() == lvl_upper:
            matched.append(op)
        elif levels is not None and target_idx is not None:
            if _resolve_level_index(raw, levels) == target_idx:
                matched.append(op)
    return matched


def _side_is_connected(
    a_id: int,
    b_id: int,
    fixed_axis: str,
    fixed_val: float,
    lo: float,
    hi: float,
    level_nodes: list[AnalyticalNode],
    beam_edges: set[tuple[int, int]],
    tol: float,
) -> bool:
    """Verify node a_id connects to node b_id along a straight boundary line via one or more collinear beams."""
    if (min(a_id, b_id), max(a_id, b_id)) in beam_edges:
        return True
    # Check chained collinear nodes along this edge
    on_line = []
    for n in level_nodes:
        if fixed_axis == "x":
            if abs(n.x_m - fixed_val) <= tol and lo - tol <= n.z_m <= hi + tol:
                on_line.append((n.z_m, n.node_id))
        else:
            if abs(n.z_m - fixed_val) <= tol and lo - tol <= n.x_m <= hi + tol:
                on_line.append((n.x_m, n.node_id))
    on_line.sort(key=lambda item: item[0])
    ids = [item[1] for item in on_line]
    if a_id not in ids or b_id not in ids:
        return False
    ia, ib = ids.index(a_id), ids.index(b_id)
    if ia > ib:
        ia, ib = ib, ia
    for k in range(ia, ib):
        u, v = ids[k], ids[k + 1]
        if (min(u, v), max(u, v)) not in beam_edges:
            return False
    return True


def _is_roof_deck_level_id(level_id: str) -> bool:
    u = (level_id or "").strip().upper()
    return "ROOF DECK" in u or "ROOFDECK" in u or u in {"RD", "R-DECK"}


def _is_roof_level_id(level_id: str) -> bool:
    u = (level_id or "").strip().upper()
    return "ROOF" in u or u in {"RB", "RD", "RF"}


def _is_roof_framing_level_id(level_id: str) -> bool:
    """Return True for roof framing levels (ROOF, ROOF_LEVEL, ROOF BEAM, RB, RF) that are not an RC roof deck."""
    u = (level_id or "").strip().upper()
    if _is_roof_deck_level_id(u):
        return False
    return "ROOF" in u or u in {"RB", "RF", "R"}


def is_perimeter_beam_pair(
    a: AnalyticalNode,
    b: AnalyticalNode,
    lv_nodes: list[AnalyticalNode],
    tol: float = 0.15,
) -> bool:
    """
    Return True if beam (a, b) lies on the outer perimeter boundary of lv_nodes.
    Handles both rectangular and L-shaped / stepped floor footprints by checking
    both global min/max bounds and local one-sided emptiness along the beam span.
    """
    if not lv_nodes:
        return True
    xs = [n.x_m for n in lv_nodes]
    zs = [n.z_m for n in lv_nodes]
    min_x, max_x = min(xs), max(xs)
    min_z, max_z = min(zs), max(zs)

    # Beam roughly parallel to X axis (constant Z)
    if abs(a.z_m - b.z_m) <= tol:
        z_line = (a.z_m + b.z_m) * 0.5
        if abs(z_line - min_z) <= tol or abs(z_line - max_z) <= tol:
            return True
        x_lo, x_hi = min(a.x_m, b.x_m) - tol, max(a.x_m, b.x_m) + tol
        has_below = any(x_lo <= n.x_m <= x_hi and n.z_m < z_line - tol for n in lv_nodes)
        has_above = any(x_lo <= n.x_m <= x_hi and n.z_m > z_line + tol for n in lv_nodes)
        return not (has_below and has_above)

    # Beam roughly parallel to Z axis (constant X)
    if abs(a.x_m - b.x_m) <= tol:
        x_line = (a.x_m + b.x_m) * 0.5
        if abs(x_line - min_x) <= tol or abs(x_line - max_x) <= tol:
            return True
        z_lo, z_hi = min(a.z_m, b.z_m) - tol, max(a.z_m, b.z_m) + tol
        has_left = any(z_lo <= n.z_m <= z_hi and n.x_m < x_line - tol for n in lv_nodes)
        has_right = any(z_lo <= n.z_m <= z_hi and n.x_m > x_line + tol for n in lv_nodes)
        return not (has_left and has_right)

    # Diagonal/skewed beams are kept as perimeter/explicit
    return True


def generate_structural_model(
    project: ProjectState,
    options: GeometryGenerationOptions | None = None,
) -> StructuralModelState:
    """
    Generate a 3D analytical structural wireframe (STAAD Y-up: X, Y=elevation, Z=plan Y)
    with stepped-base supports, opening-aware framing beams, slab panel detection, and
    automated integrity validation.
    """
    opts = options if options is not None else GeometryGenerationOptions()
    tol = opts.snap_tolerance_m
    levels = sorted(project.levels, key=lambda lv: lv.elevation_m)
    prior_node_xz: dict[int, tuple[float, float]] = {
        n.node_id: (n.x_m, n.z_m) for n in project.structural_model.nodes
    }
    saved_manual_beams = [mb.model_copy(deep=True) for mb in project.structural_model.manual_beams]
    saved_omitted_beams = [ob.model_copy(deep=True) for ob in project.structural_model.omitted_beams]
    saved_slab_panels = [sp.model_copy(deep=True) for sp in project.structural_model.slab_panels]

    def _is_omitted_beam(a: AnalyticalNode, b: AnalyticalNode, floor_id: str) -> bool:
        if not saved_omitted_beams:
            return False
        ax, ay, az = a.x_m, a.y_m, a.z_m
        bx, by, bz = b.x_m, b.y_m, b.z_m
        xz_tol = max(tol, 0.25)
        y_tol = 0.10
        f_up = floor_id.strip().upper()
        for ob in saved_omitted_beams:
            if ob.floor_level.strip().upper() != f_up:
                continue
            sx, sy, sz = ob.start_xyz_m
            ex, ey, ez = ob.end_xyz_m
            fwd = (
                hypot(ax - sx, az - sz) <= xz_tol
                and abs(ay - sy) <= y_tol
                and hypot(bx - ex, bz - ez) <= xz_tol
                and abs(by - ey) <= y_tol
            )
            rev = (
                hypot(ax - ex, az - ez) <= xz_tol
                and abs(ay - ey) <= y_tol
                and hypot(bx - sx, bz - sz) <= xz_tol
                and abs(by - sy) <= y_tol
            )
            if fwd or rev:
                return True
        return False

    info_issues: list[GeometryCheckIssue] = []
    if len(levels) < 2 or not project.columns:
        model = StructuralModelState(
            generated_at=_utc_now(),
            options=opts,
            nodes=[],
            members=[],
            manual_beams=saved_manual_beams,
            omitted_beams=saved_omitted_beams,
            slab_panels=[],
            validation_issues=[],
            engineer_approved=False,
        )
        model.validation_issues = validate_structural_model(model)
        return model

    available_levels_str = ", ".join(f"{lv.id} ({lv.elevation_m:g} m)" for lv in levels)

    nodes: list[AnalyticalNode] = []
    members: list[AnalyticalMember] = []

    def get_or_create_node(x_m: float, y_m: float, z_m: float, floor_level: str, grid_ref: str = "") -> int:
        for existing in nodes:
            if existing.floor_level == floor_level and hypot(existing.x_m - x_m, existing.z_m - z_m) <= tol:
                if not existing.grid_ref and grid_ref:
                    existing.grid_ref = grid_ref
                return existing.node_id
        nid = len(nodes) + 1
        nodes.append(
            AnalyticalNode(
                node_id=nid,
                x_m=round(x_m, 4),
                y_m=round(y_m, 4),
                z_m=round(z_m, 4),
                floor_level=floor_level,
                grid_ref=grid_ref,
                is_support=False,
                support_type="NONE",
            )
        )
        return nid

    # 1. Columns & vertical stacks (deterministic rule: column on L[i] connects L[i] -> L[i+1])
    # If all columns in the project were imported from a single floor plan (1 distinct floor_level
    # across a multi-story building, e.g. all tagged '2F' or all tagged 'GF'), extrude that
    # single-plan column layout continuously across all stories so GF (0m) tie beams, footings,
    # and upper roof framing are always generated cleanly.
    resolved_col_indices: set[int] = set()
    all_have_fl = bool(project.columns)
    for col in project.columns:
        fl = col.floor_level.strip()
        if not fl or fl.upper() == "ALL":
            all_have_fl = False
            continue
        ridx = _resolve_level_index(fl, levels)
        if ridx is not None:
            resolved_col_indices.add(ridx)
    single_plan_template = all_have_fl and len(resolved_col_indices) == 1 and len(levels) > 2
    if single_plan_template:
        only_idx = next(iter(resolved_col_indices))
        info_issues.append(
            GeometryCheckIssue(
                severity="info",
                code="SINGLE_PLAN_COLUMNS_EXTRUDED",
                message=(
                    f"All {len(project.columns)} column(s) were tagged on '{levels[only_idx].id}' only; "
                    f"extruded continuously across all {len(levels) - 1} stories "
                    f"({levels[0].id} to {levels[-1].id}) so GF base tie beams and pedestals connect to grade."
                ),
                floor_level=levels[0].id,
            )
        )

    seen_member_pairs: set[tuple[int, int]] = set()
    for col in project.columns:
        fl = col.floor_level.strip()
        if not fl or fl.upper() == "ALL" or single_plan_template:
            story_indices = list(range(len(levels) - 1))
        else:
            idx = _resolve_level_index(fl, levels)
            if idx is None:
                info_issues.append(
                    GeometryCheckIssue(
                        severity="warning",
                        code="UNKNOWN_COLUMN_LEVEL",
                        message=(
                            f"Column '{col.id}' references unknown floor_level '{col.floor_level}'; skipped. "
                            f"Available project levels: [{available_levels_str}]."
                        ),
                        floor_level=col.floor_level,
                        entity_ids=[col.id],
                    )
                )
                continue
            story_indices = [idx] if idx < len(levels) - 1 else [len(levels) - 2]

        for i in story_indices:
            low_lv = levels[i]
            up_lv = levels[i + 1]
            n_low = get_or_create_node(col.x_m, low_lv.elevation_m, col.y_m, low_lv.id, col.grid)
            n_up = get_or_create_node(col.x_m, up_lv.elevation_m, col.y_m, up_lv.id, col.grid)
            pair = (min(n_low, n_up), max(n_low, n_up))
            if n_low == n_up or pair in seen_member_pairs:
                continue
            seen_member_pairs.add(pair)
            length_m = round(abs(up_lv.elevation_m - low_lv.elevation_m), 4)
            members.append(
                AnalyticalMember(
                    member_id=len(members) + 1,
                    start_node=n_low,
                    end_node=n_up,
                    member_type="column",
                    floor_level=low_lv.id,
                    grid_ref=col.grid,
                    length_m=length_m,
                )
            )

    # 2. Automatic base supports: lowest node of each column stack at grade/foundation level.
    #    Planted columns starting above the lowest level must transfer load into a girder/slab
    #    rather than receiving an artificial floating mid-air fixed support.
    node_by_id = {n.node_id: n for n in nodes}
    col_end_nodes = {m.end_node for m in members if m.member_type == "column"}
    min_level_elev = min((lv.elevation_m for lv in levels), default=0.0)
    # Allow stepped-base supports at below-grade and grade (GF/1F) levels when basement level(s) exist.
    base_support_elevs: list[float] = [min_level_elev]
    if levels:
        lowest_id = levels[0].id.strip().upper()
        is_basement_lowest = (
            levels[0].elevation_m < -0.05
            or (
                lowest_id.startswith("B")
                and (lowest_id in ("B", "B1", "B2", "B3", "BSMT", "BASEMENT") or "BASEMENT" in lowest_id or "BSMT" in lowest_id)
            )
        )
        if is_basement_lowest and len(levels) >= 2:
            for lv in levels[1:]:
                lv_id = lv.id.strip().upper()
                is_grade_or_bsmt = (
                    lv.elevation_m <= 0.05
                    or lv_id in ("GF", "1F", "GL", "GRADE", "B1", "B2", "BSMT", "BASEMENT")
                    or "BASEMENT" in lv_id
                    or "BSMT" in lv_id
                )
                if is_grade_or_bsmt and not any(abs(lv.elevation_m - e) <= 1e-3 for e in base_support_elevs):
                    base_support_elevs.append(lv.elevation_m)
            if len(base_support_elevs) == 1:
                base_support_elevs.append(levels[1].elevation_m)
    planted_warned_nodes: set[int] = set()
    for m in members:
        if m.member_type == "column" and m.start_node not in col_end_nodes:
            base_node = node_by_id[m.start_node]
            if any(abs(base_node.y_m - elev) <= 1e-3 for elev in base_support_elevs):
                base_node.is_support = True
                base_node.support_type = opts.default_support_type
            elif base_node.node_id not in planted_warned_nodes:
                planted_warned_nodes.add(base_node.node_id)
                info_issues.append(
                    GeometryCheckIssue(
                        severity="warning",
                        code="PLANTED_COLUMN_AT_ELEVATED_LEVEL",
                        message=(
                            f"Planted column at '{base_node.grid_ref}' starts at elevated level "
                            f"'{base_node.floor_level}' (+{base_node.y_m:.2f} m); no automatic "
                            f"floating support was assigned—verify transfer girder/beam support."
                        ),
                        floor_level=base_node.floor_level,
                        entity_ids=[f"N{base_node.node_id}", f"M{m.member_id}"],
                    )
                )

    # 3. Primary beams & base tie beams per level (with opening awareness)
    level_beam_edges: dict[str, set[tuple[int, int]]] = {lv.id: set() for lv in levels}

    for lv_idx, lv in enumerate(levels):
        if lv_idx == 0 and not opts.include_base_tie_beams:
            continue
        beam_type = "tie_beam" if lv_idx == 0 else "primary_beam"
        lv_nodes = [n for n in nodes if n.floor_level == lv.id]
        if len(lv_nodes) < 2:
            continue

        lv_openings = (
            _openings_for_level(project.openings, lv.id, levels)
            if (opts.skip_beams_through_openings and lv_idx > 0)
            else []
        )
        candidate_pairs: list[tuple[AnalyticalNode, AnalyticalNode, str]] = []

        # Group along Z (constant z_m -> X-direction beams)
        z_clusters = _cluster_coords([n.z_m for n in lv_nodes], tol)
        for zc in z_clusters:
            row = sorted([n for n in lv_nodes if abs(n.z_m - zc) <= tol], key=lambda n: n.x_m)
            for a, b in zip(row, row[1:]):
                candidate_pairs.append((a, b, f"{a.grid_ref}-{b.grid_ref}".strip("-")))

        # Group along X (constant x_m -> Z-direction beams)
        x_clusters = _cluster_coords([n.x_m for n in lv_nodes], tol)
        for xc in x_clusters:
            col_line = sorted([n for n in lv_nodes if abs(n.x_m - xc) <= tol], key=lambda n: n.z_m)
            for a, b in zip(col_line, col_line[1:]):
                candidate_pairs.append((a, b, f"{a.grid_ref}-{b.grid_ref}".strip("-")))

        is_top_roof = (lv_idx == len(levels) - 1) and (
            _is_roof_level_id(lv.id) or opts.roof_framing_style == "perimeter_only"
        )
        perimeter_only_here = is_top_roof and opts.roof_framing_style == "perimeter_only"

        for a, b, gref in candidate_pairs:
            pair = (min(a.node_id, b.node_id), max(a.node_id, b.node_id))
            if pair in seen_member_pairs or a.node_id == b.node_id:
                continue
            if perimeter_only_here and not is_perimeter_beam_pair(a, b, lv_nodes, tol=max(tol, 0.15)):
                continue
            dist = round(hypot(b.x_m - a.x_m, b.z_m - a.z_m), 4)
            if dist < 0.05:
                continue
            if dist > opts.max_beam_span_m:
                info_issues.append(
                    GeometryCheckIssue(
                        severity="warning",
                        code="BEAM_SKIPPED_MAX_SPAN",
                        message=(
                            f"Skipped column-to-column beam N{a.node_id}-N{b.node_id} on {lv.id} "
                            f"(span {dist:.2f} m > Max Beam Span {opts.max_beam_span_m:.1f} m). "
                            "Increase 'Max Beam Span (m)' or verify Module 02 PDF scale calibration."
                        ),
                        floor_level=lv.id,
                        entity_ids=[f"N{a.node_id}", f"N{b.node_id}"],
                    )
                )
                continue
            if _is_omitted_beam(a, b, lv.id):
                continue

            # Opening check: omit horizontal beam if its midpoint falls strictly inside an opening polygon
            if lv_openings:
                mx = (a.x_m + b.x_m) * 0.5
                mz = (a.z_m + b.z_m) * 0.5
                crossed = next(
                    (op for op in lv_openings if _point_strictly_inside_polygon(mx, mz, op.polygon_m)),
                    None,
                )
                if crossed is not None:
                    info_issues.append(
                        GeometryCheckIssue(
                            severity="info",
                            code="BEAM_SKIPPED_OPENING",
                            message=(
                                f"Skipped beam N{a.node_id}-N{b.node_id} on {lv.id} crossing "
                                f"{crossed.category} opening '{crossed.label}'."
                            ),
                            floor_level=lv.id,
                            entity_ids=[f"N{a.node_id}", f"N{b.node_id}", crossed.id],
                        )
                    )
                    continue

            seen_member_pairs.add(pair)
            level_beam_edges[lv.id].add(pair)
            members.append(
                AnalyticalMember(
                    member_id=len(members) + 1,
                    start_node=a.node_id,
                    end_node=b.node_id,
                    member_type=beam_type,
                    floor_level=lv.id,
                    grid_ref=gref,
                    length_m=dist,
                )
            )

    # 3b. Replay saved coordinate-anchored manual, diagonal, cantilever & edge beams
    # Process cantilever_beam overrides first so any synthesized overhang corner tip nodes exist
    # before edge_beam overrides connecting those tips are replayed.
    replay_xz_tol = max(tol, 0.25)
    replay_y_tol = 0.10
    max_cantilever_m = 6.0
    synthesized_tip_node_ids: set[int] = set()
    split_junction_node_ids: set[int] = set()
    ordered_manual_beams = sorted(
        saved_manual_beams,
        key=lambda mb: 0 if mb.member_type == "cantilever_beam" else 1,
    )

    def _find_matching_node(px: float, py: float, pz: float) -> AnalyticalNode | None:
        return min(
            (
                n
                for n in nodes
                if hypot(n.x_m - px, n.z_m - pz) <= replay_xz_tol and abs(n.y_m - py) <= replay_y_tol
            ),
            key=lambda n: hypot(n.x_m - px, n.z_m - pz) + abs(n.y_m - py),
            default=None,
        )

    def _split_host_beam_for_point(
        px: float,
        py: float,
        pz: float,
        preferred_floor: str = "",
    ) -> AnalyticalNode | None:
        """
        If (px, py, pz) lies on the interior of an existing same-floor beam (0.03 < t < 0.97,
        perp_dist <= max(tol, 0.15)), create/reuse a shared T-junction AnalyticalNode and split
        the host beam into two connected segments in members, seen_member_pairs, and level_beam_edges.
        """
        host_tol = max(tol, 0.15)
        node_lookup = {n.node_id: n for n in nodes}
        best_hit: tuple[float, int, AnalyticalMember, AnalyticalNode, AnalyticalNode, float, float, float] | None = None
        for idx, m in enumerate(members):
            if m.member_type == "column":
                continue
            u = node_lookup.get(m.start_node)
            v = node_lookup.get(m.end_node)
            if u is None or v is None:
                continue
            if abs(u.y_m - py) > replay_y_tol or abs(v.y_m - py) > replay_y_tol:
                continue
            if preferred_floor and m.floor_level and m.floor_level != preferred_floor and abs(u.y_m - py) > 0.02:
                continue
            dx = v.x_m - u.x_m
            dz = v.z_m - u.z_m
            len_sq = dx * dx + dz * dz
            if len_sq < 1e-6:
                continue
            t = ((px - u.x_m) * dx + (pz - u.z_m) * dz) / len_sq
            if not (0.03 < t < 0.97):
                continue
            proj_x = u.x_m + t * dx
            proj_z = u.z_m + t * dz
            perp_dist = hypot(px - proj_x, pz - proj_z)
            if perp_dist <= host_tol:
                if best_hit is None or perp_dist < best_hit[0]:
                    best_hit = (perp_dist, idx, m, u, v, proj_x, u.y_m, proj_z)

        if best_hit is None:
            return None

        _, _, host_m, u, v, proj_x, proj_y, proj_z = best_hit
        fl_host = host_m.floor_level or u.floor_level
        prev_node_count = len(nodes)
        mid_nid = get_or_create_node(proj_x, proj_y, proj_z, fl_host, "")
        mid_node = next(n for n in nodes if n.node_id == mid_nid)
        if len(nodes) > prev_node_count:
            split_junction_node_ids.add(mid_nid)
        if mid_nid in (u.node_id, v.node_id):
            return mid_node

        old_pair = (min(u.node_id, v.node_id), max(u.node_id, v.node_id))
        seen_member_pairs.discard(old_pair)
        if fl_host in level_beam_edges:
            level_beam_edges[fl_host].discard(old_pair)

        orig_end = host_m.end_node
        host_m.end_node = mid_nid
        host_m.length_m = round(
            sqrt((mid_node.x_m - u.x_m) ** 2 + (mid_node.y_m - u.y_m) ** 2 + (mid_node.z_m - u.z_m) ** 2),
            4,
        )
        seg2_mid = max((mm.member_id for mm in members), default=0) + 1
        seg2 = AnalyticalMember(
            member_id=seg2_mid,
            start_node=mid_nid,
            end_node=orig_end,
            member_type=host_m.member_type,
            floor_level=host_m.floor_level,
            grid_ref=host_m.grid_ref,
            length_m=round(
                sqrt((v.x_m - mid_node.x_m) ** 2 + (v.y_m - mid_node.y_m) ** 2 + (v.z_m - mid_node.z_m) ** 2),
                4,
            ),
            manual_override=host_m.manual_override,
        )
        members.append(seg2)

        # Do not mutate project.member_sizing inside pure geometry generation;
        # downstream ensure_all_members_sized() reconciles assignments for split segments.

        p1 = (min(u.node_id, mid_nid), max(u.node_id, mid_nid))
        p2 = (min(mid_nid, orig_end), max(mid_nid, orig_end))
        seen_member_pairs.add(p1)
        seen_member_pairs.add(p2)
        if u.floor_level == v.floor_level and fl_host in level_beam_edges:
            level_beam_edges[fl_host].add(p1)
            level_beam_edges[fl_host].add(p2)
        return mid_node

    for mb in ordered_manual_beams:
        sx, sy, sz = mb.start_xyz_m
        ex, ey, ez = mb.end_xyz_m
        na = _find_matching_node(sx, sy, sz)
        nb = _find_matching_node(ex, ey, ez)

        # If an endpoint lands on an existing same-floor beam interior (T-junction), split host beam
        if mb.member_type != "cantilever_beam":
            if na is None:
                na = _split_host_beam_for_point(sx, sy, sz, mb.floor_level)
            if nb is None:
                nb = _split_host_beam_for_point(ex, ey, ez, mb.floor_level)

        # Synthesize free-end cantilever tip node when exactly one endpoint matches an existing node
        if (na is None) ^ (nb is None):
            anchor = na if na is not None else nb
            assert anchor is not None
            tip_x, tip_y, tip_z = (ex, ey, ez) if na is not None else (sx, sy, sz)
            overhang_m = hypot(tip_x - anchor.x_m, tip_z - anchor.z_m)
            if 0.05 <= overhang_m <= max_cantilever_m and (
                mb.member_type == "cantilever_beam" or abs(tip_y - anchor.y_m) <= replay_y_tol
            ):
                prev_count = len(nodes)
                tip_nid = get_or_create_node(tip_x, anchor.y_m, tip_z, anchor.floor_level, "")
                tip_node = next(n for n in nodes if n.node_id == tip_nid)
                if len(nodes) > prev_count:
                    synthesized_tip_node_ids.add(tip_nid)
                if na is None:
                    na = tip_node
                else:
                    nb = tip_node

        if na is None or nb is None or na.node_id == nb.node_id:
            continue
        pair = (min(na.node_id, nb.node_id), max(na.node_id, nb.node_id))
        if pair in seen_member_pairs:
            continue
        length_m = round(
            sqrt((nb.x_m - na.x_m) ** 2 + (nb.y_m - na.y_m) ** 2 + (nb.z_m - na.z_m) ** 2),
            4,
        )
        if length_m < 0.05:
            continue
        fl_id = na.floor_level or mb.floor_level
        gref = mb.grid_ref or f"{na.grid_ref}-{nb.grid_ref}".strip("-") or "MANUAL"
        seen_member_pairs.add(pair)
        if (
            na.floor_level == nb.floor_level
            and fl_id in level_beam_edges
            and na.node_id not in synthesized_tip_node_ids
            and nb.node_id not in synthesized_tip_node_ids
        ):
            level_beam_edges[fl_id].add(pair)
        members.append(
            AnalyticalMember(
                member_id=len(members) + 1,
                start_node=na.node_id,
                end_node=nb.node_id,
                member_type=mb.member_type,
                floor_level=fl_id,
                grid_ref=gref,
                length_m=length_m,
                manual_override=True,
            )
        )

    # 4. Slab Panel Detection (suspended framing levels above base; roof framing excluded unless include_roof_slab=True)
    def _detect_slab_panels(include_subdivided: bool = False) -> list[SlabPanel]:
        detected: list[SlabPanel] = []
        if not opts.auto_detect_slab_panels:
            return detected
        for lv_idx, lv in enumerate(levels):
            if lv_idx == 0:
                continue
            if not opts.include_roof_slab and _is_roof_framing_level_id(lv.id):
                continue
            if include_subdivided:
                beam_nids_on_lv: set[int] = set()
                beams_on_lv: list[AnalyticalMember] = []
                for bm in members:
                    if bm.member_type == "column":
                        continue
                    na_b = next((n for n in nodes if n.node_id == bm.start_node), None)
                    nb_b = next((n for n in nodes if n.node_id == bm.end_node), None)
                    if na_b is None or nb_b is None:
                        continue
                    if bm.floor_level == lv.id or (
                        abs(na_b.y_m - lv.elevation_m) <= 0.05 and abs(nb_b.y_m - lv.elevation_m) <= 0.05
                    ):
                        beam_nids_on_lv.add(bm.start_node)
                        beam_nids_on_lv.add(bm.end_node)
                        beams_on_lv.append(bm)
                lv_nodes = [
                    n for n in nodes if n.floor_level == lv.id and n.node_id in beam_nids_on_lv
                ]
                bay_nodes = lv_nodes
            else:
                lv_nodes = [
                    n for n in nodes if n.floor_level == lv.id and n.node_id not in synthesized_tip_node_ids
                ]
                # Exclude mid-span T-junction split nodes from bay coordinate clustering so rectangular
                # slab bays remain intact while _side_is_connected walks through the split nodes.
                bay_nodes = [n for n in lv_nodes if n.node_id not in split_junction_node_ids]
                beams_on_lv = []

            beam_edges = level_beam_edges.get(lv.id, set())
            if len(lv_nodes) < 4 or len(beam_edges) < 4:
                continue

            xs = _cluster_coords([n.x_m for n in bay_nodes], tol)
            zs = _cluster_coords([n.z_m for n in bay_nodes], tol)
            lv_openings = _openings_for_level(project.openings, lv.id, levels)
            node_map_lv = {n.node_id: n for n in lv_nodes}

            def find_node(xv: float, zv: float) -> AnalyticalNode | None:
                for n in lv_nodes:
                    if abs(n.x_m - xv) <= tol and abs(n.z_m - zv) <= tol:
                        return n
                return None

            def _has_interior_crossing_beam(rx0: float, rx1: float, rz0: float, rz1: float) -> bool:
                for bm in beams_on_lv:
                    u = node_map_lv.get(bm.start_node)
                    v = node_map_lv.get(bm.end_node)
                    if u is None or v is None:
                        continue
                    mx = 0.5 * (u.x_m + v.x_m)
                    mz = 0.5 * (u.z_m + v.z_m)
                    if (rx0 + tol < mx < rx1 - tol) and (rz0 + tol < mz < rz1 - tol):
                        return True
                return False

            def _append_panel(panel_idx: int, x0: float, x1: float, z0: float, z1: float) -> None:
                lx_m = round(x1 - x0, 4)
                ly_m = round(z1 - z0, 4)
                gross_area = round(lx_m * ly_m, 4)
                deduction = 0.0
                for op in lv_openings:
                    clipped = _clip_polygon_to_rect(op.polygon_m, x0, z0, x1, z1)
                    deduction += _polygon_area(clipped)
                deduction = round(min(deduction, gross_area), 4)
                net_area = round(max(0.0, gross_area - deduction), 4)
                if net_area <= 0.10 * gross_area:
                    action = "void"
                elif max(lx_m, ly_m) / max(min(lx_m, ly_m), 1e-6) >= 2.0:
                    action = "one_way"
                else:
                    action = "two_way"
                detected.append(
                    SlabPanel(
                        panel_id=f"S-{lv.id}-{panel_idx}",
                        floor_level=lv.id,
                        polygon_m=[[x0, z0], [x1, z0], [x1, z1], [x0, z1]],
                        lx_m=lx_m,
                        ly_m=ly_m,
                        gross_area_sqm=gross_area,
                        opening_deduction_sqm=deduction,
                        net_area_sqm=net_area,
                        slab_action=action,
                    )
                )

            panel_idx = 0
            if not include_subdivided:
                for xi in range(len(xs) - 1):
                    x0, x1 = xs[xi], xs[xi + 1]
                    for zi in range(len(zs) - 1):
                        z0, z1 = zs[zi], zs[zi + 1]
                        n00 = find_node(x0, z0)
                        n10 = find_node(x1, z0)
                        n11 = find_node(x1, z1)
                        n01 = find_node(x0, z1)
                        if not (n00 and n10 and n11 and n01):
                            continue
                        bottom_ok = _side_is_connected(n00.node_id, n10.node_id, "z", z0, x0, x1, lv_nodes, beam_edges, tol)
                        top_ok = _side_is_connected(n01.node_id, n11.node_id, "z", z1, x0, x1, lv_nodes, beam_edges, tol)
                        left_ok = _side_is_connected(n00.node_id, n01.node_id, "x", x0, z0, z1, lv_nodes, beam_edges, tol)
                        right_ok = _side_is_connected(n10.node_id, n11.node_id, "x", x1, z0, z1, lv_nodes, beam_edges, tol)
                        if not (bottom_ok and top_ok and left_ok and right_ok):
                            continue
                        if x1 - x0 <= 0.05 or z1 - z0 <= 0.05:
                            continue
                        panel_idx += 1
                        _append_panel(panel_idx, x0, x1, z0, z1)
            else:
                emitted_rects: list[tuple[float, float, float, float]] = []
                for xi in range(len(xs) - 1):
                    x0 = xs[xi]
                    for zi in range(len(zs) - 1):
                        z0 = zs[zi]
                        n00 = find_node(x0, z0)
                        if n00 is None:
                            continue
                        matched_rect = None
                        for x1 in xs[xi + 1 :]:
                            if x1 - x0 <= 0.05:
                                continue
                            n10 = find_node(x1, z0)
                            if n10 is None or not _side_is_connected(n00.node_id, n10.node_id, "z", z0, x0, x1, lv_nodes, beam_edges, tol):
                                continue
                            for z1 in zs[zi + 1 :]:
                                if z1 - z0 <= 0.05:
                                    continue
                                n01 = find_node(x0, z1)
                                n11 = find_node(x1, z1)
                                if not (n01 and n11):
                                    continue
                                top_ok = _side_is_connected(n01.node_id, n11.node_id, "z", z1, x0, x1, lv_nodes, beam_edges, tol)
                                left_ok = _side_is_connected(n00.node_id, n01.node_id, "x", x0, z0, z1, lv_nodes, beam_edges, tol)
                                right_ok = _side_is_connected(n10.node_id, n11.node_id, "x", x1, z0, z1, lv_nodes, beam_edges, tol)
                                if not (top_ok and left_ok and right_ok):
                                    continue
                                if _has_interior_crossing_beam(x0, x1, z0, z1):
                                    continue
                                cx, cz = 0.5 * (x0 + x1), 0.5 * (z0 + z1)
                                if any(rx0 <= cx <= rx1 and rz0 <= cz <= rz1 for rx0, rx1, rz0, rz1 in emitted_rects):
                                    continue
                                matched_rect = (x0, x1, z0, z1)
                                break
                            if matched_rect is not None:
                                break
                        if matched_rect is not None:
                            emitted_rects.append(matched_rect)
                            panel_idx += 1
                            _append_panel(panel_idx, *matched_rect)
        return detected

    slab_panels: list[SlabPanel] = _detect_slab_panels(include_subdivided=False)

    # 4b. Opt-in deterministic per-floor (y > 0) post-processor:
    #     (a) node indexing -> (b) cantilevers -> (c) edge beams -> (d) secondary beams & panel subdivision
    if (
        opts.auto_detect_cantilevers
        or opts.auto_connect_edge_beams
        or opts.auto_insert_secondary_beams
    ):
        node_by_id = {n.node_id: n for n in nodes}
        base_elev = levels[0].elevation_m if levels else 0.0

        def _refresh_node_map() -> dict[int, AnalyticalNode]:
            nonlocal node_by_id
            node_by_id = {n.node_id: n for n in nodes}
            return node_by_id

        def _level_matches(raw_lvl: str, lv_idx: int, lv_id: str) -> bool:
            cleaned = (raw_lvl or "").strip()
            if not cleaned:
                return False
            if cleaned.upper() == "ALL" or cleaned.upper() == lv_id.strip().upper():
                return True
            return _resolve_level_index(cleaned, levels) == lv_idx

        def _same_floor_beams(lv_obj: Level) -> list[AnalyticalMember]:
            n_map = _refresh_node_map()
            out_beams: list[AnalyticalMember] = []
            for bm in members:
                if bm.member_type == "column":
                    continue
                u = n_map.get(bm.start_node)
                v = n_map.get(bm.end_node)
                if u is None or v is None:
                    continue
                if bm.floor_level == lv_obj.id or (
                    abs(u.y_m - lv_obj.elevation_m) <= 0.05 and abs(v.y_m - lv_obj.elevation_m) <= 0.05
                ):
                    out_beams.append(bm)
            return out_beams

        def _is_opening_crossed(ax: float, az: float, bx: float, bz: float, lv_ops: list[FloorOpening]) -> bool:
            if not lv_ops:
                return False
            mx, mz = 0.5 * (ax + bx), 0.5 * (az + bz)
            return any(_point_strictly_inside_polygon(mx, mz, op.polygon_m) for op in lv_ops)

        def _split_beam_at_existing_node(host_m: AnalyticalMember, mid_node: AnalyticalNode) -> bool:
            n_map = _refresh_node_map()
            u = n_map.get(host_m.start_node)
            v = n_map.get(host_m.end_node)
            if u is None or v is None or mid_node.node_id in (u.node_id, v.node_id):
                return False
            fl_host = host_m.floor_level or u.floor_level
            old_pair = (min(u.node_id, v.node_id), max(u.node_id, v.node_id))
            seen_member_pairs.discard(old_pair)
            if fl_host in level_beam_edges:
                level_beam_edges[fl_host].discard(old_pair)

            orig_end = host_m.end_node
            host_m.end_node = mid_node.node_id
            host_m.length_m = round(
                sqrt((mid_node.x_m - u.x_m) ** 2 + (mid_node.y_m - u.y_m) ** 2 + (mid_node.z_m - u.z_m) ** 2),
                4,
            )
            seg2_mid = max((mm.member_id for mm in members), default=0) + 1
            seg2 = AnalyticalMember(
                member_id=seg2_mid,
                start_node=mid_node.node_id,
                end_node=orig_end,
                member_type=host_m.member_type,
                floor_level=host_m.floor_level,
                grid_ref=host_m.grid_ref,
                length_m=round(
                    sqrt((v.x_m - mid_node.x_m) ** 2 + (v.y_m - mid_node.y_m) ** 2 + (v.z_m - mid_node.z_m) ** 2),
                    4,
                ),
                manual_override=host_m.manual_override,
                auto_generated=host_m.auto_generated,
            )
            members.append(seg2)
            p1 = (min(u.node_id, mid_node.node_id), max(u.node_id, mid_node.node_id))
            p2 = (min(mid_node.node_id, orig_end), max(mid_node.node_id, orig_end))
            seen_member_pairs.add(p1)
            seen_member_pairs.add(p2)
            if fl_host in level_beam_edges:
                level_beam_edges[fl_host].add(p1)
                level_beam_edges[fl_host].add(p2)
            return True

        def _ensure_t_junction_node(px: float, pz: float, lv_obj: Level, col_sup_ids: set[int]) -> AnalyticalNode | None:
            n_map = _refresh_node_map()
            existing = min(
                (
                    n
                    for n in nodes
                    if n.floor_level == lv_obj.id and hypot(n.x_m - px, n.z_m - pz) <= tol
                ),
                key=lambda n: hypot(n.x_m - px, n.z_m - pz),
                default=None,
            )
            host_tol = max(tol, 0.15)
            # Find any same-floor beam whose interior contains (px, pz)
            for bm in list(_same_floor_beams(lv_obj)):
                if bm.member_type in ("cantilever_beam", "edge_beam"):
                    continue
                u = n_map.get(bm.start_node)
                v = n_map.get(bm.end_node)
                if u is None or v is None:
                    continue
                dx = v.x_m - u.x_m
                dz = v.z_m - u.z_m
                len_sq = dx * dx + dz * dz
                if len_sq < 1e-6:
                    continue
                t = ((px - u.x_m) * dx + (pz - u.z_m) * dz) / len_sq
                if not (0.03 < t < 0.97):
                    continue
                proj_x = u.x_m + t * dx
                proj_z = u.z_m + t * dz
                if hypot(px - proj_x, pz - proj_z) <= host_tol:
                    if existing is None:
                        nid = get_or_create_node(proj_x, lv_obj.elevation_m, proj_z, lv_obj.id, "")
                        existing = _refresh_node_map()[nid]
                    if existing.node_id not in col_sup_ids:
                        split_junction_node_ids.add(existing.node_id)
                    _split_beam_at_existing_node(bm, existing)
                    return existing
            return existing

        col_endpoints: set[int] = set()
        for cm in members:
            if cm.member_type == "column":
                col_endpoints.add(cm.start_node)
                col_endpoints.add(cm.end_node)

        for lv_idx, lv in enumerate(levels):
            if lv_idx == 0 or lv.elevation_m <= max(base_elev, 0.0) + 1e-4:
                continue

            lv_openings = (
                _openings_for_level(project.openings, lv.id, levels)
                if opts.skip_beams_through_openings
                else []
            )

            # (a) Index column-supported vs floating nodes on lv within snap_tolerance_m
            lv_all_nodes = [n for n in nodes if n.floor_level == lv.id]
            col_nodes_raw = [n for n in lv_all_nodes if n.node_id in col_endpoints]
            col_supported_nids: set[int] = set()
            floating_nids: set[int] = set()
            for n in lv_all_nodes:
                if n.node_id in col_endpoints or any(
                    hypot(n.x_m - cn.x_m, n.z_m - cn.z_m) <= tol for cn in col_nodes_raw
                ):
                    col_supported_nids.add(n.node_id)
                elif not n.is_support:
                    floating_nids.add(n.node_id)

            # (b) Cantilever detection & overhang auto-projection
            if opts.auto_detect_cantilevers:
                col_supported_girder_beams = [
                    bm
                    for bm in _same_floor_beams(lv)
                    if bm.start_node in col_supported_nids and bm.end_node in col_supported_nids
                ]

                def _lies_on_col_girder_interior(pt_node: AnalyticalNode) -> bool:
                    if pt_node.node_id in split_junction_node_ids:
                        return True
                    n_map = _refresh_node_map()
                    for gb in col_supported_girder_beams:
                        u = n_map.get(gb.start_node)
                        v = n_map.get(gb.end_node)
                        if u is None or v is None:
                            continue
                        dx = v.x_m - u.x_m
                        dz = v.z_m - u.z_m
                        len_sq = dx * dx + dz * dz
                        if len_sq < 1e-6:
                            continue
                        t = ((pt_node.x_m - u.x_m) * dx + (pt_node.z_m - u.z_m) * dz) / len_sq
                        if 0.03 < t < 0.97:
                            px = u.x_m + t * dx
                            pz = u.z_m + t * dz
                            if hypot(pt_node.x_m - px, pt_node.z_m - pz) <= max(tol, 0.15):
                                return True
                    return False

                for bm in _same_floor_beams(lv):
                    if bm.member_type in ("tie_beam", "edge_beam", "secondary_beam", "trimmer_beam"):
                        continue
                    s_sup = bm.start_node in col_supported_nids
                    e_sup = bm.end_node in col_supported_nids
                    if s_sup ^ e_sup:
                        col_nid = bm.start_node if s_sup else bm.end_node
                        tip_nid = bm.end_node if s_sup else bm.start_node
                        tip_node = _refresh_node_map().get(tip_nid)
                        if tip_node is not None and not _lies_on_col_girder_interior(tip_node):
                            bm.member_type = "cantilever_beam"
                            bm.start_node = col_nid
                            bm.end_node = tip_nid
                            pair = (min(col_nid, tip_nid), max(col_nid, tip_nid))
                            level_beam_edges.setdefault(lv.id, set()).add(pair)
                            floating_nids.add(tip_nid)

                # Overhang auto-projection from architectural/slab footprint (> 0.25 m beyond column grid)
                fp_pts: list[tuple[float, float]] = []
                for sp in saved_slab_panels:
                    if sp.slab_action != "void" and _level_matches(sp.floor_level, lv_idx, lv.id):
                        for pt in sp.polygon_m:
                            fp_pts.append((float(pt[0]), float(pt[1])))
                for wl in project.chb_walls:
                    if _level_matches(wl.floor_level, lv_idx, lv.id):
                        fp_pts.append((float(wl.start_m[0]), float(wl.start_m[1])))
                        fp_pts.append((float(wl.end_m[0]), float(wl.end_m[1])))

                if fp_pts and col_nodes_raw:
                    c_min_x = min(n.x_m for n in col_nodes_raw)
                    c_max_x = max(n.x_m for n in col_nodes_raw)
                    c_min_z = min(n.z_m for n in col_nodes_raw)
                    c_max_z = max(n.z_m for n in col_nodes_raw)
                    f_min_x = min(p[0] for p in fp_pts)
                    f_max_x = max(p[0] for p in fp_pts)
                    f_min_z = min(p[1] for p in fp_pts)
                    f_max_z = max(p[1] for p in fp_pts)

                    projections: list[tuple[AnalyticalNode, float, float]] = []
                    if 0.25 < (c_min_x - f_min_x) <= 6.0:
                        for cn in col_nodes_raw:
                            if abs(cn.x_m - c_min_x) <= tol and (f_min_z - tol <= cn.z_m <= f_max_z + tol):
                                projections.append((cn, f_min_x, cn.z_m))
                    if 0.25 < (f_max_x - c_max_x) <= 6.0:
                        for cn in col_nodes_raw:
                            if abs(cn.x_m - c_max_x) <= tol and (f_min_z - tol <= cn.z_m <= f_max_z + tol):
                                projections.append((cn, f_max_x, cn.z_m))
                    if 0.25 < (c_min_z - f_min_z) <= 6.0:
                        for cn in col_nodes_raw:
                            if abs(cn.z_m - c_min_z) <= tol and (f_min_x - tol <= cn.x_m <= f_max_x + tol):
                                projections.append((cn, cn.x_m, f_min_z))
                    if 0.25 < (f_max_z - c_max_z) <= 6.0:
                        for cn in col_nodes_raw:
                            if abs(cn.z_m - c_max_z) <= tol and (f_min_x - tol <= cn.x_m <= f_max_x + tol):
                                projections.append((cn, cn.x_m, f_max_z))

                    for cn, tx, tz in sorted(projections, key=lambda item: (item[0].node_id, item[1], item[2])):
                        dx_p, dz_p = tx - cn.x_m, tz - cn.z_m
                        dist_p = round(hypot(dx_p, dz_p), 4)
                        if dist_p <= 0.25 or dist_p > 6.0:
                            continue
                        n_map = _refresh_node_map()
                        # Skip if cantilever already exists from cn in roughly same outward direction
                        already_dir = False
                        for bm in _same_floor_beams(lv):
                            if bm.member_type == "cantilever_beam" and bm.start_node == cn.node_id:
                                end_n = n_map.get(bm.end_node)
                                if end_n is not None:
                                    ex, ez = end_n.x_m - cn.x_m, end_n.z_m - cn.z_m
                                    el = hypot(ex, ez)
                                    if el > 1e-6 and ((ex * dx_p + ez * dz_p) / (el * dist_p)) > 0.9:
                                        already_dir = True
                                        break
                        if already_dir:
                            continue
                        if _is_opening_crossed(cn.x_m, cn.z_m, tx, tz, lv_openings):
                            continue
                        tip_nid = get_or_create_node(tx, lv.elevation_m, tz, lv.id, "")
                        pair = (min(cn.node_id, tip_nid), max(cn.node_id, tip_nid))
                        if cn.node_id == tip_nid or pair in seen_member_pairs:
                            continue
                        seen_member_pairs.add(pair)
                        level_beam_edges.setdefault(lv.id, set()).add(pair)
                        floating_nids.add(tip_nid)
                        members.append(
                            AnalyticalMember(
                                member_id=max((mm.member_id for mm in members), default=0) + 1,
                                start_node=cn.node_id,
                                end_node=tip_nid,
                                member_type="cantilever_beam",
                                floor_level=lv.id,
                                grid_ref=f"CANT-{cn.grid_ref or cn.node_id}",
                                length_m=dist_p,
                                auto_generated=True,
                            )
                        )

            # (c) Edge beams connecting adjacent cantilever tips
            if opts.auto_connect_edge_beams:
                cant_beams_lv = [
                    bm for bm in _same_floor_beams(lv) if bm.member_type == "cantilever_beam"
                ]
                tip_nids = {bm.end_node for bm in cant_beams_lv}
                for bm in _same_floor_beams(lv):
                    if bm.member_type not in ("cantilever_beam", "tie_beam"):
                        if bm.start_node in tip_nids and bm.end_node in tip_nids:
                            bm.member_type = "edge_beam"
                            pair = (min(bm.start_node, bm.end_node), max(bm.start_node, bm.end_node))
                            level_beam_edges.setdefault(lv.id, set()).add(pair)

                n_map = _refresh_node_map()
                tip_nodes = [n_map[nid] for nid in sorted(tip_nids) if nid in n_map]
                if len(tip_nodes) >= 2:
                    edge_candidates: list[tuple[AnalyticalNode, AnalyticalNode]] = []
                    for xc in _cluster_coords([n.x_m for n in tip_nodes], tol):
                        row_x = sorted([n for n in tip_nodes if abs(n.x_m - xc) <= tol], key=lambda n: n.z_m)
                        edge_candidates.extend(zip(row_x, row_x[1:]))
                    for zc in _cluster_coords([n.z_m for n in tip_nodes], tol):
                        row_z = sorted([n for n in tip_nodes if abs(n.z_m - zc) <= tol], key=lambda n: n.x_m)
                        edge_candidates.extend(zip(row_z, row_z[1:]))

                    for a, b in edge_candidates:
                        pair = (min(a.node_id, b.node_id), max(a.node_id, b.node_id))
                        if a.node_id == b.node_id or pair in seen_member_pairs:
                            continue
                        dist_e = round(hypot(b.x_m - a.x_m, b.z_m - a.z_m), 4)
                        if dist_e < 0.05 or dist_e > opts.max_beam_span_m:
                            continue
                        if _is_opening_crossed(a.x_m, a.z_m, b.x_m, b.z_m, lv_openings):
                            continue
                        if _is_omitted_beam(a, b, lv.id):
                            continue
                        seen_member_pairs.add(pair)
                        level_beam_edges.setdefault(lv.id, set()).add(pair)
                        members.append(
                            AnalyticalMember(
                                member_id=max((mm.member_id for mm in members), default=0) + 1,
                                start_node=a.node_id,
                                end_node=b.node_id,
                                member_type="edge_beam",
                                floor_level=lv.id,
                                grid_ref="EDGE",
                                length_m=dist_e,
                                auto_generated=True,
                            )
                        )

            # (d) Secondary beam classification, T-junction splitting & oversized slab panel subdivision
            if opts.auto_insert_secondary_beams:
                n_map = _refresh_node_map()
                for bm in list(_same_floor_beams(lv)):
                    if bm.member_type in ("cantilever_beam", "edge_beam", "tie_beam"):
                        continue
                    if bm.start_node not in col_supported_nids and bm.end_node not in col_supported_nids:
                        bm.member_type = "secondary_beam"
                        pair = (min(bm.start_node, bm.end_node), max(bm.start_node, bm.end_node))
                        level_beam_edges.setdefault(lv.id, set()).add(pair)
                        for ep_nid in (bm.start_node, bm.end_node):
                            ep_node = n_map.get(ep_nid)
                            if ep_node is None:
                                continue
                            for host in list(_same_floor_beams(lv)):
                                if host.member_id == bm.member_id or host.member_type in ("cantilever_beam", "edge_beam"):
                                    continue
                                if ep_nid in (host.start_node, host.end_node):
                                    continue
                                hu = n_map.get(host.start_node)
                                hv = n_map.get(host.end_node)
                                if hu is None or hv is None:
                                    continue
                                dx = hv.x_m - hu.x_m
                                dz = hv.z_m - hu.z_m
                                len_sq = dx * dx + dz * dz
                                if len_sq < 1e-6:
                                    continue
                                t = ((ep_node.x_m - hu.x_m) * dx + (ep_node.z_m - hu.z_m) * dz) / len_sq
                                if 0.03 < t < 0.97:
                                    px = hu.x_m + t * dx
                                    pz = hu.z_m + t * dz
                                    if hypot(ep_node.x_m - px, ep_node.z_m - pz) <= max(tol, 0.15):
                                        if ep_nid not in col_supported_nids:
                                            split_junction_node_ids.add(ep_nid)
                                        _split_beam_at_existing_node(host, ep_node)

                # Subdivide oversized slab panels on this floor
                current_lv_panels = [
                    sp for sp in _detect_slab_panels(include_subdivided=True) if sp.floor_level == lv.id
                ]
                for sp in current_lv_panels:
                    if sp.slab_action == "void":
                        continue
                    if min(sp.lx_m, sp.ly_m) <= opts.max_slab_panel_span_m + 1e-4:
                        continue
                    x0 = min(pt[0] for pt in sp.polygon_m)
                    x1 = max(pt[0] for pt in sp.polygon_m)
                    z0 = min(pt[1] for pt in sp.polygon_m)
                    z1 = max(pt[1] for pt in sp.polygon_m)
                    if sp.lx_m >= sp.ly_m:
                        # Split long X span -> secondary beams span shorter Z direction
                        n_sub = max(2, int(ceil(sp.lx_m / opts.max_slab_panel_span_m)))
                        lines_to_add = [
                            ((x0 + sp.lx_m * (k / n_sub), z0), (x0 + sp.lx_m * (k / n_sub), z1))
                            for k in range(1, n_sub)
                        ]
                    else:
                        # Split long Z span -> secondary beams span shorter X direction
                        n_sub = max(2, int(ceil(sp.ly_m / opts.max_slab_panel_span_m)))
                        lines_to_add = [
                            ((x0, z0 + sp.ly_m * (k / n_sub)), (x1, z0 + sp.ly_m * (k / n_sub)))
                            for k in range(1, n_sub)
                        ]

                    for (sx, sz), (ex, ez) in lines_to_add:
                        if _is_opening_crossed(sx, sz, ex, ez, lv_openings):
                            continue
                        na = _ensure_t_junction_node(sx, sz, lv, col_supported_nids)
                        nb = _ensure_t_junction_node(ex, ez, lv, col_supported_nids)
                        if na is None or nb is None or na.node_id == nb.node_id:
                            continue
                        pair = (min(na.node_id, nb.node_id), max(na.node_id, nb.node_id))
                        if pair in seen_member_pairs:
                            continue
                        dist_sb = round(hypot(nb.x_m - na.x_m, nb.z_m - na.z_m), 4)
                        if dist_sb < 0.05 or dist_sb > opts.max_beam_span_m:
                            continue
                        if _is_omitted_beam(na, nb, lv.id):
                            continue
                        seen_member_pairs.add(pair)
                        level_beam_edges.setdefault(lv.id, set()).add(pair)
                        members.append(
                            AnalyticalMember(
                                member_id=max((mm.member_id for mm in members), default=0) + 1,
                                start_node=na.node_id,
                                end_node=nb.node_id,
                                member_type="secondary_beam",
                                floor_level=lv.id,
                                grid_ref=f"SB-{sp.panel_id}",
                                length_m=dist_sb,
                                auto_generated=True,
                            )
                        )

        slab_panels = _detect_slab_panels(include_subdivided=True)

    # 5. Column Pedestal Drop to Top of Footing (keeps base tie beams at grade elevation)
    if opts.footing_depth_m > 1e-4:
        drop_m = round(opts.footing_depth_m, 4)
        supported_base_nodes = [
            n for n in list(nodes) if n.is_support and n.support_type in ("FIXED", "PINNED")
        ]
        for grade_node in supported_base_nodes:
            orig_support = grade_node.support_type
            orig_floor = grade_node.floor_level
            grade_node.is_support = False
            grade_node.support_type = "NONE"

            ftg_nid = len(nodes) + 1
            ftg_node = AnalyticalNode(
                node_id=ftg_nid,
                x_m=grade_node.x_m,
                y_m=round(grade_node.y_m - drop_m, 4),
                z_m=grade_node.z_m,
                floor_level=f"FTG_{orig_floor}",
                grid_ref=grade_node.grid_ref,
                is_support=True,
                support_type=orig_support,
            )
            nodes.append(ftg_node)
            members.append(
                AnalyticalMember(
                    member_id=len(members) + 1,
                    start_node=ftg_nid,
                    end_node=grade_node.node_id,
                    member_type="column",
                    floor_level=orig_floor,
                    grid_ref=grade_node.grid_ref,
                    length_m=drop_m,
                    manual_override=False,
                    is_pedestal=True,
                )
            )

    # 5b. Preserve explicit strap-footing tie beams between designated supports
    # (even when include_base_tie_beams=False)
    strap_designs = project.analysis_design.strap_footing_designs
    if strap_designs and nodes:
        final_node_by_id = {n.node_id: n for n in nodes}
        support_nodes = [n for n in nodes if n.is_support]
        strap_xz_tol = max(tol, 0.25)

        def _resolve_support_node(target_nid: int) -> AnalyticalNode | None:
            direct = final_node_by_id.get(target_nid)
            if direct is not None and direct.is_support:
                return direct
            prev_xz = prior_node_xz.get(target_nid)
            if prev_xz is not None:
                px, pz = prev_xz
                cand = min(
                    (n for n in support_nodes if hypot(n.x_m - px, n.z_m - pz) <= strap_xz_tol),
                    key=lambda n: hypot(n.x_m - px, n.z_m - pz),
                    default=None,
                )
                if cand is not None:
                    return cand
            return None

        for sf in strap_designs:
            na = _resolve_support_node(sf.exterior_node_id)
            nb = _resolve_support_node(sf.interior_node_id)
            if na is None or nb is None or na.node_id == nb.node_id:
                continue
            pair = (min(na.node_id, nb.node_id), max(na.node_id, nb.node_id))
            if pair in seen_member_pairs:
                continue
            dist_strap = round(
                sqrt((nb.x_m - na.x_m) ** 2 + (nb.y_m - na.y_m) ** 2 + (nb.z_m - na.z_m) ** 2),
                4,
            )
            if dist_strap < 0.05:
                continue
            seen_member_pairs.add(pair)
            members.append(
                AnalyticalMember(
                    member_id=len(members) + 1,
                    start_node=na.node_id,
                    end_node=nb.node_id,
                    member_type="tie_beam",
                    floor_level=na.floor_level,
                    grid_ref=sf.strap_id,
                    length_m=dist_strap,
                    manual_override=True,
                    auto_generated=False,
                )
            )

    model = StructuralModelState(
        generated_at=_utc_now(),
        options=opts,
        nodes=nodes,
        members=members,
        manual_beams=saved_manual_beams,
        omitted_beams=saved_omitted_beams,
        slab_panels=slab_panels,
        validation_issues=[],
        engineer_approved=False,
    )
    model.validation_issues = validate_structural_model(model) + info_issues
    return model


def find_outer_chamfer_pairs(
    nodes: list[AnalyticalNode],
    members: list[AnalyticalMember],
    floor_level: str,
    max_span_m: float = 12.0,
    tol: float = 0.15,
) -> list[tuple[AnalyticalNode, AnalyticalNode]]:
    """
    Detect true outer chamfered corner pairs (c1, c2) in adjacent 2x2 grid cells where
    3 of 4 corners are present and both (c1, c2) terminate at the missing corner
    without extending orthogonally past the cell (distinguishes chamfered corners like
    E-2 -> F-1 from re-entrant L-courtyards).
    """
    col_nids = {
        nid
        for m in members
        if m.member_type == "column"
        for nid in (m.start_node, m.end_node)
    }
    lv_nodes = [
        n
        for n in nodes
        if n.floor_level == floor_level and (n.node_id in col_nids or not n.is_support)
    ]
    if len(lv_nodes) < 3:
        return []

    xs = _cluster_coords([n.x_m for n in lv_nodes], tol)
    zs = _cluster_coords([n.z_m for n in lv_nodes], tol)
    if len(xs) < 2 or len(zs) < 2:
        return []

    grid_map: dict[tuple[int, int], AnalyticalNode] = {}
    for n in lv_nodes:
        ix = min(range(len(xs)), key=lambda i: abs(n.x_m - xs[i]))
        iz = min(range(len(zs)), key=lambda j: abs(n.z_m - zs[j]))
        if abs(n.x_m - xs[ix]) <= tol and abs(n.z_m - zs[iz]) <= tol:
            grid_map.setdefault((ix, iz), n)

    existing_edges = {
        (min(m.start_node, m.end_node), max(m.start_node, m.end_node))
        for m in members
        if m.member_type != "column"
    }

    pairs: list[tuple[AnalyticalNode, AnalyticalNode]] = []
    seen_pair_ids: set[tuple[int, int]] = set()
    for ix in range(len(xs) - 1):
        for iz in range(len(zs) - 1):
            slots = [(ix, iz), (ix + 1, iz), (ix, iz + 1), (ix + 1, iz + 1)]
            present = [s for s in slots if s in grid_map]
            missing = [s for s in slots if s not in grid_map]
            if len(present) != 3 or len(missing) != 1:
                continue
            mx, mz = missing[0]
            ox = (ix + 1) if mx == ix else ix
            oz = (iz + 1) if mz == iz else iz
            if (ox, oz) not in grid_map:
                continue
            c1 = grid_map[(mx, oz)]
            c2 = grid_map[(ox, mz)]
            # True convex chamfer check: no node on c1/c2's exterior side past the missing corner
            dx_dir = 1 if mx > ox else -1
            dz_dir = 1 if mz > oz else -1
            c1_extends_x = any(
                (n.x_m - c1.x_m) * dx_dir > tol and abs(n.z_m - c1.z_m) <= tol
                for n in lv_nodes
            )
            c1_extends_z = any(
                abs(n.x_m - c1.x_m) <= tol and (n.z_m - c1.z_m) * dz_dir > tol
                for n in lv_nodes
            )
            c2_extends_x = any(
                (n.x_m - c2.x_m) * dx_dir > tol and abs(n.z_m - c2.z_m) <= tol
                for n in lv_nodes
            )
            c2_extends_z = any(
                abs(n.x_m - c2.x_m) <= tol and (n.z_m - c2.z_m) * dz_dir > tol
                for n in lv_nodes
            )
            if c1_extends_z or c2_extends_x or (c1_extends_x and c2_extends_z):
                continue

            pair_key = (min(c1.node_id, c2.node_id), max(c1.node_id, c2.node_id))
            if pair_key in existing_edges or pair_key in seen_pair_ids:
                continue
            dist = hypot(c1.x_m - c2.x_m, c1.z_m - c2.z_m)
            if 0.05 <= dist <= max_span_m:
                seen_pair_ids.add(pair_key)
                pairs.append((c1, c2))
    return pairs
