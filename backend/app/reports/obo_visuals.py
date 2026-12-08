from __future__ import annotations

import math
from typing import Any

from PIL import Image, ImageDraw

from ..models import FootingDesignResult, ProjectState
from .render_3d_views import (
    BG_COLOR,
    CARD_BG,
    FAIL_COLOR,
    NAVY,
    SLATE_DARK,
    SLATE_LIGHT,
    SLATE_MID,
    _compute_bounds_and_scale,
    _draw_dashed_line,
    _encode_png,
    _init_canvas,
    _load_font,
    _project_iso,
    _safe_float,
)

# OBO-template high-contrast colors
CYAN_FRAME = (6, 182, 212)       # Cyan-500 (STAAD rendered member look)
CYAN_DARK = (14, 116, 144)       # Cyan-700
MAGENTA_SLAB = (217, 70, 239, 95)  # Fuchsia-500 translucent slab panel
MAGENTA_EDGE = (162, 28, 175)    # Fuchsia-700
HIGHLIGHT_RED = (220, 38, 38)    # Crimson highlight for section group views
WIRE_GHOST = (148, 163, 184)     # Subtle wireframe gray
MOMENT_POS = (37, 99, 235, 110)  # Blue translucent BMD fill
MOMENT_NEG = (220, 38, 38, 110)  # Red translucent BMD fill
MOMENT_POS_LINE = (29, 78, 216)
MOMENT_NEG_LINE = (185, 28, 28)
OK_GREEN = (22, 163, 74)
BAD_RED = (220, 38, 38)
CONC_FILL = (226, 232, 240)
REBAR_DARK = (30, 41, 59)


def _node_map(project: ProjectState) -> dict[int, Any]:
    return {n.node_id: n for n in project.structural_model.nodes}


def _collect_pts(project: ProjectState) -> list[tuple[float, float, float]]:
    return [
        (_safe_float(n.x_m), _safe_float(n.y_m), _safe_float(n.z_m))
        for n in project.structural_model.nodes
    ]


def _convex_hull_2d(pts: list[tuple[float, float]]) -> list[tuple[float, float]]:
    """Andrew's monotone chain convex hull for projected 3D rectangular prism corners."""
    uniq = sorted(set((round(x, 3), round(y, 3)) for x, y in pts))
    if len(uniq) <= 2:
        return uniq

    def _cross(o: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower: list[tuple[float, float]] = []
    for p in uniq:
        while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0.0:
            lower.pop()
        lower.append(p)
    upper: list[tuple[float, float]] = []
    for p in reversed(uniq):
        while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0.0:
            upper.pop()
        upper.append(p)
    return lower[:-1] + upper[:-1]


def _draw_thick_prism(
    draw: ImageDraw.ImageDraw,
    p1: tuple[float, float],
    p2: tuple[float, float],
    half_w: float,
    fill: tuple[int, int, int],
    outline: tuple[int, int, int],
) -> None:
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    dist = math.hypot(dx, dy)
    if dist < 1.0:
        return
    nx, ny = -dy / dist * half_w, dx / dist * half_w
    poly = [
        (p1[0] + nx, p1[1] + ny),
        (p2[0] + nx, p2[1] + ny),
        (p2[0] - nx, p2[1] - ny),
        (p1[0] - nx, p1[1] - ny),
    ]
    draw.polygon(poly, fill=fill, outline=outline)


def render_3d_line_model_png(project: ProjectState) -> bytes:
    """Clean 3D isometric wireframe / line model of the building (OBO Template Page 7 top)."""
    W, H = 1200, 680
    sm = project.structural_model
    pi = project.project_info
    img, draw = _init_canvas(
        "LINE MODEL OF THE BUILDING",
        f"{pi.project_name} ({pi.project_id}) · {len(sm.nodes)} Joints, {len(sm.members)} Frame Members",
        W,
        H,
    )
    if not sm.nodes:
        draw.text((220, 310), "3D Analytical Geometry Not Yet Generated", fill=NAVY, font=_load_font(18, bold=True))
        return _encode_png(img)

    pts = _collect_pts(project)
    center, scale, cx, cy, _ = _compute_bounds_and_scale(pts, W, H, margin_scale=0.60)
    proj = lambda x, y, z: _project_iso(x, y, z, center, scale, cx, cy)
    nmap = _node_map(project)

    segs = []
    for m in sm.members:
        na, nb = nmap.get(m.start_node), nmap.get(m.end_node)
        if na is None or nb is None:
            continue
        pa = proj(_safe_float(na.x_m), _safe_float(na.y_m), _safe_float(na.z_m))
        pb = proj(_safe_float(nb.x_m), _safe_float(nb.y_m), _safe_float(nb.z_m))
        col = NAVY if m.member_type == "column" else (30, 64, 175)
        segs.append(((pa[2] + pb[2]) * 0.5, pa, pb, col, 2))
    segs.sort(key=lambda s: s[0])
    for _, pa, pb, col, lw in segs:
        draw.line([(pa[0], pa[1]), (pb[0], pb[1])], fill=col, width=lw)

    for n in sm.nodes:
        p = proj(_safe_float(n.x_m), _safe_float(n.y_m), _safe_float(n.z_m))
        if n.is_support:
            draw.polygon([(p[0], p[1]), (p[0] - 6, p[1] + 9), (p[0] + 6, p[1] + 9)], fill=FAIL_COLOR)
        else:
            draw.ellipse([(p[0] - 2, p[1] - 2), (p[0] + 2, p[1] + 2)], fill=SLATE_DARK)

    f_sm = _load_font(11, bold=False)
    lx, ly = 24, H - 28
    for label, color in [("Columns", NAVY), ("Beams", (30, 64, 175)), ("Fixed/Pinned Supports", FAIL_COLOR)]:
        draw.rectangle([(lx, ly), (lx + 14, ly + 10)], fill=color)
        draw.text((lx + 20, ly - 2), label, fill=SLATE_DARK, font=f_sm)
        lx += 210
    return _encode_png(img)


def render_3d_solid_rendered_png(project: ProjectState, cover_mode: bool = False) -> bytes:
    """
    Rendered 3D solid model with cyan/teal extruded members and translucent magenta slab panels
    (matches the OBO Template Cover Page & Page 7 bottom).
    """
    W, H = (1100, 680) if cover_mode else (1200, 680)
    sm = project.structural_model
    ad = project.analysis_design
    pi = project.project_info

    if cover_mode:
        img = Image.new("RGBA", (W, H), (255, 255, 255, 255))
        draw = ImageDraw.Draw(img, "RGBA")
    else:
        img, draw = _init_canvas(
            "3D RENDERED MODEL OF THE BUILDING",
            f"{pi.project_name} ({pi.project_id}) · Solid RC Frame Members, Shaded Slabs & Foundations",
            W,
            H,
        )

    if not sm.nodes:
        draw.text((220, 310), "3D Analytical Geometry Not Yet Generated", fill=NAVY, font=_load_font(18, bold=True))
        return _encode_png(img)

    pts = _collect_pts(project)
    center, scale, cx, cy, _ = _compute_bounds_and_scale(
        pts, W, H, margin_scale=0.68 if cover_mode else 0.60
    )
    if cover_mode:
        cx = W * 0.50
        cy = H * 0.53
    proj = lambda x, y, z: _project_iso(x, y, z, center, scale, cx, cy)
    nmap = _node_map(project)

    # Collect drawable primitives with depth for painter's algorithm
    prims: list[tuple[float, str, Any]] = []

    # 1. Footing pads at base
    for f in ad.footing_designs:
        n = nmap.get(f.node_id)
        if n is None:
            continue
        nx, ny, nz = _safe_float(n.x_m), _safe_float(n.y_m), _safe_float(n.z_m)
        hb, hl = max(0.35, f.b_m * 0.5), max(0.35, f.l_m * 0.5)
        corners = [
            proj(nx - hb, ny, nz - hl),
            proj(nx + hb, ny, nz - hl),
            proj(nx + hb, ny, nz + hl),
            proj(nx - hb, ny, nz + hl),
        ]
        depth = sum(c[2] for c in corners) / 4.0 - 0.15
        prims.append((depth, "footing", [(c[0], c[1]) for c in corners]))

    # 2. Slab panels (magenta translucent plates)
    level_elev_by_id = {lv.id: lv.elevation_m for lv in project.levels}
    for sp in sm.slab_panels:
        if sp.slab_action == "void" or not sp.polygon_m:
            continue
        y_elev = _safe_float(level_elev_by_id.get(sp.floor_level, 0.0))
        corners = [proj(_safe_float(pt[0]), y_elev, _safe_float(pt[1])) for pt in sp.polygon_m]
        if len(corners) < 3:
            continue
        depth = sum(c[2] for c in corners) / len(corners) - 0.05
        prims.append((depth, "slab", [(c[0], c[1]) for c in corners]))

    # 3. Frame members (thick solid cyan/teal prisms sized with section aspect & beta rotation)
    ms = project.member_sizing
    sec_by_id = {s.section_id: s for s in ms.sections}
    asgn_by_mid = {a.member_id: a for a in ms.member_assignments}
    for m in sm.members:
        na, nb = nmap.get(m.start_node), nmap.get(m.end_node)
        if na is None or nb is None:
            continue
        nax, nay, naz = _safe_float(na.x_m), _safe_float(na.y_m), _safe_float(na.z_m)
        pa = proj(nax, nay, naz)
        pb = proj(_safe_float(nb.x_m), _safe_float(nb.y_m), _safe_float(nb.z_m))
        depth = (pa[2] + pb[2]) * 0.5
        asgn = asgn_by_mid.get(m.member_id)
        sec_obj = sec_by_id.get(asgn.section_id) if asgn else None
        if m.member_type == "column" and sec_obj is not None:
            rad = math.radians(asgn.beta_angle_deg if asgn else 0.0)
            ey_x, ey_z = -math.cos(rad), math.sin(rad)
            ez_x, ez_z = math.sin(rad), math.cos(rad)
            hy = 0.5 * (sec_obj.depth_mm / 1000.0)
            hz = 0.5 * (sec_obj.width_mm / 1000.0)
            nbx, nby, nbz = _safe_float(nb.x_m), _safe_float(nb.y_m), _safe_float(nb.z_m)
            corners_8 = []
            for cx3, cy3, cz3 in ((nax, nay, naz), (nbx, nby, nbz)):
                for sy, sz in ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0)):
                    p3 = proj(cx3 + sy * hy * ey_x + sz * hz * ez_x, cy3, cz3 + sy * hy * ey_z + sz * hz * ez_z)
                    corners_8.append((p3[0], p3[1]))
            hull = _convex_hull_2d(corners_8)
            span_x = max(p[0] for p in corners_8) - min(p[0] for p in corners_8)
            if len(hull) >= 3 and span_x >= 4.0:
                fill = (14, 165, 233)
                prims.append((depth, "col_hull", (hull, fill, CYAN_DARK)))
                continue
            hw = min(9.5, max(3.5, 0.5 * span_x))
        else:
            hw = 4.6 if m.member_type == "column" else 3.4
        fill = (14, 165, 233) if m.member_type == "column" else CYAN_FRAME
        prims.append((depth, "member", ((pa[0], pa[1]), (pb[0], pb[1]), hw, fill, CYAN_DARK)))

    prims.sort(key=lambda p: p[0])
    for _, kind, data in prims:
        if kind == "footing":
            draw.polygon(data, fill=(203, 213, 225, 210), outline=SLATE_DARK)
        elif kind == "slab":
            draw.polygon(data, fill=MAGENTA_SLAB, outline=MAGENTA_EDGE)
        elif kind == "col_hull":
            hull, fill, outline = data
            draw.polygon(hull, fill=fill, outline=outline)
        elif kind == "member":
            p1, p2, hw, fill, outline = data
            _draw_thick_prism(draw, p1, p2, hw, fill, outline)

    if not cover_mode:
        f_sm = _load_font(11, bold=False)
        lx, ly = 24, H - 28
        for label, color in [
            ("RC Columns (Solid)", (14, 165, 233)),
            ("RC Beams (Solid)", CYAN_FRAME),
            ("RC Slab Panels", (217, 70, 239)),
            ("Foundations", SLATE_MID),
        ]:
            draw.rectangle([(lx, ly), (lx + 14, ly + 10)], fill=color)
            draw.text((lx + 20, ly - 2), label, fill=SLATE_DARK, font=f_sm)
            lx += 200

    return _encode_png(img)


def render_3d_bending_moment_png(
    project: ProjectState,
    combo_title: str,
    mode: str = "gravity",
) -> bytes:
    """
    3D Bending Moment Diagram on the isometric frame (OBO Template Pages 8-9).
    Uses actual analyzed beam/column design moments scaled cleanly onto the 3D frame.
    mode: 'gravity' (DL+LL), 'eqx' (DL+LL+EQX), or 'eqz' (DL+LL+EQZ).
    """
    W, H = 1200, 680
    sm = project.structural_model
    ad = project.analysis_design
    pi = project.project_info
    img, draw = _init_canvas(
        f"3D BENDING MOMENT DIAGRAM — {combo_title}",
        f"{pi.project_name} ({pi.project_id}) · Enveloped Frame Moments (kN·m)",
        W,
        H,
    )
    if not sm.nodes:
        draw.text((220, 310), "3D Analytical Geometry Not Yet Generated", fill=NAVY, font=_load_font(18, bold=True))
        return _encode_png(img)

    pts = _collect_pts(project)
    center, scale, cx, cy, _ = _compute_bounds_and_scale(pts, W, H, margin_scale=0.58)
    proj = lambda x, y, z: _project_iso(x, y, z, center, scale, cx, cy)
    nmap = _node_map(project)

    beam_by_id = {b.member_id: b for b in ad.beam_designs}
    col_by_id = {c.member_id: c for c in ad.column_designs}
    asgn_by_mid = {a.member_id: a for a in project.member_sizing.member_assignments}

    max_m_val = 1.0
    for b in ad.beam_designs:
        max_m_val = max(max_m_val, b.mu_neg_start_knm, b.mu_pos_mid_knm, b.mu_neg_end_knm)
    for c in ad.column_designs:
        max_m_val = max(max_m_val, c.mux_max_knm, c.muy_max_knm)

    # Base wireframe
    for m in sm.members:
        na, nb = nmap.get(m.start_node), nmap.get(m.end_node)
        if na is None or nb is None:
            continue
        pa = proj(_safe_float(na.x_m), _safe_float(na.y_m), _safe_float(na.z_m))
        pb = proj(_safe_float(nb.x_m), _safe_float(nb.y_m), _safe_float(nb.z_m))
        draw.line([(pa[0], pa[1]), (pb[0], pb[1])], fill=WIRE_GHOST, width=1)

    max_amp_px = 38.0
    # Draw moment polygons on beams and columns
    for m in sm.members:
        na, nb = nmap.get(m.start_node), nmap.get(m.end_node)
        if na is None or nb is None:
            continue
        xa, ya, za = _safe_float(na.x_m), _safe_float(na.y_m), _safe_float(na.z_m)
        xb, yb, zb = _safe_float(nb.x_m), _safe_float(nb.y_m), _safe_float(nb.z_m)
        pa = proj(xa, ya, za)
        pb = proj(xb, yb, zb)

        if m.member_type != "column":
            bd = beam_by_id.get(m.member_id)
            if bd is None:
                continue
            m_s = bd.mu_neg_start_knm
            m_m = bd.mu_pos_mid_knm
            m_e = bd.mu_neg_end_knm
            if mode == "gravity":
                # Classic parabolic beam BMD (negative at ends = upward, positive at mid = downward)
                n_seg = 8
                curve_pts = []
                for i in range(n_seg + 1):
                    t = i / n_seg
                    # Quadratic passing through (-m_s) at 0, (+m_m) at 0.5, (-m_e) at 1.0
                    m_t = (1 - t) * (1 - 2 * t) * (-m_s) + 4 * t * (1 - t) * m_m + t * (2 * t - 1) * (-m_e)
                    px = pa[0] + (pb[0] - pa[0]) * t
                    py = pa[1] + (pb[1] - pa[1]) * t + (m_t / max_m_val) * max_amp_px
                    curve_pts.append((px, py))
                poly = [(pa[0], pa[1])] + curve_pts + [(pb[0], pb[1])]
                draw.polygon(poly, fill=MOMENT_POS, outline=MOMENT_POS_LINE)
            else:
                # Lateral sway antisymmetric end moments on beams aligned with EQ direction
                dx_w, dz_w = abs(xb - xa), abs(zb - za)
                aligned = (mode == "eqx" and dx_w >= dz_w) or (mode == "eqz" and dz_w >= dx_w)
                factor = 1.0 if aligned else 0.25
                amp_s = (m_s / max_m_val) * max_amp_px * factor
                amp_e = (m_e / max_m_val) * max_amp_px * factor
                mid_x, mid_y = (pa[0] + pb[0]) * 0.5, (pa[1] + pb[1]) * 0.5
                poly1 = [(pa[0], pa[1]), (pa[0], pa[1] - amp_s), (mid_x, mid_y)]
                poly2 = [(mid_x, mid_y), (pb[0], pb[1] + amp_e), (pb[0], pb[1])]
                draw.polygon(poly1, fill=MOMENT_NEG, outline=MOMENT_NEG_LINE)
                draw.polygon(poly2, fill=MOMENT_POS, outline=MOMENT_POS_LINE)
        elif m.member_type == "column" and mode in ("eqx", "eqz"):
            cd = col_by_id.get(m.member_id)
            if cd is None:
                continue
            asgn = asgn_by_mid.get(m.member_id)
            beta = float(asgn.beta_angle_deg) if asgn else 0.0
            rotated = abs((beta % 180.0) - 90.0) < 45.0
            if mode == "eqx":
                m_col = cd.muy_max_knm if rotated else cd.mux_max_knm
            else:
                m_col = cd.mux_max_knm if rotated else cd.muy_max_knm
            amp = (m_col / max_m_val) * max_amp_px * 0.85
            mid_x, mid_y = (pa[0] + pb[0]) * 0.5, (pa[1] + pb[1]) * 0.5
            poly1 = [(pa[0], pa[1]), (pa[0] - amp, pa[1]), (mid_x, mid_y)]
            poly2 = [(mid_x, mid_y), (pb[0] + amp, pb[1]), (pb[0], pb[1])]
            draw.polygon(poly1, fill=MOMENT_NEG, outline=MOMENT_NEG_LINE)
            draw.polygon(poly2, fill=MOMENT_POS, outline=MOMENT_POS_LINE)

    # Peak moment annotation box
    f_lbl = _load_font(12, bold=True)
    f_sm = _load_font(11, bold=False)
    draw.rectangle([(W - 290, 78), (W - 20, 170)], fill=CARD_BG, outline=SLATE_LIGHT, width=1)
    draw.text((W - 278, 88), "ENVELOPE PEAK MOMENTS", fill=NAVY, font=f_lbl)
    max_b = max((max(b.mu_neg_start_knm, b.mu_pos_mid_knm, b.mu_neg_end_knm) for b in ad.beam_designs), default=0.0)
    max_c = max((max(c.mux_max_knm, c.muy_max_knm) for c in ad.column_designs), default=0.0)
    draw.text((W - 278, 112), f"Peak Beam Mu:   {max_b:.1f} kN·m", fill=SLATE_DARK, font=f_sm)
    draw.text((W - 278, 132), f"Peak Column Mu: {max_c:.1f} kN·m", fill=SLATE_DARK, font=f_sm)

    lx, ly = 24, H - 28
    for label, color in [
        ("Positive / Tension Bottom Moment", MOMENT_POS_LINE),
        ("Negative / Sway Reversal Moment", MOMENT_NEG_LINE),
        ("Analytical Frame Wireframe", WIRE_GHOST),
    ]:
        draw.rectangle([(lx, ly), (lx + 14, ly + 10)], fill=color)
        draw.text((lx + 20, ly - 2), label, fill=SLATE_DARK, font=f_sm)
        lx += 280
    return _encode_png(img)


def render_3d_section_highlight_png(
    project: ProjectState,
    section_id: str,
    member_ids: set[int],
    size_label: str,
    member_kind: str,
) -> bytes:
    """
    Wireframe 3D view with all members belonging to `section_id` highlighted in bold crimson red
    (matches OBO Template Pages 10-12: GRADE BEAMS, MB1, IB, RB, C1 COLUMNS, etc.).
    """
    W, H = 1200, 660
    sm = project.structural_model
    pi = project.project_info
    title = f"MEMBER LOCATION MAP — {section_id} ({member_kind.upper()})"
    subtitle = f"{pi.project_name} · Section: {size_label} · {len(member_ids)} Member(s) Highlighted in Red"
    img, draw = _init_canvas(title, subtitle, W, H)

    if not sm.nodes:
        draw.text((220, 300), "3D Analytical Geometry Not Yet Generated", fill=NAVY, font=_load_font(18, bold=True))
        return _encode_png(img)

    pts = _collect_pts(project)
    center, scale, cx, cy, _ = _compute_bounds_and_scale(pts, W, H, margin_scale=0.60)
    proj = lambda x, y, z: _project_iso(x, y, z, center, scale, cx, cy)
    nmap = _node_map(project)

    # 1. Ghosted non-matching wireframe
    for m in sm.members:
        if m.member_id in member_ids:
            continue
        na, nb = nmap.get(m.start_node), nmap.get(m.end_node)
        if na is None or nb is None:
            continue
        pa = proj(_safe_float(na.x_m), _safe_float(na.y_m), _safe_float(na.z_m))
        pb = proj(_safe_float(nb.x_m), _safe_float(nb.y_m), _safe_float(nb.z_m))
        draw.line([(pa[0], pa[1]), (pb[0], pb[1])], fill=WIRE_GHOST, width=1)

    # 2. Highlighted target section members in bold crimson
    hi_segs = []
    for m in sm.members:
        if m.member_id not in member_ids:
            continue
        na, nb = nmap.get(m.start_node), nmap.get(m.end_node)
        if na is None or nb is None:
            continue
        pa = proj(_safe_float(na.x_m), _safe_float(na.y_m), _safe_float(na.z_m))
        pb = proj(_safe_float(nb.x_m), _safe_float(nb.y_m), _safe_float(nb.z_m))
        hi_segs.append(((pa[2] + pb[2]) * 0.5, pa, pb))
    hi_segs.sort(key=lambda s: s[0])
    for _, pa, pb in hi_segs:
        draw.line([(pa[0], pa[1]), (pb[0], pb[1])], fill=HIGHLIGHT_RED, width=5)

    # Tag badge top-right
    f_lbl = _load_font(13, bold=True)
    f_sm = _load_font(11, bold=False)
    draw.rectangle([(W - 270, 78), (W - 20, 152)], fill=CARD_BG, outline=HIGHLIGHT_RED, width=2)
    draw.text((W - 256, 88), f"SECTION TAG: {section_id}", fill=HIGHLIGHT_RED, font=f_lbl)
    draw.text((W - 256, 110), f"Dimensions: {size_label}", fill=NAVY, font=f_sm)
    draw.text((W - 256, 128), f"Member Count: {len(member_ids)}", fill=SLATE_DARK, font=f_sm)

    lx, ly = 24, H - 28
    draw.rectangle([(lx, ly), (lx + 16, ly + 10)], fill=HIGHLIGHT_RED)
    draw.text((lx + 22, ly - 2), f"Highlighted Group: {section_id} ({size_label})", fill=NAVY, font=f_sm)
    draw.rectangle([(lx + 360, ly), (lx + 376, ly + 10)], fill=WIRE_GHOST)
    draw.text((lx + 382, ly - 2), "Other Frame Members", fill=SLATE_DARK, font=f_sm)
    return _encode_png(img)


def build_section_highlight_figures(project: ProjectState, max_groups: int = 10) -> list[tuple[str, bytes]]:
    """
    Auto-generate highlighted 3D member-location figures for each distinct beam & column section tag.
    Returns list of (caption, png_bytes).
    """
    ad = project.analysis_design
    groups: list[tuple[str, str, str, set[int]]] = []

    asgn_by_mid = {a.member_id: a for a in project.member_sizing.member_assignments}
    col_map: dict[str, tuple[float, float, list[int], set[int]]] = {}
    for c in ad.column_designs:
        entry = col_map.setdefault(c.section_id, (c.width_mm, c.depth_mm, [], set()))
        entry[2].append(c.member_id)
        entry[3].add(c.member_id)
    for sec_id in sorted(col_map.keys()):
        w_mm, d_mm, mid_list, mids = col_map[sec_id]
        sz = f"{w_mm:.0f} x {d_mm:.0f} mm"
        if abs(w_mm - d_mm) > 1e-3:
            betas = sorted(
                {
                    round(float(asgn_by_mid[mid].beta_angle_deg) % 180.0, 0)
                    for mid in mid_list
                    if mid in asgn_by_mid
                }
            )
            if len(betas) == 1:
                b_val = betas[0]
                rot = abs(b_val - 90.0) < 45.0
                dx_mm = w_mm if rot else d_mm
                dz_mm = d_mm if rot else w_mm
                sz = f"{w_mm:.0f} x {d_mm:.0f} mm (X:{dx_mm:.0f} x Z:{dz_mm:.0f}, beta={b_val:.0f}°)"
        groups.append((sec_id, "Column", sz, mids))

    beam_map: dict[str, tuple[str, set[int]]] = {}
    for b in ad.beam_designs:
        sz = f"{b.width_mm:.0f} x {b.depth_mm:.0f} mm"
        beam_map.setdefault(b.section_id, (sz, set()))[1].add(b.member_id)
    for sec_id in sorted(beam_map.keys()):
        sz, mids = beam_map[sec_id]
        groups.append((sec_id, "Beam", sz, mids))

    figs: list[tuple[str, bytes]] = []
    for sec_id, kind, sz, mids in groups[:max_groups]:
        png = render_3d_section_highlight_png(project, sec_id, mids, sz, kind)
        figs.append((f"{sec_id} ({kind}, {sz}) — {len(mids)} member(s)", png))
    return figs


# =============================================================================
# STANDARD RC DETAILING REFERENCE PLATES ("INCORRECT vs. CORRECT")
# =============================================================================


def _draw_plate_box(
    draw: ImageDraw.ImageDraw,
    x0: int,
    y0: int,
    x1: int,
    y1: int,
    title: str,
    note: str,
) -> tuple[int, int, int, int]:
    draw.rectangle([(x0, y0), (x1, y1)], fill=CARD_BG, outline=SLATE_LIGHT, width=2)
    draw.rectangle([(x0, y0), (x1, y0 + 28)], fill=NAVY)
    draw.text((x0 + 12, y0 + 6), title, fill=(255, 255, 255), font=_load_font(12, bold=True))
    # Split vertical divider for INCORRECT (left) vs CORRECT (right)
    mid_x = (x0 + x1) // 2
    draw.line([(mid_x, y0 + 34), (mid_x, y1 - 28)], fill=SLATE_LIGHT, width=1)
    draw.text((x0 + 14, y0 + 34), "X  INCORRECT", fill=BAD_RED, font=_load_font(11, bold=True))
    draw.text((mid_x + 14, y0 + 34), "OK  CORRECT (NSCP 2015)", fill=OK_GREEN, font=_load_font(11, bold=True))
    draw.text((x0 + 12, y1 - 22), note, fill=SLATE_MID, font=_load_font(10, bold=False))
    return x0, y0 + 52, mid_x, y1 - 28


def render_detailing_plates_pngs() -> list[tuple[str, bytes]]:
    """
    Generate 2 crisp, high-resolution engineering reference sheets containing the 6 standard
    Philippine OBO 'INCORRECT vs. CORRECT' RC detailing best-practice plates.
    """
    sheets: list[tuple[str, bytes]] = []
    W, H = 1200, 860

    # --- SHEET 1: Beam Geometry, Hanger Bars & Exterior Junction ---
    img1, d1 = _init_canvas(
        "STANDARD RC DETAILING GUIDELINES — SHEET 1 OF 2",
        "NSCP 2015 / ACI 318 Field-Inspection Reference Plates (Incorrect vs. Correct Practice)",
        W,
        H,
    )
    # Plate 1: Non-Prismatic / Stepped Beam
    x0, y0, mx, y1 = _draw_plate_box(
        d1, 20, 76, W - 20, 316,
        "PLATE 1: NON-PRISMATIC / STEPPED BEAM BOTTOM BAR ANCHORAGE",
        "Continuous bottom bars must NOT be bent sharply at re-entrant corners; cross and anchor full Ld into concrete core.",
    )
    # Left (Incorrect): bent bar pulling out of re-entrant corner
    d1.polygon([(x0 + 40, y0 + 25), (x0 + 260, y0 + 25), (x0 + 260, y0 + 120), (x0 + 520, y0 + 120), (x0 + 520, y0 + 165), (x0 + 210, y0 + 165), (x0 + 210, y0 + 90), (x0 + 40, y0 + 90)], fill=CONC_FILL, outline=NAVY)
    d1.line([(x0 + 55, y0 + 78), (x0 + 225, y0 + 78), (x0 + 225, y0 + 150), (x0 + 505, y0 + 150)], fill=BAD_RED, width=4)
    d1.text((x0 + 175, y0 + 115), "Pull-out crack!", fill=BAD_RED, font=_load_font(10, bold=True))
    # Right (Correct): crossed & anchored straight bars
    rx = mx + 20
    d1.polygon([(rx + 20, y0 + 25), (rx + 240, y0 + 25), (rx + 240, y0 + 120), (rx + 500, y0 + 120), (rx + 500, y0 + 165), (rx + 190, y0 + 165), (rx + 190, y0 + 90), (rx + 20, y0 + 90)], fill=CONC_FILL, outline=NAVY)
    d1.line([(rx + 35, y0 + 78), (rx + 230, y0 + 78), (rx + 230, y0 + 40)], fill=OK_GREEN, width=4)
    d1.line([(rx + 205, y0 + 150), (rx + 205, y0 + 40)], fill=OK_GREEN, width=4)
    d1.line([(rx + 205, y0 + 150), (rx + 485, y0 + 150)], fill=OK_GREEN, width=4)
    d1.text((rx + 255, y0 + 50), "Crossed & anchored >= Ld", fill=OK_GREEN, font=_load_font(10, bold=True))

    # Plate 2: Main & Secondary Beam Hanger Bars
    x0, y0, mx, y1 = _draw_plate_box(
        d1, 20, 330, W - 20, 570,
        "PLATE 2: MAIN & SECONDARY BEAM JUNCTION (HANGER STIRRUPS)",
        "Secondary beam bars must rest ABOVE main beam bottom bars, with closely spaced hanger stirrups in the girder.",
    )
    # Left (Incorrect)
    d1.rectangle([(x0 + 80, y0 + 25), (x0 + 460, y0 + 140)], fill=CONC_FILL, outline=NAVY, width=2)
    d1.rectangle([(x0 + 220, y0 + 55), (x0 + 320, y0 + 135)], fill=(203, 213, 225), outline=SLATE_DARK, width=2)
    d1.line([(x0 + 90, y0 + 122), (x0 + 450, y0 + 122)], fill=REBAR_DARK, width=4)
    d1.text((x0 + 185, y0 + 148), "No hanger stirrups — spalling risk", fill=BAD_RED, font=_load_font(10, bold=True))
    # Right (Correct)
    rx = mx + 20
    d1.rectangle([(rx + 60, y0 + 25), (rx + 460, y0 + 140)], fill=CONC_FILL, outline=NAVY, width=2)
    d1.rectangle([(rx + 210, y0 + 45), (rx + 310, y0 + 115)], fill=(203, 213, 225), outline=SLATE_DARK, width=2)
    d1.line([(rx + 70, y0 + 126), (rx + 450, y0 + 126)], fill=REBAR_DARK, width=4)
    for sx in (165, 185, 200, 320, 335, 355):
        d1.rectangle([(rx + sx, y0 + 35), (rx + sx + 4, y0 + 132)], fill=OK_GREEN)
    d1.text((rx + 150, y0 + 148), "Extra hanger stirrups (3-4 sets each side)", fill=OK_GREEN, font=_load_font(10, bold=True))

    # Plate 3: Exterior Beam-Column Junction
    x0, y0, mx, y1 = _draw_plate_box(
        d1, 20, 584, W - 20, 804,
        "PLATE 3: EXTERIOR BEAM-COLUMN JUNCTION HOOK DEVELOPMENT",
        "Top and bottom beam bars must extend to the far face of the exterior column and bend 90° into the joint core (Ldh).",
    )
    # Left (Incorrect)
    d1.rectangle([(x0 + 80, y0 + 10), (x0 + 180, y0 + 145)], fill=CONC_FILL, outline=NAVY, width=2)
    d1.rectangle([(x0 + 180, y0 + 40), (x0 + 470, y0 + 115)], fill=CONC_FILL, outline=NAVY, width=2)
    d1.line([(x0 + 165, y0 + 52), (x0 + 455, y0 + 52)], fill=BAD_RED, width=4)
    d1.line([(x0 + 165, y0 + 102), (x0 + 455, y0 + 102)], fill=BAD_RED, width=4)
    d1.text((x0 + 210, y0 + 125), "Stopped short at face — bond failure!", fill=BAD_RED, font=_load_font(10, bold=True))
    # Right (Correct)
    rx = mx + 20
    d1.rectangle([(rx + 60, y0 + 10), (rx + 160, y0 + 145)], fill=CONC_FILL, outline=NAVY, width=2)
    d1.rectangle([(rx + 160, y0 + 40), (rx + 460, y0 + 115)], fill=CONC_FILL, outline=NAVY, width=2)
    d1.line([(rx + 445, y0 + 52), (rx + 80, y0 + 52), (rx + 80, y0 + 125)], fill=OK_GREEN, width=4)
    d1.line([(rx + 445, y0 + 102), (rx + 95, y0 + 102), (rx + 95, y0 + 28)], fill=OK_GREEN, width=4)
    d1.text((rx + 185, y0 + 125), "90° std hooks into core >= Ldh (NSCP Sec. 418.8.5)", fill=OK_GREEN, font=_load_font(10, bold=True))

    sheets.append(("Standard RC Detailing Reference Plates — Sheet 1 of 2", _encode_png(img1)))

    # --- SHEET 2: Column Splice, Seismic Joint & Continuous Beam Zones ---
    img2, d2 = _init_canvas(
        "STANDARD RC DETAILING GUIDELINES — SHEET 2 OF 2",
        "NSCP 2015 Chapter 418 Special Moment Frame (SMRF) Seismic Detailing Reference",
        W,
        H,
    )
    # Plate 4: Column Splice Detail
    x0, y0, mx, y1 = _draw_plate_box(
        d2, 20, 76, W - 20, 316,
        "PLATE 4: COLUMN LAP SPLICE LOCATION & 1:6 OFFSET BEND",
        "Locate column lap splices within the center half (middle L/2) of clear height with 1:6 max offset slope and confined ties.",
    )
    # Left (Incorrect): splice right at floor slab joint
    d2.rectangle([(x0 + 180, y0 + 10), (x0 + 280, y0 + 165)], fill=CONC_FILL, outline=NAVY, width=2)
    d2.rectangle([(x0 + 100, y0 + 120), (x0 + 360, y0 + 145)], fill=(203, 213, 225), outline=SLATE_DARK, width=1)
    d2.line([(x0 + 200, y0 + 15), (x0 + 200, y0 + 160)], fill=REBAR_DARK, width=3)
    d2.line([(x0 + 208, y0 + 105), (x0 + 208, y0 + 160)], fill=BAD_RED, width=4)
    d2.text((x0 + 300, y0 + 85), "Splice at plastic hinge zone!", fill=BAD_RED, font=_load_font(10, bold=True))
    # Right (Correct): splice in mid-height with close ties
    rx = mx + 20
    d2.rectangle([(rx + 160, y0 + 10), (rx + 260, y0 + 165)], fill=CONC_FILL, outline=NAVY, width=2)
    d2.rectangle([(rx + 80, y0 + 135), (rx + 340, y0 + 155)], fill=(203, 213, 225), outline=SLATE_DARK, width=1)
    d2.line([(rx + 180, y0 + 15), (rx + 180, y0 + 160)], fill=REBAR_DARK, width=3)
    d2.line([(rx + 188, y0 + 50), (rx + 188, y0 + 115)], fill=OK_GREEN, width=4)
    for ty in range(52, 116, 12):
        d2.line([(rx + 168, y0 + ty), (rx + 252, y0 + ty)], fill=OK_GREEN, width=2)
    d2.text((rx + 275, y0 + 75), "Mid-height splice + close ties (<=100mm)", fill=OK_GREEN, font=_load_font(10, bold=True))

    # Plate 5: Seismic Exterior Joint Confinement
    x0, y0, mx, y1 = _draw_plate_box(
        d2, 20, 330, W - 20, 570,
        "PLATE 5: SEISMIC REGION BEAM-COLUMN JOINT CONFINEMENT",
        "Column transverse hoops with 135° seismic hooks MUST continue through the beam-column joint core (NSCP Sec. 418.8.3).",
    )
    # Left (Incorrect): missing ties inside joint
    d2.rectangle([(x0 + 160, y0 + 10), (x0 + 260, y0 + 165)], fill=CONC_FILL, outline=NAVY, width=2)
    d2.rectangle([(x0 + 260, y0 + 55), (x0 + 470, y0 + 120)], fill=CONC_FILL, outline=NAVY, width=2)
    for ty in (24, 42, 134, 152):
        d2.line([(x0 + 168, y0 + ty), (x0 + 252, y0 + ty)], fill=SLATE_DARK, width=2)
    d2.text((x0 + 280, y0 + 82), "Unconfined joint core!", fill=BAD_RED, font=_load_font(10, bold=True))
    # Right (Correct): continuous hoops through joint
    rx = mx + 20
    d2.rectangle([(rx + 140, y0 + 10), (rx + 240, y0 + 165)], fill=CONC_FILL, outline=NAVY, width=2)
    d2.rectangle([(rx + 240, y0 + 55), (rx + 450, y0 + 120)], fill=CONC_FILL, outline=NAVY, width=2)
    for ty in range(22, 158, 14):
        d2.line([(rx + 148, y0 + ty), (rx + 232, y0 + ty)], fill=OK_GREEN, width=2)
    d2.text((rx + 260, y0 + 82), "Continuous 135° hoops through joint", fill=OK_GREEN, font=_load_font(10, bold=True))

    # Plate 6: Continuous Seismic Beam 2h Stirrup Zones & L/3 Cutoffs
    x0, y0, mx, y1 = _draw_plate_box(
        d2, 20, 584, W - 20, 804,
        "PLATE 6: CONTINUOUS SEISMIC BEAM — 2h CONFINEMENT & BAR CUTOFFS",
        "Provide 1st stirrup @ 50 mm, close hoops over 2h from column face (s <= d/4, 6db, 150 mm), and >=2 continuous top/bot bars.",
    )
    # Left (Incorrect): uniform wide stirrups everywhere
    d2.rectangle([(x0 + 40, y0 + 35), (x0 + 500, y0 + 105)], fill=CONC_FILL, outline=NAVY, width=2)
    for sx in range(70, 480, 48):
        d2.line([(x0 + sx, y0 + 42), (x0 + sx, y0 + 98)], fill=BAD_RED, width=2)
    d2.text((x0 + 120, y0 + 118), "Wide stirrups at support hinge zone", fill=BAD_RED, font=_load_font(10, bold=True))
    # Right (Correct): 2h close zones + midspan spacing
    rx = mx + 20
    d2.rectangle([(rx + 20, y0 + 35), (rx + 500, y0 + 105)], fill=CONC_FILL, outline=NAVY, width=2)
    d2.line([(rx + 28, y0 + 48), (rx + 492, y0 + 48)], fill=REBAR_DARK, width=3)
    d2.line([(rx + 28, y0 + 92), (rx + 492, y0 + 92)], fill=REBAR_DARK, width=3)
    for sx in [36, 48, 60, 72, 84, 96, 108, 120, 155, 195, 235, 275, 315, 355, 395, 407, 419, 431, 443, 455, 467, 479]:
        col = OK_GREEN if (sx <= 125 or sx >= 390) else SLATE_MID
        d2.line([(rx + sx, y0 + 42), (rx + sx, y0 + 98)], fill=col, width=2)
    d2.text((rx + 32, y0 + 118), "2h Close Zone (50/75mm)    |    Midspan (d/2)    |    2h Close Zone", fill=OK_GREEN, font=_load_font(10, bold=True))

    sheets.append(("Standard RC Detailing Reference Plates — Sheet 2 of 2", _encode_png(img2)))
    return sheets


def render_footing_schematic_png(footing: FootingDesignResult) -> bytes:
    """
    Crisp Plan + Elevation schematic diagram of a spread footing showing B x L x t,
    column pedestal, punching perimeter (d/2), one-way shear plane (d), and rebar callout.
    """
    W, H = 900, 340
    img = Image.new("RGBA", (W, H), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img, "RGBA")
    f_b = _load_font(11, bold=True)
    f_sm = _load_font(10, bold=False)

    draw.rectangle([(1, 1), (W - 2, H - 2)], outline=SLATE_LIGHT, width=1)
    draw.rectangle([(0, 0), (W, 28)], fill=NAVY)
    draw.text(
        (12, 6),
        f"FOOTING SCHEMATIC: {footing.footing_tag} (Node N{footing.node_id}, {footing.grid_ref}) — {footing.b_m:.2f}m x {footing.l_m:.2f}m x {footing.thickness_mm:.0f}mm",
        fill=(255, 255, 255),
        font=f_b,
    )

    # LEFT: Plan view
    px0, py0, pw, ph = 55, 58, 220, 210
    draw.text((px0 + 60, 36), "PLAN VIEW", fill=NAVY, font=f_b)
    draw.rectangle([(px0, py0), (px0 + pw, py0 + ph)], fill=CONC_FILL, outline=NAVY, width=2)
    # Punching shear perimeter (dashed red)
    cx, cy = px0 + pw // 2, py0 + ph // 2
    draw.rectangle([(cx - 48, cy - 46), (cx + 48, cy + 46)], outline=BAD_RED, width=2)
    # Column pedestal
    draw.rectangle([(cx - 24, cy - 22), (cx + 24, cy + 22)], fill=(148, 163, 184), outline=NAVY, width=2)
    # One-way shear dashed line
    _draw_dashed_line(draw, (cx + 68, py0 + 4), (cx + 68, py0 + ph - 4), (37, 99, 235), width=2)
    # Bottom rebar grid hint
    draw.line([(px0 + 14, py0 + ph - 18), (px0 + pw - 14, py0 + ph - 18)], fill=OK_GREEN, width=2)
    draw.line([(px0 + 18, py0 + 14), (px0 + 18, py0 + ph - 14)], fill=OK_GREEN, width=2)
    draw.text((px0 + 55, py0 + ph + 10), f"B = {footing.b_m:.2f} m", fill=NAVY, font=f_b)
    draw.text((px0 + pw + 8, cy - 8), f"L = {footing.l_m:.2f} m", fill=NAVY, font=f_b)

    # RIGHT: Elevation view
    ex0, ey0, ew, eh = 430, 175, 320, 85
    draw.text((ex0 + 100, 36), "ELEVATION / SECTION VIEW", fill=NAVY, font=f_b)
    # Soil line (NGL)
    _draw_dashed_line(draw, (ex0 - 25, 85), (ex0 + ew + 25, 85), SLATE_MID, width=1)
    draw.text((ex0 - 20, 68), "NGL", fill=SLATE_MID, font=f_sm)
    # Column stem
    ecx = ex0 + ew // 2
    draw.rectangle([(ecx - 26, 65), (ecx + 26, ey0)], fill=(203, 213, 225), outline=NAVY, width=2)
    # Footing slab
    draw.rectangle([(ex0, ey0), (ex0 + ew, ey0 + eh)], fill=CONC_FILL, outline=NAVY, width=2)
    # Bottom rebar mat + hooks
    draw.line([(ex0 + 16, ey0 + eh - 18), (ex0 + ew - 16, ey0 + eh - 18)], fill=OK_GREEN, width=3)
    draw.line([(ex0 + 16, ey0 + eh - 18), (ex0 + 16, ey0 + 18)], fill=OK_GREEN, width=3)
    draw.line([(ex0 + ew - 16, ey0 + eh - 18), (ex0 + ew - 16, ey0 + 18)], fill=OK_GREEN, width=3)
    # Column dowels
    draw.line([(ecx - 16, 72), (ecx - 16, ey0 + eh - 22), (ecx - 48, ey0 + eh - 22)], fill=REBAR_DARK, width=2)
    draw.line([(ecx + 16, 72), (ecx + 16, ey0 + eh - 22), (ecx + 48, ey0 + eh - 22)], fill=REBAR_DARK, width=2)
    # Dimension labels
    draw.text((ex0 + ew + 10, ey0 + 28), f"t = {footing.thickness_mm:.0f} mm", fill=NAVY, font=f_b)
    draw.text((ex0 + 22, ey0 + eh + 12), f"Bottom Mat X: {footing.bottom_bars_x}   |   Bottom Mat Z: {footing.bottom_bars_z}", fill=OK_GREEN, font=f_b)
    draw.text((ex0 + 22, ey0 + eh + 32), "Red Box = Punching Perimeter (d/2)   |   Blue Dashed = One-Way Shear (d)", fill=SLATE_MID, font=f_sm)

    return _encode_png(img)
