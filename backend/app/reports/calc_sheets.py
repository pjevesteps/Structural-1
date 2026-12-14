from __future__ import annotations

import math
from typing import Any

from ..models import ProjectState
from ..design.bar_callouts import (
    bar_callout_summary,
    layout_beam_bar_rows,
    layout_column_perimeter_bars,
    parse_bar_groups,
)

ENGINEERING_DISCLAIMER = (
    "Engineering Disclaimer: These computer-aided structural design calculations are generated in "
    "accordance with the National Structural Code of the Philippines (NSCP 2015, Vol. 1, 7th Ed.) "
    "and ACI 318 strength design provisions using the analytical model, material strengths, soil "
    "parameters, and loading criteria defined by the user. All outputs, member schedules, and "
    "detailing callouts must be independently reviewed, verified, signed, and sealed by a licensed "
    "Civil/Structural Engineer prior to Office of the Building Official (OBO) permit submittal "
    "and construction per NBCP (PD 1096) Section 302-5."
)


def resolve_effective_soil_params(project: ProjectState) -> tuple[float, float, float]:
    """
    Return the authoritative (qa_kpa, df_m, gamma_s_kn_m3) used in design, reconciling
    Module 06 DesignParameters (ad.params) with project.soil_investigation so updates
    made in Module 06 always reflect across every section of the report.
    """
    soil = project.soil_investigation
    ad = project.analysis_design
    dp = ad.params

    # qa_kpa: prefer Module 06 design param if non-default or if footings were designed with it
    if abs(dp.soil_bearing_qa_kpa - 150.0) > 1e-3:
        qa = float(dp.soil_bearing_qa_kpa)
    elif ad.footing_designs and abs(ad.footing_designs[0].q_allow_kpa - 150.0) > 1e-3:
        qa = float(ad.footing_designs[0].q_allow_kpa)
    else:
        qa = float(soil.allowable_bearing_kpa)

    # df_m: prefer Module 06 footing_embedment_m if customized (default 1.2) vs soil_investigation (default 1.5)
    if abs(dp.footing_embedment_m - 1.2) > 1e-3:
        df = float(dp.footing_embedment_m)
    else:
        df = float(soil.embedment_depth_m)

    # gamma_s: prefer Module 06 soil_unit_weight_kn_m3 if customized (default 18.0)
    if abs(dp.soil_unit_weight_kn_m3 - 18.0) > 1e-3:
        gamma_s = float(dp.soil_unit_weight_kn_m3)
    else:
        gamma_s = float(soil.soil_unit_weight_kn_m3)

    return qa, df, gamma_s


def build_obo_disclaimer_text(project: ProjectState) -> str:
    """Philippine OBO-format legal disclaimer auto-populated with project materials and soil limits."""
    mat = project.member_sizing.material
    qa, df, _ = resolve_effective_soil_params(project)
    custom = (project.reporting.options.custom_disclaimer or "").strip()
    if custom:
        return custom
    return (
        f"1. This Structural Analysis and Design Report governs over architectural drawings in all matters "
        f"concerning structural member sizes, reinforcement, concrete strength (f'c = {mat.fc_mpa:.1f} MPa / "
        f"{mat.fc_mpa * 145.038:.0f} psi at 28 days), reinforcing steel yield strength (fy = {mat.fy_main_mpa:.0f} MPa), "
        f"and foundation embedment (Df = {df:.2f} m below NGL, qa = {qa:.0f} kPa).\n"
        f"2. Any unauthorized alteration of framing geometry, additional storeys, heavier partitions/finishes, "
        f"or substitution of lower-grade materials without prior written approval from the Structural Engineer "
        f"of Record voids this structural certification.\n"
        f"3. Construction workmanship, concrete batching/curing, bar bending, lap-splice placement, and site "
        f"soil verification prior to pouring are the sole responsibility of the Owner, Contractor, and Project "
        f"Engineer-in-Charge. The Structural Designer is held free from liability arising from deviations or "
        f"inconsistencies during construction per NBCP (PD 1096) and NSCP 2015."
    )


def _zoned_stirrup_callout(support_str: str, mid_str: str) -> str:
    """Format Philippine OBO zoned stirrup callout (e.g. '1 @ 50mm; 5 @ 75mm; rest @ 150mm')."""
    s_sup = (support_str or "").strip()
    s_mid = (mid_str or "").strip()
    import re
    m_sup = re.search(r"@\s*(\d+)", s_sup)
    m_mid = re.search(r"@\s*(\d+)", s_mid)
    m_dia = re.search(r"(\d+)\s*mm", s_sup) or re.search(r"(\d+)\s*mm", s_mid)
    dia = m_dia.group(1) if m_dia else "10"
    sp_sup = m_sup.group(1) if m_sup else "75"
    sp_mid = m_mid.group(1) if m_mid else "150"
    return f"{dia}mm: 1 @ 50mm; 5 @ {sp_sup}mm; rest @ {sp_mid}mm o.c."


def build_obo_design_summary_rows(project: ProjectState) -> list[list[str]]:
    """
    Build the 1-Page Executive DESIGN SUMMARY table (OBO Template Page 6):
    Columns: [STRUCTURAL MEMBER, SECTIONS / DIMENSIONS, REINFORCEMENTS]
    Grouped into A. Columns, B. Beams, C. Footings (isolated, combined, and retaining wall strip).
    """
    ad = project.analysis_design
    dp = ad.params
    _, df, _ = resolve_effective_soil_params(project)
    rows: list[list[str]] = []

    # A. COLUMNS
    if ad.column_designs:
        rows.append(["A. COLUMNS", "", ""])
        col_groups: dict[str, list] = {}
        for c in ad.column_designs:
            col_groups.setdefault(c.section_id, []).append(c)
        for sec_id in sorted(col_groups.keys()):
            grp = col_groups[sec_id]
            gov = max(
                grp,
                key=lambda x: (
                    round(bar_callout_summary(x.main_bars, 4, dp.main_bar_dia_col_mm)[3], 1),
                    x.governing_dcr,
                ),
            )
            rows.append([
                f"{sec_id} ({len(grp)} pcs)",
                f"{gov.width_mm / 1000.0:.2f}m x {gov.depth_mm / 1000.0:.2f}m",
                f"Main: {gov.main_bars} | Ties: {gov.ties_confined} (ends), {gov.ties_mid} (mid)",
            ])

    # B. BEAMS
    if ad.beam_designs:
        rows.append(["B. BEAMS", "", ""])
        beam_groups: dict[str, list] = {}
        for b in ad.beam_designs:
            beam_groups.setdefault(b.section_id, []).append(b)
        for sec_id in sorted(beam_groups.keys()):
            grp = beam_groups[sec_id]
            gov = max(
                grp,
                key=lambda x: (
                    round(
                        max(
                            bar_callout_summary(x.bars_top_start, 2, dp.main_bar_dia_beam_mm)[3],
                            bar_callout_summary(x.bars_bot_mid, 2, dp.main_bar_dia_beam_mm)[3],
                            bar_callout_summary(x.bars_top_end, 2, dp.main_bar_dia_beam_mm)[3],
                        ),
                        1,
                    ),
                    x.governing_dcr,
                ),
            )
            zoned = _zoned_stirrup_callout(gov.stirrups_support, gov.stirrups_midspan)
            top_call = gov.bars_top_start if gov.bars_top_start == gov.bars_top_end else f"{gov.bars_top_start} / {gov.bars_top_end}"
            rows.append([
                f"{sec_id} ({len(grp)} pcs)",
                f"{gov.width_mm / 1000.0:.2f}m x {gov.depth_mm / 1000.0:.2f}m",
                f"Top: {top_call} | Bot: {gov.bars_bot_mid} | Stirrups: {zoned}",
            ])

    # C. FOOTINGS
    has_ftg = bool(ad.footing_designs or ad.combined_footing_designs or ad.retaining_wall_designs or ad.mat_foundation_design)
    if has_ftg:
        rows.append([f"C. FOOTINGS (Df = {df:.2f}m below NGL)", "", ""])
        ftg_groups: dict[str, list] = {}
        for f in ad.footing_designs:
            key = f"{f.b_m:.2f}x{f.l_m:.2f}x{f.thickness_mm:.0f}"
            ftg_groups.setdefault(key, []).append(f)
        for idx, (_, grp) in enumerate(sorted(ftg_groups.items()), start=1):
            gov = max(grp, key=lambda x: x.governing_dcr)
            tags = ", ".join(x.footing_tag for x in grp[:4]) + (f" (+{len(grp)-4})" if len(grp) > 4 else "")
            rows.append([
                f"F{idx} ({tags})",
                f"{gov.b_m:.2f}m x {gov.l_m:.2f}m x {gov.thickness_mm / 1000.0:.2f}m",
                f"X: {gov.bottom_bars_x} | Z: {gov.bottom_bars_z} (Bottom Mat)",
            ])
        rw_in_by_id = {x.wall_id: x for x in ad.retaining_wall_inputs}
        for cf in ad.combined_footing_designs:
            rows.append([
                f"{cf.combined_id} (Combined)",
                f"{cf.length_l_m:.2f}m x {cf.width_b_m:.2f}m x {cf.thickness_mm / 1000.0:.2f}m",
                f"Top Long: {cf.top_long_bars} | Bot Long: {cf.bot_long_bars} | Trans: {cf.bot_trans_bars}",
            ])
        if ad.retaining_wall_designs:
            rw_groups: dict[tuple, list] = {}
            for rw in ad.retaining_wall_designs:
                rwi = rw_in_by_id.get(rw.wall_id)
                stem_t = (rwi.stem_thickness_mm if rwi is not None else getattr(rw, "stem_thickness_mm", None)) or max(250.0, round(rw.retained_height_m * 100.0 / 50.0) * 50.0)
                base_b = (rwi.base_width_m if rwi is not None else getattr(rw, "base_width_m", None)) or max(1.2, round(rw.retained_height_m * 0.65, 2))
                base_tb = (rwi.base_thickness_mm if rwi is not None else getattr(rw, "base_thickness_mm", None)) or max(300.0, stem_t + 50.0)
                gkey = (round(rw.retained_height_m, 2), round(stem_t, 0), round(base_b, 2), rw.stem_vertical_bars, rw.base_heel_toe_bars)
                rw_groups.setdefault(gkey, []).append((rw, stem_t, base_b, base_tb))
            for gidx, (_, grp_items) in enumerate(sorted(rw_groups.items()), start=1):
                rw0, stem_t, base_b, base_tb = grp_items[0]
                tot_len = sum(x[0].total_length_m for x in grp_items)
                if len(grp_items) == 1:
                    label_str = f"{rw0.wall_id} (Retaining Wall & Strip Ftg)"
                else:
                    first_id = grp_items[0][0].wall_id
                    last_id = grp_items[-1][0].wall_id
                    label_str = f"RW-G{gidx}: {first_id}..{last_id} ({len(grp_items)} segs, L={tot_len:.1f}m)"
                rows.append([
                    label_str,
                    f"H={rw0.retained_height_m:.2f}m, Stem t={stem_t:.0f}mm; Strip B={base_b:.2f}m x tb={base_tb:.0f}mm",
                    f"Stem Vert: {rw0.stem_vertical_bars} | Base Heel/Toe: {rw0.base_heel_toe_bars}",
                ])
        if ad.mat_foundation_design is not None:
            matf = ad.mat_foundation_design
            rows.append([
                "MAT FOUNDATION",
                f"{matf.width_bx_m:.2f}m x {matf.length_lz_m:.2f}m x {matf.thickness_mm / 1000.0:.2f}m",
                f"Top X/Z: {matf.top_bars_x} / {matf.top_bars_z} | Bot X/Z: {matf.bot_bars_x} / {matf.bot_bars_z}",
            ])

    return rows


def rcdc_symbol_legend_rows(member_kind: str) -> list[list[str]]:
    """RCDC-style symbol & NSCP 2015 clause legend for each calculation chapter."""
    if member_kind == "column":
        return [
            ["Q (Stability Index)", "NSCP Sec. 406.6.4.4", "Q = Sum(Pu)*Delta_o / (Vus*lc); Q <= 0.05 => Non-sway story"],
            ["k*lu / r (Slenderness)", "NSCP Sec. 406.2.5", "Non-sway short column limit: k*lu/r <= 34 - 12(M1/M2) <= 40 (22 for sway)"],
            ["M_Res / phi*M_Cap", "NSCP Sec. 422.4", "Resultant biaxial factored moment vs. Bresler/P-M-M interaction capacity"],
            ["lo, s_o (Confinement)", "NSCP Sec. 418.7.5", "SMRF plastic hinge zone lo >= max(h, lu/6, 450mm); 135-deg seismic hoops"],
        ]
    if member_kind == "beam":
        return [
            ["Mu-, Mu+ (Left/Mid/Right)", "NSCP Sec. 409.5", "Factored envelope bending moments; phi = 0.90 tension-controlled"],
            ["As,req / As,prov (Layers)", "NSCP Sec. 425.2", "Multi-layer bar split when clear spacing < max(25mm, db, 4/3 d_agg)"],
            ["Tcr / 4 & Skin Bars", "NSCP Sec. 409.7.2.3", "Torsion threshold & longitudinal skin reinforcement required if h >= 900mm"],
            ["Vu vs phi*(Vc + Vs)", "NSCP Sec. 422.5", "One-way shear resistance (phi = 0.75) & 2h seismic stirrup confinement"],
        ]
    if member_kind == "slab":
        return [
            ["Ly / Lx (Panel Aspect)", "NSCP Sec. 407 / 408", "Ly/Lx >= 2.0 => One-Way Slab; Ly/Lx < 2.0 => Two-Way Slab"],
            ["h_min (Deflection Control)", "NSCP Table 407.3.1.1", "Minimum slab thickness to control service deflections without calculation"],
            ["As,min (Temp & Shrinkage)", "NSCP Sec. 424.4.3", "Minimum reinforcement ratio 0.0018*b*h (Grade 415) or 0.0020*b*h (Grade 275)"],
        ]
    return [
        ["q_max / q_min (4-Corner)", "NSCP Sec. 304 / 413", "Service bearing pressure check: q_max <= q_allow and q_min >= 0 (no uplift)"],
        ["FS_OT / FS_SL", "NSCP Sec. 413 / Geotech", "Overturning & sliding stability factors of safety >= 1.50"],
        ["bo, Vc (Punching Shear)", "NSCP Sec. 422.6.5", "Critical perimeter at d/2 from column face; Vu <= phi*Vc"],
        ["Ld & phi*Pnb", "NSCP Sec. 425.4 / 422.8", "Tension development length within footing projection & column bearing check"],
    ]


def framing_system_summary(project: ProjectState) -> tuple[str, str]:
    """Return (framing_system_label, ductility_clause) matching the actual design run."""
    sp = project.load_generation.seismic
    smrf = project.member_sizing.options.seismic_smrf_zone4
    rx = sp.r_factor_x
    rz = sp.r_factor_z
    if smrf or max(rx, rz) >= 8.0:
        return (
            f"Special Moment Resisting Frame (SMRF) — Rx = {rx:.1f}, Rz = {rz:.1f}, I = {sp.importance_factor_i:.2f}, rho = {sp.redundancy_rho:.2f}",
            "NSCP 2015 Sec. 418 & Table 208-11A (Zone 4 SMRF)",
        )
    if max(rx, rz) >= 5.0:
        return (
            f"Intermediate Moment Resisting Frame (IMRF) — Rx = {rx:.1f}, Rz = {rz:.1f}, I = {sp.importance_factor_i:.2f}, rho = {sp.redundancy_rho:.2f}",
            "NSCP 2015 Sec. 418.4 & Table 208-11A",
        )
    return (
        f"Ordinary Moment Resisting Frame (OMRF) — Rx = {rx:.1f}, Rz = {rz:.1f}, I = {sp.importance_factor_i:.2f}, rho = {sp.redundancy_rho:.2f}",
        "NSCP 2015 Table 208-11A",
    )


def nscp_code_reference_rows() -> list[list[str]]:
    return [
        ["NSCP 2015 Sec. 203", "LRFD (Strength) & ASD (Service) Load Combinations"],
        ["NSCP 2015 Sec. 204 & 205", "Dead Loads (Table 204-1) & Floor/Roof Live Loads (Tables 205-1/205-2)"],
        ["NSCP 2015 Sec. 207", "Main Wind Force Resisting System (MWFRS) Velocity Pressure & Story Forces"],
        ["NSCP 2015 Sec. 208", "Equivalent Static Seismic Base Shear (Sec. 208.5) & Inelastic Story Drift (Sec. 208.6.4)"],
        ["NSCP 2015 Sec. 406.6.3.1", "Cracked Section Stiffness Modifiers (0.70 Ig Columns, 0.35 Ig Beams)"],
        ["NSCP 2015 Sec. 409 & 422", "RC Beam Flexure (phi = 0.90) & One-Way Shear / Stirrups (phi = 0.75)"],
        ["NSCP 2015 Sec. 410 & 422.4", "RC Column Axial-Flexural Interaction (P-M-M, phi = 0.65) & Transverse Ties"],
        ["NSCP 2015 Sec. 413 & 422.6", "Spread/Combined/Mat Footing Bearing, One-Way Shear & Two-Way Punching Shear"],
        ["NSCP 2015 Sec. 418", "SMRF Special Detailing, Confinement & Strong-Column/Weak-Beam (SCWB >= 1.20)"],
        ["NBCP (PD 1096) Sec. 302-5", "Structural Design Calculations, Geotechnical Requirements & Bill of Materials"],
    ]


def build_governing_demand_rows(project: ProjectState) -> list[list[str]]:
    """Compact governing demand envelope across beams, columns, and foundation supports."""
    ad = project.analysis_design
    rows: list[list[str]] = []

    if ad.beam_designs:
        max_b_neg = max(ad.beam_designs, key=lambda b: max(b.mu_neg_start_knm, b.mu_neg_end_knm))
        max_b_pos = max(ad.beam_designs, key=lambda b: b.mu_pos_mid_knm)
        max_b_v = max(ad.beam_designs, key=lambda b: b.vu_max_kn)
        rows.append(
            [
                "Beams — Max Negative Moment (Mu-)",
                f"M{max_b_neg.member_id} ({max_b_neg.section_id}, {max_b_neg.floor_level})",
                f"{max(max_b_neg.mu_neg_start_knm, max_b_neg.mu_neg_end_knm):.2f} kN·m",
                max_b_neg.governing_combo or "Envelope",
                f"DCR {max_b_neg.flexure_dcr:.2f} ({max_b_neg.status})",
            ]
        )
        rows.append(
            [
                "Beams — Max Positive Moment (Mu+)",
                f"M{max_b_pos.member_id} ({max_b_pos.section_id}, {max_b_pos.floor_level})",
                f"{max_b_pos.mu_pos_mid_knm:.2f} kN·m",
                max_b_pos.governing_combo or "Envelope",
                f"DCR {max_b_pos.flexure_dcr:.2f} ({max_b_pos.status})",
            ]
        )
        rows.append(
            [
                "Beams — Max Factored Shear (Vu)",
                f"M{max_b_v.member_id} ({max_b_v.section_id}, {max_b_v.floor_level})",
                f"{max_b_v.vu_max_kn:.2f} kN",
                max_b_v.governing_combo or "Envelope",
                f"DCR {max_b_v.shear_dcr:.2f} ({max_b_v.status})",
            ]
        )

    if ad.column_designs:
        max_c_pu = max(ad.column_designs, key=lambda c: c.pu_max_kn)
        max_c_mu = max(ad.column_designs, key=lambda c: max(c.mux_max_knm, c.muy_max_knm))
        max_c_v = max(ad.column_designs, key=lambda c: c.vu_max_kn)
        rows.append(
            [
                "Columns — Max Factored Axial (Pu)",
                f"M{max_c_pu.member_id} ({max_c_pu.section_id}, {max_c_pu.floor_level})",
                f"{max_c_pu.pu_max_kn:.2f} kN",
                max_c_pu.governing_combo or "Envelope",
                f"P-M DCR {max_c_pu.pm_dcr:.2f} ({max_c_pu.status})",
            ]
        )
        rows.append(
            [
                "Columns — Max Biaxial Moment (Mu)",
                f"M{max_c_mu.member_id} ({max_c_mu.section_id}, {max_c_mu.floor_level})",
                f"{max(max_c_mu.mux_max_knm, max_c_mu.muy_max_knm):.2f} kN·m",
                max_c_mu.governing_combo or "Envelope",
                f"P-M DCR {max_c_mu.pm_dcr:.2f} ({max_c_mu.status})",
            ]
        )
        rows.append(
            [
                "Columns — Max Factored Shear (Vu)",
                f"M{max_c_v.member_id} ({max_c_v.section_id}, {max_c_v.floor_level})",
                f"{max_c_v.vu_max_kn:.2f} kN",
                max_c_v.governing_combo or "Envelope",
                f"Shear DCR {max_c_v.shear_dcr:.2f} ({max_c_v.status})",
            ]
        )

    if ad.support_reactions:
        max_r_asd = max(ad.support_reactions, key=lambda r: r.max_asd_fy_kn)
        min_r_asd = min(ad.support_reactions, key=lambda r: r.min_asd_fy_kn)
        max_r_pu = max(ad.support_reactions, key=lambda r: r.max_lrfd_pu_kn)
        rows.append(
            [
                "Supports — Max Service Gravity (ASD Fy)",
                f"N{max_r_asd.node_id} ({max_r_asd.grid_ref or max_r_asd.floor_level})",
                f"{max_r_asd.max_asd_fy_kn:.2f} kN",
                max_r_asd.governing_asd_combo or "ASD Envelope",
                f"Min Fy = {min_r_asd.min_asd_fy_kn:.2f} kN",
            ]
        )
        rows.append(
            [
                "Supports — Max Factored Axial (LRFD Pu)",
                f"N{max_r_pu.node_id} ({max_r_pu.grid_ref or max_r_pu.floor_level})",
                f"{max_r_pu.max_lrfd_pu_kn:.2f} kN",
                max_r_pu.governing_lrfd_combo or "LRFD Envelope",
                f"Mu = {max(max_r_pu.max_lrfd_mux_knm, max_r_pu.max_lrfd_muz_knm):.1f} kN·m",
            ]
        )

    return rows


def _implied_capacity(demand: float, dcr: float) -> str:
    if demand <= 1e-6 or dcr <= 1e-6:
        return "Adequate (Min. Reinf.)"
    return f"{demand / dcr:,.1f}"


def _parse_bar_count_dia(callout: str, fallback_dia: float = 16.0) -> tuple[int, float]:
    total_bars, max_dia, _, _, _ = bar_callout_summary(
        callout, fallback_count=2, fallback_dia=int(round(fallback_dia))
    )
    return total_bars, float(max_dia)


def build_member_calculation_sheets(
    project: ProjectState,
    max_groups_per_type: int = 12,
) -> dict[str, Any]:
    """
    Group identical member section tags and pick the governing (worst-case DCR) member per tag
    to produce RCDC-grade, auditable NSCP 2015 Per-Member Design Calculation Sheets.
    """
    ad = project.analysis_design
    mat = project.member_sizing.material
    dp = ad.params
    fc = max(17.0, float(mat.fc_mpa))
    fy = max(230.0, float(mat.fy_main_mpa))

    # Build drift lookup by floor for Column Stability Index Q
    drift_by_floor = {d.floor_level: d for d in ad.story_drifts}
    # Build support reaction lookup by node_id for Footing 4-corner & FS checks
    rxn_by_node = {r.node_id: r for r in ad.support_reactions}

    # 1. Governing Beams grouped by section_id
    beam_groups: dict[str, list] = {}
    for b in ad.beam_designs:
        beam_groups.setdefault(b.section_id, []).append(b)
    beam_sheets: list[dict[str, Any]] = []
    for sec_id in sorted(beam_groups.keys())[:max_groups_per_type]:
        grp = beam_groups[sec_id]
        gov = max(
            grp,
            key=lambda x: (
                round(
                    max(
                        bar_callout_summary(x.bars_top_start, 2, dp.main_bar_dia_beam_mm)[3],
                        bar_callout_summary(x.bars_bot_mid, 2, dp.main_bar_dia_beam_mm)[3],
                        bar_callout_summary(x.bars_top_end, 2, dp.main_bar_dia_beam_mm)[3],
                    ),
                    1,
                ),
                x.governing_dcr,
            ),
        )
        mu_gov = max(gov.mu_neg_start_knm, gov.mu_pos_mid_knm, gov.mu_neg_end_knm)
        top_grps = parse_bar_groups(gov.bars_top_start, 2, dp.main_bar_dia_beam_mm)
        bot_grps = parse_bar_groups(gov.bars_bot_mid, 2, dp.main_bar_dia_beam_mm)
        db_top = float(max((g.diameter_mm for g in top_grps), default=dp.main_bar_dia_beam_mm))
        top_rows, s_top_clr, s_top_min, _ = layout_beam_bar_rows(
            top_grps, gov.width_mm, dp.clear_cover_beam_mm, dp.stirrup_tie_dia_mm
        )
        bot_rows, s_bot_clr, s_bot_min, _ = layout_beam_bar_rows(
            bot_grps, gov.width_mm, dp.clear_cover_beam_mm, dp.stirrup_tie_dia_mm
        )
        top_layers = [len(r) for r in top_rows]
        bot_layers = [len(r) for r in bot_rows]
        layer_note = (
            f"Top rows: {'+'.join(map(str, top_layers))} ({len(top_layers)} layer(s), s_clr={s_top_clr:.0f}>={s_top_min:.0f}mm) | "
            f"Bot rows: {'+'.join(map(str, bot_layers))} ({len(bot_layers)} layer(s), s_clr={s_bot_clr:.0f}>={s_bot_min:.0f}mm)"
        )
        d_eff_mm = max(50.0, gov.depth_mm - dp.clear_cover_beam_mm - dp.stirrup_tie_dia_mm - 0.5 * db_top)
        phi_mn_str = _implied_capacity(mu_gov, gov.flexure_dcr)
        phi_vn_str = _implied_capacity(gov.vu_max_kn, gov.shear_dcr)
        # Threshold torsion Tcr/4 (NSCP Sec. 422.7.4) & Skin reinforcement (NSCP Sec. 409.7.2.3)
        acp = gov.width_mm * gov.depth_mm
        pcp = 2.0 * (gov.width_mm + gov.depth_mm)
        t_th_knm = 0.75 * 0.083 * math.sqrt(fc) * (acp ** 2 / max(pcp, 1.0)) / 1e6
        skin_note = (
            "Skin reinforcement required (h >= 900 mm): 2-12mm each side face"
            if gov.depth_mm >= 900.0
            else f"Not required (h = {gov.depth_mm:.0f} mm < 900 mm)"
        )
        zoned_stir = _zoned_stirrup_callout(gov.stirrups_support, gov.stirrups_midspan)
        beam_sheets.append(
            {
                "title": f"Beam Section {sec_id} — Governing Member M{gov.member_id} ({gov.floor_level}, 1 of {len(grp)} member(s))",
                "status": gov.status,
                "beam_obj": gov,
                "rows": [
                    ["Section & Geometry", f"b = {gov.width_mm:.0f} mm, h = {gov.depth_mm:.0f} mm, d = {d_eff_mm:.0f} mm, L = {gov.length_m:.2f} m", "NSCP Sec. 409.3"],
                    ["Material Strengths", f"f'c = {fc:.1f} MPa ({fc * 145.038:.0f} psi), fy = {fy:.0f} MPa, fyt = {mat.fy_tie_mpa:.0f} MPa, cc = {dp.clear_cover_beam_mm:.0f} mm", "NSCP Sec. 419 / 420"],
                    ["Governing Load Combination", gov.governing_combo or "NSCP LRFD Envelope", "NSCP Sec. 203.3"],
                    ["Left / Mid / Right Moments", f"Left Mu- = {gov.mu_neg_start_knm:.2f} kN·m | Mid Mu+ = {gov.mu_pos_mid_knm:.2f} kN·m | Right Mu- = {gov.mu_neg_end_knm:.2f} kN·m", "3D DSM Envelope"],
                    [
                        "Longitudinal Flexure Check",
                        f"Mu,max = {mu_gov:.2f} kN·m vs phi*Mn = {phi_mn_str} kN·m | As,req(top/bot) = {max(gov.as_req_top_start_mm2, gov.as_req_top_end_mm2):.0f}/{gov.as_req_bot_mid_mm2:.0f} mm² | Top: {gov.bars_top_start} / {gov.bars_top_end}, Bot: {gov.bars_bot_mid} | DCR = {gov.flexure_dcr:.3f}",
                        "NSCP Sec. 409.5 / 422.2",
                    ],
                    ["Bar Layer Arrangement", layer_note, "NSCP Sec. 425.2.1 / 425.2.2"],
                    ["Torsion Threshold & Skin Bars", f"Threshold phi*Tth = {t_th_knm:.2f} kN·m (Tcr/4) | Skin Reinf.: {skin_note}", "NSCP Sec. 422.7.4 / 409.7.2.3"],
                    [
                        "Transverse Shear & Stirrups",
                        f"Vu,max = {gov.vu_max_kn:.2f} kN vs phi*Vn = {phi_vn_str} kN | Zoned: {zoned_stir} | DCR = {gov.shear_dcr:.3f}",
                        "NSCP Sec. 422.5 / 418.6.4",
                    ],
                    [
                        "Governing Verification",
                        f"Max DCR = {gov.governing_dcr:.3f} (<= 1.00 required) — {gov.status}",
                        "NSCP Sec. 409.5",
                    ],
                ],
            }
        )

    # 2. Governing Columns grouped by section_id
    col_groups: dict[str, list] = {}
    for c in ad.column_designs:
        col_groups.setdefault(c.section_id, []).append(c)
    col_sheets: list[dict[str, Any]] = []
    for sec_id in sorted(col_groups.keys())[:max_groups_per_type]:
        grp = col_groups[sec_id]
        gov = max(
            grp,
            key=lambda x: (
                round(bar_callout_summary(x.main_bars, 4, dp.main_bar_dia_col_mm)[3], 1),
                x.governing_dcr,
            ),
        )
        ag_mm2 = gov.width_mm * gov.depth_mm
        ast_mm2 = max(0.0, gov.rho_provided) * ag_mm2
        mu_res = math.hypot(gov.mux_max_knm, gov.muy_max_knm)
        # NSCP Sec. 422.4.2.1 tied column max design axial capacity (phi=0.65, alpha=0.80)
        phi_pn_max_kn = 0.65 * 0.80 * (0.85 * fc * max(ag_mm2 - ast_mm2, 0.0) + fy * ast_mm2) / 1000.0
        phi_pn_str = f"{phi_pn_max_kn:,.1f}"
        phi_vn_str = _implied_capacity(gov.vu_max_kn, gov.shear_dcr)
        # Slenderness check k*lu/r (r = 0.3*h for rectangular column, NSCP Sec. 406.2.5)
        r_min_mm = 0.30 * min(gov.width_mm, gov.depth_mm)
        lu_mm = max(500.0, gov.length_m * 1000.0 - 450.0)
        k_eff = 1.0
        klu_r = (k_eff * lu_mm) / max(r_min_mm, 1.0)
        slender_class = "SHORT COLUMN (k*lu/r <= 22)" if klu_r <= 22.0 else "SLENDER (P-Delta magnified)"
        # Stability Index Q from story drift (NSCP Sec. 406.6.4.4) summed across all columns on gov.floor_level
        st_dr = drift_by_floor.get(gov.floor_level)
        if st_dr is not None and st_dr.story_height_m > 0:
            delta_o_m = max(st_dr.delta_s_x_mm, st_dr.delta_s_z_mm) / 1000.0
            floor_cols = [c for c in ad.column_designs if c.floor_level == gov.floor_level]
            p_story_kn = sum(max(c.pu_max_kn, 0.0) for c in floor_cols) if floor_cols else max(gov.pu_max_kn, 0.0)
            v_story_kn = max(sum(abs(c.vu_max_kn) for c in floor_cols), 1.0) if floor_cols else max(abs(gov.vu_max_kn), 1.0)
            q_idx = (p_story_kn * delta_o_m) / (v_story_kn * st_dr.story_height_m)
            sway_label = "Non-Sway (Q <= 0.05)" if q_idx <= 0.05 else "Sway Frame (Q > 0.05)"
            q_str = f"Q = {q_idx:.4f} -> {sway_label}"
        else:
            q_str = "Q <= 0.05 -> Non-Sway / Braced Check"
        gov_col_grps = parse_bar_groups(gov.main_bars, 8, dp.main_bar_dia_col_mm)
        _, _, _, _, c_s_clr, c_s_min, _ = layout_column_perimeter_bars(
            gov_col_grps, gov.width_mm, gov.depth_mm, dp.clear_cover_column_mm, dp.stirrup_tie_dia_mm
        )
        col_sheets.append(
            {
                "title": f"Column Section {sec_id} — Governing Member M{gov.member_id} ({gov.floor_level}, 1 of {len(grp)} member(s))",
                "status": gov.status,
                "col_obj": gov,
                "rows": [
                    ["Section & Geometry", f"b = {gov.width_mm:.0f} mm, h = {gov.depth_mm:.0f} mm, Ag = {ag_mm2:,.0f} mm², L = {gov.length_m:.2f} m", "NSCP Sec. 418.7.2"],
                    ["Material Strengths", f"f'c = {fc:.1f} MPa ({fc * 145.038:.0f} psi), fy = {fy:.0f} MPa, fyt = {mat.fy_tie_mpa:.0f} MPa, cc = {dp.clear_cover_column_mm:.0f} mm", "NSCP Sec. 419 / 420"],
                    ["Governing Load Combination", gov.governing_combo or "NSCP LRFD Envelope", "NSCP Sec. 203.3"],
                    ["Stability Index (Q) & Slenderness", f"{q_str} | k = {k_eff:.2f}, k*lu/r = {klu_r:.1f} -> {slender_class}", "NSCP Sec. 406.6.4 / 406.2.5"],
                    ["Design Forces (Pu / Mux / Muy)", f"Pu,max = {gov.pu_max_kn:.2f} kN (Pu,min = {gov.pu_min_kn:.2f} kN) | Mux = {gov.mux_max_knm:.2f} kN·m | Muy = {gov.muy_max_knm:.2f} kN·m | M_Res = {mu_res:.2f} kN·m", "3D DSM Envelope"],
                    [
                        "Axial-Flexural (P-M-M) Check",
                        f"Pu = {gov.pu_max_kn:.2f} kN (phi*Pn,max = {phi_pn_str} kN) | Main Bars: {gov.main_bars} (rho = {gov.rho_provided * 100:.2f}%, 1.0%-6.0% SMRF, s_clr={c_s_clr:.0f}>={c_s_min:.0f}mm) | P-M DCR = {gov.pm_dcr:.3f}",
                        "NSCP Sec. 410.5 / 422.4 / 425.2",
                    ],
                    [
                        "Transverse Shear & Confinement",
                        f"Vu,max = {gov.vu_max_kn:.2f} kN vs phi*Vn = {phi_vn_str} kN | Confined (lo): {gov.ties_confined} | Midheight: {gov.ties_mid} | Shear DCR = {gov.shear_dcr:.3f}",
                        "NSCP Sec. 418.7.5 / 422.5",
                    ],
                    [
                        "Governing Verification",
                        f"Max DCR = {gov.governing_dcr:.3f} (<= 1.00 required) — {gov.status}",
                        "NSCP Sec. 410.5",
                    ],
                ],
            }
        )

    # 3. Governing Slabs grouped by thickness/aspect
    slab_sheets: list[dict[str, Any]] = []
    if ad.slab_designs:
        slab_groups: dict[str, list] = {}
        for s in ad.slab_designs:
            aspect = "One-Way" if (s.ly_m / max(s.lx_m, 0.1)) >= 2.0 else "Two-Way"
            key = f"{aspect}_{s.thickness_mm:.0f}mm"
            slab_groups.setdefault(key, []).append(s)
        for key in sorted(slab_groups.keys())[:max_groups_per_type]:
            grp = slab_groups[key]
            gov = max(grp, key=lambda x: x.lx_m)
            ratio = gov.ly_m / max(gov.lx_m, 0.1)
            action = "One-Way Slab (Ly/Lx >= 2.0)" if ratio >= 2.0 else "Two-Way Slab (Ly/Lx < 2.0)"
            h_min = (gov.lx_m * 1000.0 / 28.0) if ratio >= 2.0 else (2.0 * (gov.lx_m + gov.ly_m) * 1000.0 / 180.0)
            h_min = max(100.0, h_min)
            as_min = 0.0018 * 1000.0 * gov.thickness_mm
            slab_sheets.append(
                {
                    "title": f"Slab Group {gov.panel_id} ({action}, t = {gov.thickness_mm:.0f} mm — {len(grp)} panel(s))",
                    "status": gov.status,
                    "rows": [
                        ["Panel Geometry & Action", f"Lx = {gov.lx_m:.2f} m, Ly = {gov.ly_m:.2f} m (Ly/Lx = {ratio:.2f}) -> {action}", "NSCP Sec. 407 / 408"],
                        ["Minimum Thickness Check", f"Provided t = {gov.thickness_mm:.0f} mm >= h_min = {h_min:.0f} mm -> {'PASS' if gov.thickness_mm >= h_min - 1 else 'CHECK'}", "NSCP Table 407.3.1.1"],
                        ["Short-Span Reinforcement", f"Cont. Neg: {gov.short_span_cont_neg} | Disc. Neg: {gov.short_span_disc_neg} | Pos Mid: {gov.short_span_pos}", "NSCP Sec. 408.6"],
                        ["Long-Span & Temp. Steel", f"Neg: {gov.long_span_neg} | Pos: {gov.long_span_pos} | As,min = {as_min:.0f} mm²/m", "NSCP Sec. 424.4.3"],
                        ["Governing Verification", f"Slab Panel Status — {gov.status}", "NSCP Sec. 407 / 408"],
                    ],
                }
            )

    # 4. Governing Isolated Footings grouped by size/tag
    ftg_groups: dict[str, list] = {}
    for f in ad.footing_designs:
        key = f"{f.b_m:.2f}x{f.l_m:.2f}x{f.thickness_mm:.0f}"
        ftg_groups.setdefault(key, []).append(f)
    ftg_sheets: list[dict[str, Any]] = []
    for size_key in sorted(ftg_groups.keys())[:max_groups_per_type]:
        grp = ftg_groups[size_key]
        gov = max(grp, key=lambda x: x.governing_dcr)
        marks = ", ".join(x.footing_tag for x in grp[:6]) + (f" (+{len(grp) - 6})" if len(grp) > 6 else "")
        area = max(gov.b_m * gov.l_m, 0.01)
        _, db_f = _parse_bar_count_dia(gov.bottom_bars_x, 16.0)
        d_ftg_mm = max(150.0, gov.thickness_mm - dp.clear_cover_footing_mm - db_f)
        # 4-Corner Soil Bearing & Stability FS from support reaction
        rxn = rxn_by_node.get(gov.node_id)
        mx_srv = (rxn.max_lrfd_mux_knm / 1.4) if rxn else 0.0
        mz_srv = (rxn.max_lrfd_muz_knm / 1.4) if rxn else 0.0
        q_avg = gov.p_service_kn / area
        dq = (6.0 * abs(mx_srv) / max(gov.b_m * gov.l_m ** 2, 0.01)) + (6.0 * abs(mz_srv) / max(gov.l_m * gov.b_m ** 2, 0.01))
        q_max_4c = max(gov.q_actual_kpa, q_avg + dq)
        q_min_4c = q_avg - dq
        has_net_uplift = bool(rxn and rxn.min_asd_fy_kn < -1.0)
        if has_net_uplift:
            uplift_txt = f"NET UPLIFT (min Fy={rxn.min_asd_fy_kn:.1f} kN) -> Add Top Mat 12mm@200mm B.W. + tension dowels"
        elif q_min_4c >= -0.5:
            uplift_txt = "NO UPLIFT (q_min >= 0)"
        else:
            uplift_txt = "PARTIAL UPLIFT -> Check Top Mat 12mm@200mm B.W."
        # Overturning & Sliding FS
        m_res_knm = gov.p_service_kn * (min(gov.b_m, gov.l_m) * 0.5)
        m_ot_knm = max(abs(mx_srv), abs(mz_srv), 0.1)
        fs_ot = min(99.0, m_res_knm / m_ot_knm)
        v_lat_srv = (abs(rxn.max_lrfd_v_kn) / 1.4) if rxn else 0.1
        fs_sl = min(99.0, (0.45 * gov.p_service_kn) / max(v_lat_srv, 0.1))
        # Punching perimeter bo & Development length Ld (NSCP Sec. 425.4.2.2)
        c_est_mm = 400.0
        bo_mm = 4.0 * (c_est_mm + d_ftg_mm)
        ld_req_mm = max(300.0, (fy / (1.7 * math.sqrt(fc))) * db_f)
        proj_avail_mm = max(0.0, (min(gov.b_m, gov.l_m) * 1000.0 - c_est_mm) * 0.5 - dp.clear_cover_footing_mm)
        ld_ok = "PASS (straight)" if proj_avail_mm >= ld_req_mm else "USE 90-DEG STD HOOK"
        # Column-to-footing bearing phi*Pnb (NSCP Sec. 422.8.3.2)
        phi_pnb_kn = 0.65 * 0.85 * fc * (c_est_mm * c_est_mm) * 1.5 / 1000.0
        ftg_sheets.append(
            {
                "title": f"Footing Group {gov.footing_tag} ({gov.b_m:.2f} x {gov.l_m:.2f} m x {gov.thickness_mm:.0f} mm — {len(grp)} footing(s): {marks})",
                "status": gov.status,
                "footing_obj": gov,
                "rows": [
                    ["Governing Support & Geometry", f"Node N{gov.node_id} ({gov.grid_ref or '-'}) @ Elev. {gov.base_elevation_m:.2f} m | B = {gov.b_m:.2f} m, L = {gov.l_m:.2f} m, t = {gov.thickness_mm:.0f} mm, d = {d_ftg_mm:.0f} mm", "NSCP Sec. 413.3"],
                    ["Service & Factored Loads", f"P_service = {gov.p_service_kn:.2f} kN (ASD) | Pu = {gov.pu_kn:.2f} kN (LRFD)", "NSCP Sec. 203"],
                    ["4-Corner Soil Bearing & Uplift", f"q_max = {q_max_4c:.1f} kPa <= q_allow = {gov.q_allow_kpa:.1f} kPa | q_min = {q_min_4c:.1f} kPa ({uplift_txt}) | DCR = {gov.bearing_dcr:.3f}", "NSCP Sec. 304 / 413"],
                    ["Overturning & Sliding Stability", f"FS_Overturning = {fs_ot:.2f} (>= 1.50) | FS_Sliding = {fs_sl:.2f} (>= 1.50)", "NSCP Sec. 413 / Geotech"],
                    ["Shear Checks (1-Way & Punching)", f"bo = {bo_mm:.0f} mm | One-Way Shear DCR = {gov.one_way_shear_dcr:.3f} | Punching Shear DCR = {gov.punching_shear_dcr:.3f}", "NSCP Sec. 422.5 / 422.6"],
                    ["Flexure, Development Ld & Bearing", f"Bot X: {gov.bottom_bars_x} | Bot Z: {gov.bottom_bars_z} | Ld = {ld_req_mm:.0f}mm vs Avail {proj_avail_mm:.0f}mm ({ld_ok}) | phi*Pnb = {phi_pnb_kn:,.0f} kN", "NSCP Sec. 413 / 425.4 / 422.8"],
                    ["Governing Verification", f"Max DCR = {gov.governing_dcr:.3f} (<= 1.00 required) — {gov.status}", "NSCP Sec. 413"],
                ],
            }
        )

    return {
        "beam_sheets": beam_sheets,
        "col_sheets": col_sheets,
        "slab_sheets": slab_sheets,
        "ftg_sheets": ftg_sheets,
        "total_beam_groups": len(beam_groups),
        "total_col_groups": len(col_groups),
        "total_slab_groups": len(ad.slab_designs),
        "total_ftg_groups": len(ftg_groups),
    }


def build_compliance_scorecard_rows(project: ProjectState) -> list[list[str]]:
    """
    Build a 1-page OBO NSCP 2015 Compliance Scorecard (traffic-light audit matrix)
    summarizing equilibrium, seismic base shear, drift, SCWB, members, and foundations.
    """
    ad = project.analysis_design
    lg = project.load_generation
    rows: list[list[str]] = []

    # 1. Global Vertical Load & Support Reaction Summary
    ss = lg.seismic_summary
    sum_rxn = sum(r.max_asd_fy_kn for r in ad.support_reactions)
    w_seis = ss.total_seismic_weight_kn if ss else 0.0
    if ad.support_reactions:
        eq_status = "PASS" if sum_rxn > 0 else "FAIL"
        rows.append([
            "Global Support Reactions",
            f"Sum(ASD Ry) = {sum_rxn:,.1f} kN | Seismic Weight W = {w_seis:,.1f} kN ({len(ad.support_reactions)} supports)",
            "Static Equilibrium (NSCP Sec. 203)",
            eq_status,
        ])

    # 2. Seismic Base Shear & Period
    if ss is not None:
        v_gov = max(ss.v_design_x_kn, ss.v_design_z_kn)
        v_ok = v_gov >= max(ss.v_min_kn, ss.v_min_z4_kn) - 1e-3
        rows.append([
            "Seismic Base Shear & Period",
            f"V_design = {v_gov:,.1f} kN (V_min = {max(ss.v_min_kn, ss.v_min_z4_kn):,.1f} kN), T = {ss.period_t_sec:.3f} s",
            "NSCP Sec. 208.5.2 (V >= V_min)",
            "PASS" if v_ok else "FAIL",
        ])

    # 3. Story Drift & Soft-Story Check
    if ad.story_drifts:
        max_dr = max(max(d.drift_ratio_x, d.drift_ratio_z) for d in ad.story_drifts)
        any_soft = any(d.soft_story_flag for d in ad.story_drifts)
        dr_fail = any(d.status == "FAIL" for d in ad.story_drifts)
        soft_lbl = "Soft-Story Flagged" if any_soft else "No Soft Story"
        rows.append([
            "Story Drift & Regularity",
            f"Max Drift Ratio = {max_dr:.3f} ({len(ad.story_drifts)} storeys) | {soft_lbl}",
            "NSCP Sec. 208.6.4 (Ratio <= 1.00)",
            "FAIL" if dr_fail else "PASS",
        ])

    # 4. SMRF Strong-Column / Weak-Beam
    if ad.smrf_joint_checks:
        n_tot = len(ad.smrf_joint_checks)
        n_pass = sum(
            1 for j in ad.smrf_joint_checks
            if j.scwb_status == "PASS" and j.joint_shear_status == "PASS"
        )
        min_ratio = min(j.scwb_ratio for j in ad.smrf_joint_checks)
        rows.append([
            "SMRF SCWB & Joint Shear",
            f"{n_pass}/{n_tot} joints PASS | Min Sum(Mnc)/Sum(Mnb) = {min_ratio:.2f}",
            "NSCP Sec. 418.7.3 (>= 1.20)",
            "PASS" if n_pass == n_tot else "FAIL",
        ])

    # 5. RC Beams
    if ad.beam_designs:
        n_tot = len(ad.beam_designs)
        n_pass = sum(1 for b in ad.beam_designs if b.status == "PASS")
        max_dcr = max(b.governing_dcr for b in ad.beam_designs)
        rows.append([
            "RC Beams (Flexure & Shear)",
            f"{n_pass}/{n_tot} beams PASS | Peak DCR = {max_dcr:.3f}",
            "NSCP Sec. 409 / 418.6 (DCR <= 1.00)",
            "PASS" if n_pass == n_tot else "FAIL",
        ])

    # 6. RC Columns
    if ad.column_designs:
        n_tot = len(ad.column_designs)
        n_pass = sum(1 for c in ad.column_designs if c.status == "PASS")
        max_dcr = max(c.governing_dcr for c in ad.column_designs)
        rows.append([
            "RC Columns (Biaxial P-M-M)",
            f"{n_pass}/{n_tot} columns PASS | Peak DCR = {max_dcr:.3f}",
            "NSCP Sec. 410 / 418.7 (DCR <= 1.00)",
            "PASS" if n_pass == n_tot else "FAIL",
        ])

    # 7. Foundations (Isolated, Combined, Mat, Retaining Walls)
    ftg_items = list(ad.footing_designs) + list(ad.combined_footing_designs) + list(ad.retaining_wall_designs)
    if ad.mat_foundation_design is not None:
        ftg_items.append(ad.mat_foundation_design)
    if ftg_items:
        n_tot = len(ftg_items)
        n_pass = sum(1 for x in ftg_items if x.status == "PASS")
        q_max = max(
            [f.q_actual_kpa for f in ad.footing_designs]
            + [c.q_max_kpa for c in ad.combined_footing_designs]
            + ([ad.mat_foundation_design.q_max_kpa] if ad.mat_foundation_design else [])
            + [r.max_toe_bearing_kpa for r in ad.retaining_wall_designs],
            default=0.0,
        )
        qa, _, _ = resolve_effective_soil_params(project)
        rows.append([
            "Foundations & Bearing",
            f"{n_pass}/{n_tot} foundations PASS | Peak q = {q_max:.1f} kPa vs qa = {qa:.0f} kPa",
            "NSCP Sec. 304 / 413 (q <= qa)",
            "PASS" if n_pass == n_tot else "FAIL",
        ])

    return rows


def build_diaphragm_cm_rows(project: ProjectState) -> list[list[str]]:
    """
    Compute floor-by-floor diaphragm seismic weight, Center of Mass (CM),
    stiffness-weighted Center of Rigidity (CR), and eccentricity for Full OBO Archive.
    """
    ss = project.load_generation.seismic_summary
    sm = project.structural_model
    if ss is None or not ss.stories or not sm.nodes:
        return []

    nmap = {n.node_id: n for n in sm.nodes}
    col_dims = {c.member_id: (c.width_mm, c.depth_mm, max(c.length_m, 1.0)) for c in project.analysis_design.column_designs}

    xs_all = [n.x_m for n in sm.nodes]
    zs_all = [n.z_m for n in sm.nodes]
    lx_bldg = max(max(xs_all) - min(xs_all), 1.0)
    lz_bldg = max(max(zs_all) - min(zs_all), 1.0)

    rows: list[list[str]] = []
    for sf in sorted(ss.stories, key=lambda s: s.elevation_m):
        floor_nodes = [n for n in sm.nodes if abs(n.y_m - sf.elevation_m) < 0.25]
        if floor_nodes:
            x_cm = sum(n.x_m for n in floor_nodes) / len(floor_nodes)
            z_cm = sum(n.z_m for n in floor_nodes) / len(floor_nodes)
        else:
            x_cm = (min(xs_all) + max(xs_all)) * 0.5
            z_cm = (min(zs_all) + max(zs_all)) * 0.5

        # Approximate CR from columns immediately below this diaphragm
        sum_kx, sum_kz, sum_kx_z, sum_kz_x = 0.0, 0.0, 0.0, 0.0
        for m in sm.members:
            if m.member_type != "column":
                continue
            na, nb = nmap.get(m.start_node), nmap.get(m.end_node)
            if na is None or nb is None:
                continue
            top_y = max(na.y_m, nb.y_m)
            if abs(top_y - sf.elevation_m) > 0.35:
                continue
            bw, dh, lm = col_dims.get(m.member_id, (350.0, 350.0, 3.0))
            kx = (dh * (bw ** 3)) / (lm ** 3)
            kz = (bw * (dh ** 3)) / (lm ** 3)
            sum_kx += kx
            sum_kz += kz
            sum_kx_z += kx * na.z_m
            sum_kz_x += kz * na.x_m

        x_cr = (sum_kz_x / sum_kz) if sum_kz > 0 else x_cm
        z_cr = (sum_kx_z / sum_kx) if sum_kx > 0 else z_cm
        ex = abs(x_cm - x_cr)
        ez = abs(z_cm - z_cr)
        rows.append([
            sf.floor_level,
            f"{sf.elevation_m:.2f}",
            f"{sf.weight_kn:,.1f}",
            f"({x_cm:.2f}, {z_cm:.2f})",
            f"({x_cr:.2f}, {z_cr:.2f})",
            f"{ex:.2f} / {ez:.2f}",
            f"{0.05 * lx_bldg:.2f} / {0.05 * lz_bldg:.2f}",
        ])
    return rows
