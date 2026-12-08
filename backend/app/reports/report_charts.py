from __future__ import annotations

import math
import re
from typing import Any

from PIL import Image, ImageDraw

from ..design.bar_callouts import bar_callout_summary, layout_beam_bar_rows, parse_bar_groups
from ..models import BeamDesignResult, ColumnDesignResult, ProjectState
from .render_3d_views import (
    CARD_BG,
    FAIL_COLOR,
    NAVY,
    SLATE_DARK,
    SLATE_LIGHT,
    SLATE_MID,
    _draw_dashed_line,
    _encode_png,
    _load_font,
    _safe_float,
)

OK_GREEN = (16, 185, 129)
OK_GREEN_FILL = (209, 250, 229, 130)
SKY_BLUE = (2, 132, 199)
AMBER = (217, 119, 6)
INDIGO = (79, 70, 229)
CONC_GRAY = (226, 232, 240)
GRID_LINE = (203, 213, 225)


def _parse_bars(callout: str, fallback_dia: float = 16.0) -> tuple[int, float]:
    total_bars, max_dia, _, _, _ = bar_callout_summary(
        callout, fallback_count=2, fallback_dia=int(round(fallback_dia))
    )
    return total_bars, float(max_dia)


# =============================================================================
# 1. COLUMN P-M INTERACTION ENVELOPE CURVE (NSCP 2015 / ACI 318)
# =============================================================================


def render_column_pm_curve_png(
    col: ColumnDesignResult,
    fc_mpa: float,
    fy_mpa: float,
    clear_cover_mm: float = 40.0,
    beta_deg: float = 0.0,
) -> bytes:
    """
    Plot NSCP 2015 / ACI 318 phi*Pn vs phi*Mn interaction curve for a rectangular column
    with the governing (Pu, M_Res) demand point plotted inside the safe envelope.
    """
    W, H = 760, 380
    img = Image.new("RGBA", (W, H), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img, "RGBA")
    f_b = _load_font(11, bold=True)
    f_sm = _load_font(10, bold=False)

    draw.rectangle([(1, 1), (W - 2, H - 2)], outline=SLATE_LIGHT, width=1)
    draw.rectangle([(0, 0), (W, 28)], fill=NAVY)
    draw.text(
        (12, 6),
        f"P-M INTERACTION DIAGRAM: {col.section_id} (M{col.member_id}, {col.width_mm:.0f}x{col.depth_mm:.0f} mm, {col.main_bars})",
        fill=(255, 255, 255),
        font=f_b,
    )

    b = max(200.0, float(col.width_mm))
    h = max(200.0, float(col.depth_mm))
    ag = b * h
    rho = max(0.01, float(col.rho_provided or 0.01))
    ast = rho * ag
    fc = max(17.0, float(fc_mpa))
    fy = max(230.0, float(fy_mpa))
    beta1 = max(0.65, min(0.85, 0.85 - 0.05 * max(0.0, (fc - 28.0) / 7.0)))
    d_eff = max(100.0, h - clear_cover_mm - 20.0)
    d_prime = max(40.0, clear_cover_mm + 20.0)
    es = 200_000.0
    ey = fy / es

    # Compute P-M points by sweeping neutral axis c from 2.2*h down to 0.08*h
    phi_p0 = 0.65 * (0.85 * fc * (ag - ast) + fy * ast) / 1000.0
    phi_p_max = 0.80 * phi_p0
    raw_pts: list[tuple[float, float]] = [(0.0, phi_p_max)]

    for i in range(28):
        c = h * (1.8 - i * (1.68 / 27.0))
        a = min(h, beta1 * c)
        cc_n = 0.85 * fc * a * b
        # 2-face steel idealization (Ast/2 at d_prime, Ast/2 at d_eff)
        eps_s_comp = 0.003 * (c - d_prime) / max(c, 1.0)
        eps_s_tens = 0.003 * (d_eff - c) / max(c, 1.0)
        fs_c = max(-fy, min(fy, eps_s_comp * es))
        fs_t = max(-fy, min(fy, eps_s_tens * es))
        pn_n = cc_n + (ast * 0.5) * (fs_c - fs_t)
        mn_nmm = (
            cc_n * (0.5 * h - 0.5 * a)
            + (ast * 0.5) * fs_c * (0.5 * h - d_prime)
            + (ast * 0.5) * fs_t * (d_eff - 0.5 * h)
        )
        # ACI/NSCP phi transition (0.65 compression-controlled to 0.90 tension-controlled)
        if eps_s_tens <= ey:
            phi = 0.65
        elif eps_s_tens >= 0.005:
            phi = 0.90
        else:
            phi = 0.65 + 0.25 * (eps_s_tens - ey) / max(0.005 - ey, 1e-5)
        phi_pn = min(phi_p_max, phi * pn_n / 1000.0)
        phi_mn = max(0.0, phi * mn_nmm / 1e6)
        raw_pts.append((phi_mn, phi_pn))

    phi_pt = -0.90 * ast * fy / 1000.0
    raw_pts.append((0.0, phi_pt))

    pu_dem = float(col.pu_max_kn)
    mu_dem = math.hypot(float(col.mux_max_knm), float(col.muy_max_knm))

    max_m = max(max(p[0] for p in raw_pts), mu_dem, 50.0) * 1.18
    max_p = max(phi_p_max, pu_dem, 100.0) * 1.12
    min_p = min(phi_pt, 0.0) * 1.10

    # Chart area
    x0, y0, x1, y1 = 76, 46, 485, 332
    def to_xy(m_val: float, p_val: float) -> tuple[float, float]:
        sx = x0 + (max(0.0, m_val) / max_m) * (x1 - x0)
        sy = y1 - ((p_val - min_p) / max(max_p - min_p, 1.0)) * (y1 - y0)
        return sx, sy

    # Axes & gridlines
    draw.rectangle([(x0, y0), (x1, y1)], fill=(248, 250, 252), outline=SLATE_LIGHT, width=1)
    for frac in (0.25, 0.5, 0.75):
        gx = x0 + frac * (x1 - x0)
        draw.line([(gx, y0), (gx, y1)], fill=GRID_LINE, width=1)
        draw.text((gx - 14, y1 + 5), f"{max_m * frac:.0f}", fill=SLATE_MID, font=f_sm)
    for frac in (0.0, 0.25, 0.5, 0.75, 1.0):
        pv = min_p + frac * (max_p - min_p)
        _, gy = to_xy(0.0, pv)
        draw.line([(x0, gy), (x1, gy)], fill=GRID_LINE, width=1)
        draw.text((10, gy - 6), f"{pv:,.0f}", fill=SLATE_MID, font=f_sm)
    # Zero P line
    _, zy = to_xy(0.0, 0.0)
    draw.line([(x0, zy), (x1, zy)], fill=SLATE_DARK, width=1)

    # Shaded safe P-M polygon & curve
    poly_pts = [to_xy(m, p) for m, p in raw_pts]
    draw.polygon(poly_pts, fill=OK_GREEN_FILL, outline=SKY_BLUE)
    for i in range(len(poly_pts) - 1):
        draw.line([poly_pts[i], poly_pts[i + 1]], fill=SKY_BLUE, width=3)

    # Governing demand point
    dx, dy = to_xy(mu_dem, pu_dem)
    dot_col = FAIL_COLOR if col.status == "FAIL" else OK_GREEN
    draw.line([(x0, dy), (dx, dy)], fill=dot_col, width=1)
    draw.line([(dx, zy), (dx, dy)], fill=dot_col, width=1)
    draw.ellipse([(dx - 6, dy - 6), (dx + 6, dy + 6)], fill=dot_col, outline=NAVY, width=2)
    draw.text((min(dx + 9, x1 - 95), max(y0 + 4, dy - 14)), f"Demand ({mu_dem:.0f}, {pu_dem:.0f})", fill=NAVY, font=f_sm)

    # Axis labels
    draw.text(((x0 + x1) // 2 - 60, y1 + 22), "Factored Moment phi*Mn (kN·m)", fill=NAVY, font=f_b)
    draw.text((12, 34), "Axial (kN)", fill=NAVY, font=f_b)

    # Right summary card
    cx0, cy0, cx1, cy1 = 505, 46, W - 16, 332
    draw.rectangle([(cx0, cy0), (cx1, cy1)], fill=CARD_BG, outline=SLATE_LIGHT, width=1)
    draw.text((cx0 + 12, cy0 + 12), "INTERACTION SUMMARY", fill=NAVY, font=f_b)
    draw.line([(cx0 + 10, cy0 + 30), (cx1 - 10, cy0 + 30)], fill=SLATE_LIGHT, width=1)
    max_curve_m = max(p[0] for p in raw_pts)
    if abs(b - h) > 1e-3:
        rot = abs((beta_deg % 180.0) - 90.0) < 45.0
        dx_mm = b if rot else h
        dz_mm = h if rot else b
        sec_line = f"Section: {col.width_mm:.0f}x{col.depth_mm:.0f} mm (X:{dx_mm:.0f}xZ:{dz_mm:.0f}, b={beta_deg % 180.0:.0f}d)"
    else:
        sec_line = f"Section: {col.width_mm:.0f} x {col.depth_mm:.0f} mm"
    lines = [
        (sec_line, SLATE_DARK),
        (f"Rebar: {col.main_bars} (rho={rho * 100:.2f}%)", SLATE_DARK),
        (f"f'c = {fc:.1f} MPa, fy = {fy:.0f} MPa", SLATE_DARK),
        ("", SLATE_DARK),
        (f"Max Cap 0.80*phi*P0: {phi_p_max:,.0f} kN", NAVY),
        (f"Peak Moment phi*Mb: {max_curve_m:,.1f} kN·m", NAVY),
        (f"Tension Cap phi*Pt: {phi_pt:,.0f} kN", SLATE_MID),
        ("", SLATE_DARK),
        (f"Demand Pu: {pu_dem:,.1f} kN", dot_col),
        (f"Demand M_Res: {mu_dem:,.1f} kN·m", dot_col),
        (f"P-M DCR: {col.pm_dcr:.3f} ({col.status})", dot_col),
    ]
    for idx, (txt, col_rgb) in enumerate(lines):
        if txt:
            draw.text((cx0 + 12, cy0 + 42 + idx * 21), txt, fill=col_rgb, font=f_sm)

    return _encode_png(img)


# =============================================================================
# 2. BEAM 2D CROSS-SECTION THUMBNAIL (WITH MULTI-LAYER BAR SPLIT)
# =============================================================================


def render_beam_section_thumbnail_png(
    beam: BeamDesignResult,
    clear_cover_mm: float = 40.0,
    stirrup_dia_mm: float = 10.0,
) -> bytes:
    """Render a crisp 2D RC beam cross-section showing multi-layer top/bot bars & stirrups."""
    W, H = 760, 260
    img = Image.new("RGBA", (W, H), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img, "RGBA")
    f_b = _load_font(11, bold=True)
    f_sm = _load_font(10, bold=False)

    draw.rectangle([(1, 1), (W - 2, H - 2)], outline=SLATE_LIGHT, width=1)
    draw.rectangle([(0, 0), (W, 26)], fill=NAVY)
    draw.text(
        (12, 5),
        f"BEAM CROSS-SECTION DETAIL: {beam.section_id} (M{beam.member_id}, {beam.width_mm:.0f} x {beam.depth_mm:.0f} mm)",
        fill=(255, 255, 255),
        font=f_b,
    )

    top_grps = parse_bar_groups(beam.bars_top_start, 2, 16)
    bot_grps = parse_bar_groups(beam.bars_bot_mid, 2, 16)
    db_top = float(max(g.diameter_mm for g in top_grps))
    db_bot = float(max(g.diameter_mm for g in bot_grps))
    top_rows, s_top_clr, s_top_min, _ = layout_beam_bar_rows(top_grps, beam.width_mm, clear_cover_mm, stirrup_dia_mm)
    bot_rows, s_bot_clr, s_bot_min, _ = layout_beam_bar_rows(bot_grps, beam.width_mm, clear_cover_mm, stirrup_dia_mm)
    top_layers = [len(r) for r in top_rows]
    bot_layers = [len(r) for r in bot_rows]

    # Scale beam rectangle neatly into left half
    avail_h = 165.0
    scale = min(avail_h / max(beam.depth_mm, 200.0), 170.0 / max(beam.width_mm, 200.0))
    bw = beam.width_mm * scale
    bh = beam.depth_mm * scale
    bx0 = 130.0 - bw * 0.5
    by0 = 135.0 - bh * 0.5
    bx1 = bx0 + bw
    by1 = by0 + bh

    # Concrete section
    draw.rectangle([(bx0, by0), (bx1, by1)], fill=CONC_GRAY, outline=NAVY, width=2)
    # Closed stirrup loop
    cc_px = max(7.0, clear_cover_mm * scale)
    sx0, sy0, sx1, sy1 = bx0 + cc_px, by0 + cc_px, bx1 - cc_px, by1 - cc_px
    draw.rectangle([(sx0, sy0), (sx1, sy1)], outline=AMBER, width=2)

    # Draw bars per layer with per-bar radii (mixed corner bars visibly larger)
    max_db = max(db_top, db_bot)
    bar_r = max(3.5, min(6.0, db_top * 0.5 * scale))
    row_gap = max(bar_r * 2.5, (25.0 + max_db) * scale)

    def draw_rows(rows: list[list[int]], is_top: bool):
        for l_idx, row_dias in enumerate(rows):
            cnt = len(row_dias)
            y_pos = (sy0 + bar_r + 2 + l_idx * row_gap) if is_top else (sy1 - bar_r - 2 - l_idx * row_gap)
            if cnt <= 1:
                xs = [(sx0 + sx1) * 0.5]
            else:
                inner_l = sx0 + bar_r + 3
                inner_r = sx1 - bar_r - 3
                xs = [inner_l + i * (inner_r - inner_l) / (cnt - 1) for i in range(cnt)]
            row_max = max(row_dias) if row_dias else int(db_top)
            for x_pos, d_bar in zip(xs, row_dias):
                r_b = max(3.2, min(6.5, float(d_bar) * 0.5 * scale))
                fill_c = INDIGO if (len(set(row_dias)) > 1 and d_bar == row_max) else OK_GREEN
                draw.ellipse([(x_pos - r_b, y_pos - r_b), (x_pos + r_b, y_pos + r_b)], fill=fill_c, outline=NAVY, width=1)

    draw_rows(top_rows, is_top=True)
    draw_rows(bot_rows, is_top=False)

    # Dimensions
    draw.text((bx0 + bw * 0.5 - 22, by1 + 8), f"b = {beam.width_mm:.0f} mm", fill=NAVY, font=f_sm)
    draw.text((bx0 - 68, (by0 + by1) * 0.5 - 6), f"h = {beam.depth_mm:.0f}", fill=NAVY, font=f_sm)

    # Right callout box
    rx0 = 265
    draw.rectangle([(rx0, 40), (W - 18, H - 18)], fill=CARD_BG, outline=SLATE_LIGHT, width=1)
    top_split = f"({'+'.join(map(str, top_layers))} rows)" if len(top_layers) > 1 else "(1 row)"
    bot_split = f"({'+'.join(map(str, bot_layers))} rows)" if len(bot_layers) > 1 else "(1 row)"
    info_lines = [
        (f"Top Reinf. (Supp): {beam.bars_top_start} / {beam.bars_top_end}  {top_split}", NAVY),
        (f"Bot Reinf. (Mid): {beam.bars_bot_mid}  {bot_split}", NAVY),
        (f"Stirrups (Supp / Mid): {beam.stirrups_support}  |  {beam.stirrups_midspan}", SLATE_DARK),
        (f"Cover: {clear_cover_mm:.0f} mm  |  NSCP 425.2 Spacing: Top {s_top_clr:.0f}>={s_top_min:.0f}mm, Bot {s_bot_clr:.0f}>={s_bot_min:.0f}mm", SLATE_MID),
        (f"Flexure DCR: {beam.flexure_dcr:.3f}  |  Shear DCR: {beam.shear_dcr:.3f}  |  Status: {beam.status}", FAIL_COLOR if beam.status == "FAIL" else OK_GREEN),
    ]
    for idx, (txt, col_rgb) in enumerate(info_lines):
        draw.text((rx0 + 14, 54 + idx * 34), txt, fill=col_rgb, font=f_b if idx in (0, 1, 4) else f_sm)

    return _encode_png(img)


# =============================================================================
# 3. SEISMIC STORY SHEAR & INELASTIC DRIFT BAR CHARTS
# =============================================================================


def render_seismic_drift_and_shear_charts_png(project: ProjectState) -> bytes:
    """
    2-Panel horizontal bar chart:
    Left: Seismic Story Forces (Fx) & Cumulative Story Shear (Vx) per floor.
    Right: Inelastic Story Drift (Delta_M X & Z) vs. Red NSCP Allowable Drift Limit.
    """
    W, H = 1200, 480
    img = Image.new("RGBA", (W, H), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img, "RGBA")
    f_t = _load_font(13, bold=True)
    f_b = _load_font(11, bold=True)
    f_sm = _load_font(10, bold=False)

    draw.rectangle([(1, 1), (W - 2, H - 2)], outline=SLATE_LIGHT, width=2)
    draw.rectangle([(0, 0), (W, 38)], fill=NAVY)
    draw.text((18, 10), "SEISMIC STORY SHEAR DISTRIBUTION & INELASTIC STORY DRIFT CHECK (NSCP 2015 SEC. 208)", fill=(255, 255, 255), font=f_t)

    # LEFT PANEL: Seismic Story Forces & Shear
    lx0, ly0, lx1, ly1 = 90, 74, 565, 420
    draw.text((lx0, 48), "STORY SEISMIC FORCE (Fx) & CUMULATIVE SHEAR (Vx, kN)", fill=NAVY, font=f_b)
    draw.rectangle([(lx0, ly0), (lx1, ly1)], fill=(248, 250, 252), outline=SLATE_LIGHT, width=1)

    ss = project.load_generation.seismic_summary
    story_forces = list(ss.stories) if (ss and ss.stories) else []
    story_forces.sort(key=lambda s: s.elevation_m, reverse=True)
    if story_forces:
        max_v = max(max(s.cumulative_shear_x_kn, s.fx_kn) for s in story_forces) * 1.15
        max_v = max(max_v, 10.0)
        n_st = len(story_forces)
        slot_h = (ly1 - ly0 - 16) / max(n_st, 1)
        for idx, sf in enumerate(story_forces):
            cy = ly0 + 8 + idx * slot_h + slot_h * 0.5
            bar_h = max(8.0, min(18.0, slot_h * 0.34))
            draw.text((16, cy - 6), f"{sf.floor_level}", fill=NAVY, font=f_b)
            # Cumulative shear bar (navy)
            vw = (sf.cumulative_shear_x_kn / max_v) * (lx1 - lx0 - 55)
            draw.rectangle([(lx0, cy - bar_h), (lx0 + vw, cy)], fill=NAVY)
            # Story force bar (sky blue)
            fw = (sf.fx_kn / max_v) * (lx1 - lx0 - 55)
            draw.rectangle([(lx0, cy + 1), (lx0 + fw, cy + bar_h)], fill=SKY_BLUE)
            draw.text((lx0 + max(vw, fw) + 6, cy - 8), f"V={sf.cumulative_shear_x_kn:,.0f} / F={sf.fx_kn:,.0f}", fill=SLATE_DARK, font=f_sm)
    else:
        draw.text((lx0 + 80, (ly0 + ly1) // 2), "No seismic story force distribution available", fill=SLATE_MID, font=f_sm)

    # RIGHT PANEL: Story Drift vs Allowable Limit
    rx0, ry0, rx1, ry1 = 680, 74, 1165, 420
    draw.text((rx0, 48), "INELASTIC STORY DRIFT (Delta_M X / Z, mm) vs NSCP LIMIT", fill=NAVY, font=f_b)
    draw.rectangle([(rx0, ry0), (rx1, ry1)], fill=(248, 250, 252), outline=SLATE_LIGHT, width=1)

    drifts = sorted(project.analysis_design.story_drifts, key=lambda d: d.elevation_m, reverse=True)
    if drifts:
        max_d = max(max(d.delta_m_x_mm, d.delta_m_z_mm, d.allowable_drift_mm) for d in drifts) * 1.15
        max_d = max(max_d, 10.0)
        n_dr = len(drifts)
        slot_h = (ry1 - ry0 - 16) / max(n_dr, 1)
        for idx, dr in enumerate(drifts):
            cy = ry0 + 8 + idx * slot_h + slot_h * 0.5
            bar_h = max(8.0, min(16.0, slot_h * 0.34))
            draw.text((605, cy - 6), f"{dr.floor_level}", fill=NAVY, font=f_b)
            wx = (dr.delta_m_x_mm / max_d) * (rx1 - rx0 - 65)
            wz = (dr.delta_m_z_mm / max_d) * (rx1 - rx0 - 65)
            wlim = (dr.allowable_drift_mm / max_d) * (rx1 - rx0 - 65)
            cx_col = FAIL_COLOR if dr.drift_ratio_x > 1.0 else OK_GREEN
            cz_col = FAIL_COLOR if dr.drift_ratio_z > 1.0 else SKY_BLUE
            draw.rectangle([(rx0, cy - bar_h), (rx0 + wx, cy)], fill=cx_col)
            draw.rectangle([(rx0, cy + 1), (rx0 + wz, cy + bar_h)], fill=cz_col)
            # Per-story allowable limit tick
            draw.line([(rx0 + wlim, cy - bar_h - 3), (rx0 + wlim, cy + bar_h + 3)], fill=FAIL_COLOR, width=2)
            draw.text((rx0 + max(wx, wz, wlim) + 6, cy - 8), f"{max(dr.delta_m_x_mm, dr.delta_m_z_mm):.1f}/{dr.allowable_drift_mm:.0f}mm", fill=SLATE_DARK, font=f_sm)
    else:
        draw.text((rx0 + 80, (ry0 + ry1) // 2), "No story drift results available", fill=SLATE_MID, font=f_sm)

    # Bottom Legend
    lx, ly = 90, H - 32
    for lbl, col in [
        ("Cumulative Shear Vx", NAVY),
        ("Story Force Fx", SKY_BLUE),
        ("Drift X (Delta_Mx)", OK_GREEN),
        ("Drift Z (Delta_Mz)", SKY_BLUE),
        ("NSCP Allowable Limit", FAIL_COLOR),
    ]:
        draw.rectangle([(lx, ly), (lx + 14, ly + 10)], fill=col)
        draw.text((lx + 20, ly - 2), lbl, fill=SLATE_DARK, font=f_sm)
        lx += 205

    return _encode_png(img)


# =============================================================================
# 4. 2D KEY FRAMING PLAN & 2D FOUNDATION KEY PLAN
# =============================================================================


def _plan_transform(xs: list[float], zs: list[float], x0: int, y0: int, x1: int, y1: int):
    min_x, max_x = min(xs), max(xs)
    min_z, max_z = min(zs), max(zs)
    span_x = max(max_x - min_x, 2.0)
    span_z = max(max_z - min_z, 2.0)
    scale = min((x1 - x0) / span_x, (y1 - y0) / span_z) * 0.84
    cx = (x0 + x1) * 0.5
    cy = (y0 + y1) * 0.5
    mx = (min_x + max_x) * 0.5
    mz = (min_z + max_z) * 0.5
    return lambda x, z: (cx + (x - mx) * scale, cy + (z - mz) * scale), scale


def _draw_plan_grids(draw: ImageDraw.ImageDraw, project: ProjectState, to_px, x0: int, y0: int, x1: int, y1: int):
    f_b = _load_font(10, bold=True)
    for gx in project.grids.x_grids:
        px, _ = to_px(gx.coord_m, 0.0)
        _draw_dashed_line(draw, (px, y0 + 26), (px, y1 - 16), GRID_LINE, width=1, dash=6, gap=4)
        draw.ellipse([(px - 11, y0 + 4), (px + 11, y0 + 26)], fill=CARD_BG, outline=NAVY, width=1)
        draw.text((px - 4, y0 + 9), str(gx.label)[:3], fill=NAVY, font=f_b)
    for gz in project.grids.y_grids:
        _, py = to_px(0.0, gz.coord_m)
        _draw_dashed_line(draw, (x0 + 28, py), (x1 - 16, py), GRID_LINE, width=1, dash=6, gap=4)
        draw.ellipse([(x0 + 4, py - 11), (x0 + 26, py + 11)], fill=CARD_BG, outline=NAVY, width=1)
        draw.text((x0 + 10, py - 6), str(gz.label)[:3], fill=NAVY, font=f_b)


def _column_plan_polygon(
    cx: float,
    cy: float,
    width_mm: float,
    depth_mm: float,
    beta_deg: float,
    scale: float,
    min_half_px: float = 4.0,
) -> list[tuple[float, float]]:
    """Build rotated rectangular column plan polygon matching solver.py/staad.py local axes."""
    rad = math.radians(beta_deg)
    ey_x, ey_z = -math.cos(rad), math.sin(rad)
    ez_x, ez_z = math.sin(rad), math.cos(rad)
    raw_hy = 0.5 * (depth_mm / 1000.0) * scale
    raw_hz = 0.5 * (width_mm / 1000.0) * scale
    min_half = min(raw_hy, raw_hz)
    scale_up = (min_half_px / min_half) if (0.0 < min_half < min_half_px) else 1.0
    max_half = max(raw_hy, raw_hz) * scale_up
    if max_half > 18.0:
        scale_up *= 18.0 / max_half
    hy = raw_hy * scale_up
    hz = raw_hz * scale_up
    return [
        (cx + sy * hy * ey_x + sz * hz * ez_x, cy + sy * hy * ey_z + sz * hz * ez_z)
        for sy, sz in ((-1.0, -1.0), (1.0, -1.0), (1.0, 1.0), (-1.0, 1.0))
    ]


def render_2d_key_framing_plan_png(project: ProjectState, floor_level: str) -> bytes:
    """Clean top-down 2D structural key framing plan for a specific floor level."""
    W, H = 1100, 620
    img = Image.new("RGBA", (W, H), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img, "RGBA")
    f_t = _load_font(13, bold=True)
    f_sm = _load_font(9, bold=True)

    draw.rectangle([(1, 1), (W - 2, H - 2)], outline=SLATE_LIGHT, width=2)
    draw.rectangle([(0, 0), (W, 38)], fill=NAVY)
    draw.text((16, 10), f"2D KEY FRAMING PLAN — {floor_level} ({project.project_info.project_name})", fill=(255, 255, 255), font=f_t)

    sm = project.structural_model
    nmap = {n.node_id: n for n in sm.nodes}
    if not sm.nodes:
        draw.text((340, 280), "Analytical geometry not yet generated", fill=SLATE_MID, font=f_t)
        return _encode_png(img)

    xs = [_safe_float(n.x_m) for n in sm.nodes]
    zs = [_safe_float(n.z_m) for n in sm.nodes]
    to_px, scale = _plan_transform(xs, zs, 46, 52, W - 30, H - 36)
    _draw_plan_grids(draw, project, to_px, 46, 52, W - 30, H - 36)

    ms = project.member_sizing
    sec_by_id = {s.section_id: s for s in ms.sections}
    asgn_by_mid = {a.member_id: a for a in ms.member_assignments}
    beam_sec = {b.member_id: b.section_id for b in project.analysis_design.beam_designs}
    col_sec = {c.member_id: c.section_id for c in project.analysis_design.column_designs}

    # Draw beams at this floor
    for m in sm.members:
        if m.member_type == "column" or m.floor_level != floor_level:
            continue
        na, nb = nmap.get(m.start_node), nmap.get(m.end_node)
        if na is None or nb is None:
            continue
        pa = to_px(_safe_float(na.x_m), _safe_float(na.z_m))
        pb = to_px(_safe_float(nb.x_m), _safe_float(nb.z_m))
        draw.line([pa, pb], fill=SKY_BLUE, width=3)
        asgn = asgn_by_mid.get(m.member_id)
        sec = beam_sec.get(m.member_id) or (asgn.section_id if asgn else "")
        if sec:
            mx, my = (pa[0] + pb[0]) * 0.5, (pa[1] + pb[1]) * 0.5
            draw.text((mx - 10, my - 12), sec, fill=NAVY, font=f_sm)

    # Draw columns touching this floor with actual rectangular aspect & beta orientation
    drawn_cols: set[tuple[int, int]] = set()
    for m in sm.members:
        if m.member_type != "column":
            continue
        na, nb = nmap.get(m.start_node), nmap.get(m.end_node)
        if na is None or nb is None:
            continue
        if na.floor_level != floor_level and nb.floor_level != floor_level:
            continue
        p = to_px(_safe_float(na.x_m), _safe_float(na.z_m))
        key = (int(round(p[0])), int(round(p[1])))
        if key in drawn_cols:
            continue
        drawn_cols.add(key)
        asgn = asgn_by_mid.get(m.member_id)
        sec_obj = sec_by_id.get(asgn.section_id) if asgn else None
        w_mm = sec_obj.width_mm if sec_obj else 400.0
        d_mm = sec_obj.depth_mm if sec_obj else 400.0
        beta = asgn.beta_angle_deg if asgn else 0.0
        poly = _column_plan_polygon(p[0], p[1], w_mm, d_mm, beta, scale, min_half_px=4.5)
        draw.polygon(poly, fill=NAVY, outline=(255, 255, 255))
        sec = col_sec.get(m.member_id) or (asgn.section_id if asgn else "C")
        draw.text((max(pt[0] for pt in poly) + 3, min(pt[1] for pt in poly) - 4), sec, fill=FAIL_COLOR, font=f_sm)

    return _encode_png(img)


def render_2d_foundation_plan_png(project: ProjectState) -> bytes:
    """Clean top-down 2D foundation key plan showing isolated, combined, mat, and retaining wall strip footings."""
    W, H = 1100, 620
    img = Image.new("RGBA", (W, H), (255, 255, 255, 255))
    draw = ImageDraw.Draw(img, "RGBA")
    f_t = _load_font(13, bold=True)
    f_sm = _load_font(9, bold=True)

    draw.rectangle([(1, 1), (W - 2, H - 2)], outline=SLATE_LIGHT, width=2)
    draw.rectangle([(0, 0), (W, 38)], fill=NAVY)
    draw.text((16, 10), f"2D FOUNDATION KEY PLAN ({project.project_info.project_name})", fill=(255, 255, 255), font=f_t)

    sm = project.structural_model
    ad = project.analysis_design
    nmap = {n.node_id: n for n in sm.nodes}
    if not sm.nodes:
        draw.text((340, 280), "Analytical geometry not yet generated", fill=SLATE_MID, font=f_t)
        return _encode_png(img)

    xs = [_safe_float(n.x_m) for n in sm.nodes]
    zs = [_safe_float(n.z_m) for n in sm.nodes]
    to_px, scale = _plan_transform(xs, zs, 46, 52, W - 30, H - 56)
    _draw_plan_grids(draw, project, to_px, 46, 52, W - 30, H - 56)

    # 1. Mat foundation boundary (if present)
    if ad.mat_foundation_design is not None:
        p0 = to_px(min(xs) - 0.5, min(zs) - 0.5)
        p1 = to_px(max(xs) + 0.5, max(zs) + 0.5)
        draw.rectangle([p0, p1], fill=(224, 231, 255, 90), outline=INDIGO, width=2)
        draw.text((p0[0] + 10, p0[1] + 8), f"MAT: {ad.mat_foundation_design.width_bx_m:.2f}x{ad.mat_foundation_design.length_lz_m:.2f}m", fill=INDIGO, font=f_sm)

    # 2. Retaining wall continuous strip footings
    for rw in ad.retaining_wall_designs:
        if rw.start_xyz_m and rw.end_xyz_m:
            pa = to_px(rw.start_xyz_m[0], rw.start_xyz_m[2])
            pb = to_px(rw.end_xyz_m[0], rw.end_xyz_m[2])
            draw.line([pa, pb], fill=SLATE_DARK, width=max(10, int(scale * 1.4)))
            draw.line([pa, pb], fill=AMBER, width=3)
            draw.text(((pa[0] + pb[0]) * 0.5, (pa[1] + pb[1]) * 0.5 - 12), f"{rw.wall_id} Strip", fill=NAVY, font=f_sm)

    # 3. Isolated footings
    ms = project.member_sizing
    sec_by_id = {s.section_id: s for s in ms.sections}
    asgn_by_mid = {a.member_id: a for a in ms.member_assignments}
    col_shape_by_nid: dict[int, tuple[float, float, float]] = {}
    for m in sm.members:
        if m.member_type != "column":
            continue
        asgn = asgn_by_mid.get(m.member_id)
        sec_obj = sec_by_id.get(asgn.section_id) if asgn else None
        shape = (
            sec_obj.width_mm if sec_obj else 400.0,
            sec_obj.depth_mm if sec_obj else 400.0,
            asgn.beta_angle_deg if asgn else 0.0,
        )
        col_shape_by_nid.setdefault(m.start_node, shape)
        col_shape_by_nid.setdefault(m.end_node, shape)

    merged_nodes: set[int] = set()
    for cf in ad.combined_footing_designs:
        merged_nodes.update(cf.merged_node_ids)

    for f in ad.footing_designs:
        if f.node_id in merged_nodes:
            continue
        n = nmap.get(f.node_id)
        if n is None:
            continue
        cx, cy = to_px(_safe_float(n.x_m), _safe_float(n.z_m))
        hw = max(12.0, f.b_m * 0.5 * scale)
        hl = max(12.0, f.l_m * 0.5 * scale)
        draw.rectangle([(cx - hw, cy - hl), (cx + hw, cy + hl)], fill=(209, 250, 229, 170), outline=OK_GREEN, width=2)
        w_mm, d_mm, beta = col_shape_by_nid.get(f.node_id, (400.0, 400.0, 0.0))
        draw.polygon(_column_plan_polygon(cx, cy, w_mm, d_mm, beta, scale, min_half_px=4.0), fill=NAVY)
        draw.text((cx - hw + 3, cy - hl + 2), f"{f.footing_tag}", fill=NAVY, font=f_sm)

    # 4. Combined footings
    for cf in ad.combined_footing_designs:
        cf_nids = [nid for nid in cf.merged_node_ids if nid in nmap]
        pts = [to_px(_safe_float(nmap[nid].x_m), _safe_float(nmap[nid].z_m)) for nid in cf_nids]
        if not pts:
            continue
        min_px = min(p[0] for p in pts) - max(14.0, cf.width_b_m * 0.35 * scale)
        max_px = max(p[0] for p in pts) + max(14.0, cf.width_b_m * 0.35 * scale)
        min_py = min(p[1] for p in pts) - max(14.0, cf.width_b_m * 0.35 * scale)
        max_py = max(p[1] for p in pts) + max(14.0, cf.width_b_m * 0.35 * scale)
        draw.rectangle([(min_px, min_py), (max_px, max_py)], fill=(224, 231, 255, 190), outline=INDIGO, width=2)
        for nid, p in zip(cf_nids, pts):
            w_mm, d_mm, beta = col_shape_by_nid.get(nid, (400.0, 400.0, 0.0))
            draw.polygon(_column_plan_polygon(p[0], p[1], w_mm, d_mm, beta, scale, min_half_px=4.0), fill=NAVY)
        draw.text((min_px + 4, min_py + 2), f"{cf.combined_id} ({cf.length_l_m:.1f}x{cf.width_b_m:.1f}m)", fill=INDIGO, font=f_sm)

    # Bottom Legend
    lx, ly = 46, H - 24
    for lbl, col in [("Isolated Footings", OK_GREEN), ("Combined Footings", INDIGO), ("Retaining Wall Strip Footings", AMBER), ("Column Pedestal", NAVY)]:
        draw.rectangle([(lx, ly), (lx + 14, ly + 10)], fill=col)
        draw.text((lx + 20, ly - 2), lbl, fill=SLATE_DARK, font=f_sm)
        lx += 235

    return _encode_png(img)
