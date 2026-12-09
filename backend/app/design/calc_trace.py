from __future__ import annotations

import math
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ..models import (
    BarCalloutSpec,
    BeamDesignResult,
    ColumnDesignResult,
    FootingDesignResult,
    ProjectState,
    RetainingWallDesign,
    RetainingWallInput,
    RoofTrussDesign,
    SlabDesignSchedule,
)
from ..reports.calc_sheets import resolve_effective_soil_params
from .bar_callouts import (
    bar_area_mm2,
    layout_beam_bar_rows,
    layout_column_perimeter_bars,
    parse_bar_groups,
)
from .foundation_suite import compute_net_bearing_kpa
from .retaining_wall import _evaluate_retaining_wall, resolve_wall_allowable_bearing_kpa


class CalcTraceInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str
    value: str
    unit: str = ""
    source: str = ""


class CalcTraceStep(BaseModel):
    model_config = ConfigDict(extra="forbid")
    check_name: str
    code_clause: str
    equation: str
    intermediate: str
    demand: str
    capacity: str
    ratio: str
    status: Literal["PASS", "FAIL", "INFO"]


class CalcTraceLimitation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    severity: Literal["warning", "info"]
    code: str
    title: str
    detail: str


class MemberCalculationTrace(BaseModel):
    model_config = ConfigDict(extra="forbid")
    project_id: str
    element_type: Literal["beam", "column", "footing", "slab", "retaining_wall", "roof_truss"]
    element_id: str
    title: str
    subtitle: str
    design_code: str
    governing_combo: str
    governing_dcr: float | None = None
    status: Literal["PASS", "FAIL"]
    solver_stability_status: str
    analysis_source: str
    engineer_approved: bool
    summary_callouts: list[CalcTraceInput] = Field(default_factory=list)
    inputs: list[CalcTraceInput] = Field(default_factory=list)
    steps: list[CalcTraceStep] = Field(default_factory=list)
    limitations: list[CalcTraceLimitation] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


_VALID_TYPES = {"beam", "column", "footing", "slab", "retaining_wall", "roof_truss"}


def _parse_int_id(raw_id: str, prefix: str = "") -> int | None:
    txt = str(raw_id or "").strip()
    if prefix and txt.upper().startswith(prefix.upper()):
        txt = txt[len(prefix) :].strip()
    if txt.isdigit():
        return int(txt)
    return None


def _parse_stirrup_callout(callout: str, fallback_dia: int = 10, fallback_spacing: int = 150) -> tuple[int, int]:
    txt = str(callout or "").strip()
    m_dia = re.search(r"(\d+)\s*mm", txt, re.IGNORECASE)
    m_sp = re.search(r"@\s*(\d+)\s*mm", txt, re.IGNORECASE)
    dia = int(m_dia.group(1)) if m_dia else fallback_dia
    sp = int(m_sp.group(1)) if m_sp else fallback_spacing
    return dia, max(25, sp)


def _beta1(fc_mpa: float) -> float:
    if fc_mpa <= 28.0:
        return 0.85
    return max(0.65, 0.85 - 0.05 * ((fc_mpa - 28.0) / 7.0))


def _common_solver_limitations(project: ProjectState) -> list[CalcTraceLimitation]:
    ad = project.analysis_design
    if ad is None:
        return []
    status = ad.solver_stability_status or "STABLE"
    out: list[CalcTraceLimitation] = []
    if status != "STABLE":
        diag = ad.solver_diagnostics or {}
        reg_count = diag.get("regularized_dofs", diag.get("stabilized_dofs", 0))
        out.append(
            CalcTraceLimitation(
                severity="warning",
                code="SOLVER_STABILITY_NOTICE",
                title=f"Global Solver Stability State: {status}",
                detail=(
                    f"The 3D DSM stiffness solver reported status '{status}' "
                    f"(regularized DOFs: {reg_count}). Review model boundary supports, "
                    "member end releases, and stiffness diagnostics before relying on member forces."
                ),
            )
        )
    return out


def _trace_beam(project: ProjectState, element_id: str) -> MemberCalculationTrace:
    ad = project.analysis_design
    assert ad is not None
    mid = _parse_int_id(element_id, prefix="M")
    beam: BeamDesignResult | None = None
    for b in ad.beam_designs:
        if (mid is not None and b.member_id == mid) or str(b.member_id) == str(element_id).strip():
            beam = b
            break
    if beam is None:
        raise KeyError(f"Beam '{element_id}' not found in analysis design results.")

    mat = project.member_sizing.material
    dp = ad.params
    fc = mat.fc_mpa
    fy = mat.fy_main_mpa
    fyt = mat.fy_tie_mpa
    b_mm = beam.width_mm
    h_mm = beam.depth_mm
    cover_mm = dp.clear_cover_beam_mm
    ds, s_sup = _parse_stirrup_callout(beam.stirrups_support, dp.stirrup_tie_dia_mm, 100)
    _, s_mid = _parse_stirrup_callout(beam.stirrups_midspan, dp.stirrup_tie_dia_mm, 150)

    def _zone_spec(callout: str, spec: BarCalloutSpec | None) -> BarCalloutSpec:
        if spec is not None:
            return spec
        grps = parse_bar_groups(callout, fallback_count=2, fallback_dia=dp.main_bar_dia_beam_mm)
        rows, s_clr, s_min, _ = layout_beam_bar_rows(grps, b_mm, cover_mm, float(ds))
        from .bar_callouts import build_bar_callout_spec

        return build_bar_callout_spec(
            grps, clear_spacing_mm=s_clr, min_clear_spacing_mm=s_min, layers=[len(r) for r in rows]
        )

    spec_ts = _zone_spec(beam.bars_top_start, beam.bars_top_start_spec)
    spec_bm = _zone_spec(beam.bars_bot_mid, beam.bars_bot_mid_spec)
    spec_te = _zone_spec(beam.bars_top_end, beam.bars_top_end_spec)
    max_db = max(spec_ts.max_dia_mm, spec_bm.max_dia_mm, spec_te.max_dia_mm)
    min_db = min(spec_ts.min_dia_mm, spec_bm.min_dia_mm, spec_te.min_dia_mm)
    d_eff = max(50.0, h_mm - cover_mm - ds - 0.5 * max_db)

    steps: list[CalcTraceStep] = []
    zone_defs = [
        ("Negative Flexure (Top Start)", beam.mu_neg_start_knm, beam.as_req_top_start_mm2, spec_ts),
        ("Positive Flexure (Bottom Midspan)", beam.mu_pos_mid_knm, beam.as_req_bot_mid_mm2, spec_bm),
        ("Negative Flexure (Top End)", beam.mu_neg_end_knm, beam.as_req_top_end_mm2, spec_te),
    ]
    for z_name, mu_knm, as_req, sp in zone_defs:
        as_prov = max(sp.total_area_mm2, 1e-6)
        a_mm = (as_prov * fy) / max(0.85 * fc * b_mm, 1e-6)
        phi_mn = 0.90 * as_prov * fy * max(d_eff - 0.5 * a_mm, 5.0) / 1e6
        dcr_z = abs(mu_knm) / max(phi_mn, 1e-6)
        steps.append(
            CalcTraceStep(
                check_name=z_name,
                code_clause="NSCP 2015 Sec. 409.5.2 / 422.2",
                equation="phi*Mn = 0.90 * As_prov * fy * (d - a/2); a = As_prov*fy / (0.85*f'c*b)",
                intermediate=(
                    f"Callout={sp.callout}, As_req={as_req:.0f} mm^2, As_prov={as_prov:.0f} mm^2, "
                    f"a={a_mm:.1f} mm, d={d_eff:.1f} mm"
                ),
                demand=f"{abs(mu_knm):.2f} kN·m",
                capacity=f"{phi_mn:.2f} kN·m",
                ratio=f"{dcr_z:.3f}",
                status="PASS" if dcr_z <= 1.0 else "FAIL",
            )
        )

    # Clear spacing & multi-layer layout verification
    worst_spec = min(
        (spec_ts, spec_bm, spec_te),
        key=lambda sp: sp.clear_spacing_mm - sp.min_clear_spacing_mm,
    )
    spacing_ok = all(
        (sp.clear_spacing_mm >= sp.min_clear_spacing_mm - 1e-6 or sp.total_bars <= 1)
        and (len(sp.layers) <= 2)
        for sp in (spec_ts, spec_bm, spec_te)
    )
    steps.append(
        CalcTraceStep(
            check_name="Longitudinal Bar Clear Spacing & Layering",
            code_clause="NSCP 2015 Sec. 425.2.1 / 425.2.2",
            equation="s_clear >= max(25 mm, d_b, 4/3 * d_agg); layers <= 2",
            intermediate=(
                f"Top-S layers={spec_ts.layers or [spec_ts.total_bars]}, "
                f"Bot-M layers={spec_bm.layers or [spec_bm.total_bars]}, "
                f"Top-E layers={spec_te.layers or [spec_te.total_bars]}; "
                f"Bar floor={dp.main_bar_dia_beam_mm}mm"
            ),
            demand=f"s_min={worst_spec.min_clear_spacing_mm:.1f} mm",
            capacity=f"s_clr={worst_spec.clear_spacing_mm:.1f} mm",
            ratio=f"{(worst_spec.min_clear_spacing_mm / max(worst_spec.clear_spacing_mm, 0.1)):.2f}",
            status="PASS" if spacing_ok else "FAIL",
        )
    )

    # Shear capacity check
    av_mm2 = 2.0 * bar_area_mm2(ds)
    vc_kn = 0.17 * math.sqrt(fc) * b_mm * d_eff / 1000.0
    vs_kn = (av_mm2 * fyt * d_eff / s_sup) / 1000.0
    vs_max_kn = 0.66 * math.sqrt(fc) * b_mm * d_eff / 1000.0
    phi_vn_kn = 0.75 * (vc_kn + min(vs_kn, vs_max_kn))
    steps.append(
        CalcTraceStep(
            check_name="Transverse Shear & Stirrup Confinement",
            code_clause="NSCP 2015 Sec. 422.5 / 418.6.4",
            equation="phi*Vn = 0.75 * (0.17*sqrt(f'c)*b*d + Av*fyt*d/s), Vs <= 0.66*sqrt(f'c)*b*d",
            intermediate=(
                f"Support={beam.stirrups_support}, Midspan={beam.stirrups_midspan}; "
                f"Av={av_mm2:.1f} mm^2, Vc={vc_kn:.1f} kN, Vs={vs_kn:.1f} kN (max {vs_max_kn:.1f} kN)"
            ),
            demand=f"{beam.vu_max_kn:.2f} kN",
            capacity=f"{phi_vn_kn:.2f} kN",
            ratio=f"{beam.shear_dcr:.3f}",
            status="PASS" if beam.shear_dcr <= 1.0 else "FAIL",
        )
    )

    # Minimum reinforcement & deflection screening
    as_min = max(0.25 * math.sqrt(fc) / fy, 1.4 / fy) * b_mm * d_eff
    min_as_prov = min(spec_ts.total_area_mm2, spec_bm.total_area_mm2, spec_te.total_area_mm2)
    l_over_h = (beam.length_m * 1000.0) / max(h_mm, 1.0)
    steps.append(
        CalcTraceStep(
            check_name="Minimum Flexural Steel & Span/Depth Screening",
            code_clause="NSCP 2015 Sec. 409.6.1.2 / Table 409.3.1.1",
            equation="As_min = max(0.25*sqrt(f'c)/fy, 1.4/fy)*b*d; L/h screened vs continuous/cantilever limit",
            intermediate=f"L={beam.length_m:.2f} m, h={h_mm:.0f} mm (L/h={l_over_h:.1f})",
            demand=f"As_min={as_min:.0f} mm^2",
            capacity=f"As_prov={min_as_prov:.0f} mm^2",
            ratio=f"{(as_min / max(min_as_prov, 1.0)):.2f}",
            status="PASS" if min_as_prov >= as_min - 1e-6 else "FAIL",
        )
    )

    limitations = _common_solver_limitations(project) + [
        CalcTraceLimitation(
            severity="warning",
            code="BEAM_ANCHORAGE_CUTOFF",
            title="Bar Anchorage, Hooks & Cut-Off Locations",
            detail=(
                "Section capacity assumes tension development length (ld per NSCP Sec. 425.4) "
                "and standard 90-deg hooks into exterior columns are detailed on CAD drawings."
            ),
        ),
        CalcTraceLimitation(
            severity="info",
            code="BEAM_TORSION",
            title="Equilibrium / Compatibility Torsion",
            detail=(
                "Routine beam design checks flexure (Mu) and shear (Vu) envelopes; spandrel "
                "or heavily eccentric edge beams carrying significant equilibrium torsion require "
                "dedicated closed-stirrup + longitudinal torsional reinforcement check per NSCP Sec. 422.7."
            ),
        ),
        CalcTraceLimitation(
            severity="info",
            code="BEAM_LONG_TERM_DEFLECTION",
            title="Cracked Long-Term Deflection",
            detail=(
                "Serviceability is screened via NSCP Table 409.3.1.1 minimum depth (L/h) rather "
                "than explicit Branson Ie + creep/shrinkage deflection integration."
            ),
        ),
    ]

    return MemberCalculationTrace(
        project_id=project.project_info.project_id,
        element_type="beam",
        element_id=f"M{beam.member_id}",
        title=f"RC Beam M{beam.member_id} ({beam.section_id})",
        subtitle=f"{beam.floor_level} · {b_mm:.0f} x {h_mm:.0f} mm · Span {beam.length_m:.2f} m",
        design_code=project.project_info.design_code,
        governing_combo=beam.governing_combo,
        governing_dcr=beam.governing_dcr,
        status=beam.status,
        solver_stability_status=ad.solver_stability_status or "STABLE",
        analysis_source=ad.source,
        engineer_approved=ad.engineer_approved,
        summary_callouts=[
            CalcTraceInput(label="Top Start", value=beam.bars_top_start),
            CalcTraceInput(label="Bottom Mid", value=beam.bars_bot_mid),
            CalcTraceInput(label="Top End", value=beam.bars_top_end),
            CalcTraceInput(label="Stirrups (Supp / Mid)", value=f"{beam.stirrups_support} | {beam.stirrups_midspan}"),
        ],
        inputs=[
            CalcTraceInput(label="Section (b x h)", value=f"{b_mm:.0f} x {h_mm:.0f}", unit="mm", source="Member Sizing"),
            CalcTraceInput(label="Clear Cover / Eff. Depth d", value=f"{cover_mm:.0f} / {d_eff:.1f}", unit="mm", source="NSCP 420.6.1"),
            CalcTraceInput(label="Concrete Strength f'c", value=f"{fc:.1f}", unit="MPa", source="Material"),
            CalcTraceInput(label="Rebar Yield fy / fyt", value=f"{fy:.0f} / {fyt:.0f}", unit="MPa", source="Material"),
            CalcTraceInput(label="Beta1", value=f"{_beta1(fc):.3f}", unit="", source="NSCP 422.2.2.4"),
            CalcTraceInput(label="Min Bar Floor", value=f"{dp.main_bar_dia_beam_mm}", unit="mm", source="Design Params"),
            CalcTraceInput(label="Bar Diameter Range", value=f"{min_db} - {max_db}", unit="mm", source="Selected Rebar"),
        ],
        steps=steps,
        limitations=limitations,
        notes=list(beam.notes),
    )


def _trace_column(project: ProjectState, element_id: str) -> MemberCalculationTrace:
    ad = project.analysis_design
    assert ad is not None
    mid = _parse_int_id(element_id, prefix="M")
    col: ColumnDesignResult | None = None
    for c in ad.column_designs:
        if (mid is not None and c.member_id == mid) or str(c.member_id) == str(element_id).strip():
            col = c
            break
    if col is None:
        raise KeyError(f"Column '{element_id}' not found in analysis design results.")

    mat = project.member_sizing.material
    dp = ad.params
    fc = mat.fc_mpa
    fy = mat.fy_main_mpa
    fyt = mat.fy_tie_mpa
    b_mm = col.width_mm
    h_mm = col.depth_mm
    ag = b_mm * h_mm
    ds, s_conf = _parse_stirrup_callout(col.ties_confined, dp.stirrup_tie_dia_mm, 100)

    spec = col.main_bars_spec
    if spec is None:
        grps = parse_bar_groups(col.main_bars, fallback_count=4, fallback_dia=dp.main_bar_dia_col_mm)
        _, _, _, _, s_clr, s_min, _ = layout_column_perimeter_bars(
            grps, b_mm, h_mm, clear_cover_mm=dp.clear_cover_column_mm, tie_dia_mm=float(ds)
        )
        from .bar_callouts import build_bar_callout_spec

        spec = build_bar_callout_spec(grps, clear_spacing_mm=s_clr, min_clear_spacing_mm=s_min)

    ast_mm2 = spec.total_area_mm2
    steps: list[CalcTraceStep] = [
        CalcTraceStep(
            check_name="Longitudinal Reinforcement Ratio",
            code_clause="NSCP 2015 Sec. 410.6.1.1 / 418.7.4.1",
            equation="0.01 <= rho_g = Ast / (b*h) <= 0.06 (SMRF cap)",
            intermediate=(
                f"Callout={spec.callout}, Ast={ast_mm2:.0f} mm^2, Ag={ag:.0f} mm^2, "
                f"Bar floor={dp.main_bar_dia_col_mm}mm"
            ),
            demand="1.00% <= rho <= 6.00%",
            capacity=f"{col.rho_provided * 100:.2f}%",
            ratio=f"{(col.rho_provided / 0.06):.2f}",
            status="PASS" if (0.01 - 1e-4 <= col.rho_provided <= 0.06 + 1e-4) else "FAIL",
        ),
        CalcTraceStep(
            check_name="Biaxial P-M-M Interaction (Bresler)",
            code_clause="NSCP 2015 Sec. 422.4 / 410.5",
            equation="1/Pn_xy vs 1/Pn_x + 1/Pn_y - 1/Po & contour DCR <= 1.00",
            intermediate=(
                f"Pu_max={col.pu_max_kn:.1f} kN, Pu_min={col.pu_min_kn:.1f} kN, "
                f"Mux={col.mux_max_knm:.1f} kN·m, Muy={col.muy_max_knm:.1f} kN·m"
            ),
            demand=f"Combo {col.governing_combo}",
            capacity="DCR <= 1.000",
            ratio=f"{col.pm_dcr:.3f}",
            status="PASS" if col.pm_dcr <= 1.0 else "FAIL",
        ),
    ]

    # Shear & confinement check
    min_dim = min(b_mm, h_mm)
    d_eff = max(50.0, min_dim - dp.clear_cover_column_mm - ds - 0.5 * spec.max_dia_mm)
    nu_n = col.pu_min_kn * 1000.0
    axial_mod = (1.0 + nu_n / (14.0 * ag)) if nu_n >= 0.0 else max(0.0, 1.0 + nu_n / (3.5 * ag))
    vc_kn = 0.17 * axial_mod * math.sqrt(fc) * min_dim * d_eff / 1000.0
    av_mm2 = 2.0 * bar_area_mm2(ds)
    vs_kn = (av_mm2 * fyt * d_eff / s_conf) / 1000.0
    vs_max_kn = 0.66 * math.sqrt(fc) * min_dim * d_eff / 1000.0
    phi_vn_kn = 0.75 * (vc_kn + min(vs_kn, vs_max_kn))
    steps.append(
        CalcTraceStep(
            check_name="Transverse Shear & SMRF Confinement Ties",
            code_clause="NSCP 2015 Sec. 422.5.6 / 418.7.5",
            equation="phi*Vn = 0.75 * (Vc + Vs); s_conf <= min(h/4, 6*db_min, 100 mm)",
            intermediate=(
                f"Confined={col.ties_confined}, Mid={col.ties_mid}; "
                f"axial_mod={axial_mod:.2f}, Vc={vc_kn:.1f} kN, Vs={vs_kn:.1f} kN"
            ),
            demand=f"{col.vu_max_kn:.2f} kN",
            capacity=f"{phi_vn_kn:.2f} kN",
            ratio=f"{col.shear_dcr:.3f}",
            status="PASS" if col.shear_dcr <= 1.0 else "FAIL",
        )
    )

    spacing_ok = spec.clear_spacing_mm >= spec.min_clear_spacing_mm - 1e-6 or spec.total_bars <= 4
    steps.append(
        CalcTraceStep(
            check_name="Perimeter Bar Clear Spacing",
            code_clause="NSCP 2015 Sec. 425.2.3",
            equation="s_clear >= max(40 mm, 1.5*d_b, 4/3*d_agg)",
            intermediate=f"Total bars={spec.total_bars}, Mixed={spec.is_mixed}",
            demand=f"s_min={spec.min_clear_spacing_mm:.1f} mm",
            capacity=f"s_clr={spec.clear_spacing_mm:.1f} mm",
            ratio=f"{(spec.min_clear_spacing_mm / max(spec.clear_spacing_mm, 0.1)):.2f}",
            status="PASS" if spacing_ok else "FAIL",
        )
    )

    # Matching SMRF joint check if any
    member_obj = next((m for m in project.structural_model.members if m.member_id == col.member_id), None)
    if member_obj and ad.smrf_joint_checks:
        end_nodes = {member_obj.start_node, member_obj.end_node}
        joint = next((j for j in ad.smrf_joint_checks if j.joint_node_id in end_nodes), None)
        if joint is not None:
            steps.append(
                CalcTraceStep(
                    check_name=f"SMRF Strong-Column Weak-Beam & Joint Shear (Node N{joint.joint_node_id})",
                    code_clause="NSCP 2015 Sec. 418.7.3 / 418.8.4",
                    equation="sum(Mnc) >= 1.2 * sum(Mnb) and Vj <= phi * Vn_joint",
                    intermediate=(
                        f"sum(Mnc)={joint.sum_mnc_knm:.1f} kN·m, sum(Mnb)={joint.sum_mnb_knm:.1f} kN·m, "
                        f"Vj={joint.joint_shear_vu_kn:.1f} / phi*Vn={joint.joint_shear_phi_vn_kn:.1f} kN"
                    ),
                    demand=f"SCWB >= 1.20; Joint DCR={joint.joint_shear_dcr:.2f}",
                    capacity=f"SCWB={joint.scwb_ratio:.2f}",
                    ratio=f"{joint.joint_shear_dcr:.3f}",
                    status="PASS" if (joint.scwb_status == "PASS" and joint.joint_shear_status == "PASS") else "FAIL",
                )
            )

    limitations = _common_solver_limitations(project) + [
        CalcTraceLimitation(
            severity="warning",
            code="COL_PM_APPROXIMATION",
            title="Piecewise 4-Point P-M Envelope & Bresler Biaxial Approximation",
            detail=(
                "Column capacity is evaluated using a tied-column 4-point P-M interaction envelope "
                "paired with Bresler's biaxial contour equation rather than an exact strain-compatibility "
                "2D rebar-fiber cross-section integration."
            ),
        ),
        CalcTraceLimitation(
            severity="info",
            code="COL_SLENDERNESS_MAG",
            title="Individual Member Slenderness Magnification",
            detail=(
                "Global second-order P-Delta effects are captured in the 3D frame analysis when enabled; "
                "non-sway single-curvature member magnification delta_ns (k*lu/r) should be verified "
                "separately for unusually slender columns."
            ),
        ),
        CalcTraceLimitation(
            severity="info",
            code="COL_LAP_SPLICE",
            title="Seismic Lap-Splice & Transverse Hoop Detailing",
            detail=(
                "Column longitudinal lap splices must be placed within the center half of story height "
                "with closely spaced transverse hoops per NSCP 2015 Sec. 418.7.4.3."
            ),
        ),
    ]

    return MemberCalculationTrace(
        project_id=project.project_info.project_id,
        element_type="column",
        element_id=f"M{col.member_id}",
        title=f"RC Column M{col.member_id} ({col.section_id})",
        subtitle=f"{col.floor_level} · {b_mm:.0f} x {h_mm:.0f} mm · Height {col.length_m:.2f} m",
        design_code=project.project_info.design_code,
        governing_combo=col.governing_combo,
        governing_dcr=col.governing_dcr,
        status=col.status,
        solver_stability_status=ad.solver_stability_status or "STABLE",
        analysis_source=ad.source,
        engineer_approved=ad.engineer_approved,
        summary_callouts=[
            CalcTraceInput(label="Main Bars", value=col.main_bars),
            CalcTraceInput(label="Steel Ratio rho_g", value=f"{col.rho_provided * 100:.2f}%"),
            CalcTraceInput(label="Confined Ties", value=col.ties_confined),
            CalcTraceInput(label="Midheight Ties", value=col.ties_mid),
        ],
        inputs=[
            CalcTraceInput(label="Section (b x h)", value=f"{b_mm:.0f} x {h_mm:.0f}", unit="mm", source="Member Sizing"),
            CalcTraceInput(label="Clear Cover / Confined d", value=f"{dp.clear_cover_column_mm:.0f} / {d_eff:.1f}", unit="mm", source="NSCP 420.6.1"),
            CalcTraceInput(label="Concrete Strength f'c", value=f"{fc:.1f}", unit="MPa", source="Material"),
            CalcTraceInput(label="Rebar Yield fy / fyt", value=f"{fy:.0f} / {fyt:.0f}", unit="MPa", source="Material"),
            CalcTraceInput(label="Min Column Bar Floor", value=f"{dp.main_bar_dia_col_mm}", unit="mm", source="Design Params"),
            CalcTraceInput(label="Bar Diameter Range", value=f"{spec.min_dia_mm} - {spec.max_dia_mm}", unit="mm", source="Selected Rebar"),
        ],
        steps=steps,
        limitations=limitations,
        notes=list(col.notes),
    )


def _trace_footing(project: ProjectState, element_id: str) -> MemberCalculationTrace:
    ad = project.analysis_design
    assert ad is not None
    nid = _parse_int_id(element_id, prefix="N")
    ftg: FootingDesignResult | None = None
    for f in ad.footing_designs:
        if (
            (nid is not None and f.node_id == nid)
            or f.footing_tag.lower() == str(element_id).strip().lower()
            or str(f.node_id) == str(element_id).strip()
        ):
            ftg = f
            break
    if ftg is None:
        raise KeyError(f"Footing '{element_id}' not found in analysis design results.")

    mat = project.member_sizing.material
    dp = ad.params
    fc = mat.fc_mpa
    fy = mat.fy_main_mpa
    qa, df_m, gamma_s = resolve_effective_soil_params(project)
    q_net, overburden, qa_eff = compute_net_bearing_kpa(project, ftg.thickness_mm, dp)
    d_mm = max(100.0, ftg.thickness_mm - dp.clear_cover_footing_mm - dp.main_bar_dia_beam_mm)

    steps = [
        CalcTraceStep(
            check_name="Gross / Net Soil Bearing Pressure",
            code_clause="NSCP 2015 Sec. 305.4",
            equation="q_actual = P_serv / (B*L) + overburden <= q_allow (DCR = (P_serv/A)/q_net)",
            intermediate=(
                f"P_serv={ftg.p_service_kn:.1f} kN, Area={ftg.b_m * ftg.l_m:.2f} m^2, "
                f"Overburden={overburden:.1f} kPa, q_net={q_net:.1f} kPa, Df={df_m:.2f} m"
            ),
            demand=f"{ftg.q_actual_kpa:.1f} kPa",
            capacity=f"{qa_eff:.1f} kPa",
            ratio=f"{ftg.bearing_dcr:.3f}",
            status="PASS" if ftg.bearing_dcr <= 1.0 else "FAIL",
        ),
        CalcTraceStep(
            check_name="One-Way (Beam) Shear at Distance d",
            code_clause="NSCP 2015 Sec. 422.5 / 413.2.7",
            equation="phi*Vc = 0.75 * 0.17 * sqrt(f'c) * b_w * d",
            intermediate=f"Pu={ftg.pu_kn:.1f} kN, thickness t={ftg.thickness_mm:.0f} mm, d={d_mm:.0f} mm",
            demand=f"DCR_1w * phi*Vc",
            capacity="DCR <= 1.000",
            ratio=f"{ftg.one_way_shear_dcr:.3f}",
            status="PASS" if ftg.one_way_shear_dcr <= 1.0 else "FAIL",
        ),
        CalcTraceStep(
            check_name="Two-Way (Punching) Shear at d/2 Perimeter",
            code_clause="NSCP 2015 Sec. 422.6.5",
            equation="phi*Vc = 0.75 * 0.33 * sqrt(f'c) * b_o * d",
            intermediate=f"Footing {ftg.b_m:.2f} x {ftg.l_m:.2f} m, d={d_mm:.0f} mm",
            demand="Vu_punch",
            capacity="DCR <= 1.000",
            ratio=f"{ftg.punching_shear_dcr:.3f}",
            status="PASS" if ftg.punching_shear_dcr <= 1.0 else "FAIL",
        ),
        CalcTraceStep(
            check_name="Flexural Bottom Mat Reinforcement (X & Z)",
            code_clause="NSCP 2015 Sec. 413.2.7 / 407.6.1",
            equation="As >= max(As_flex, 0.0018 * b * t)",
            intermediate=f"As_min/m = {0.0018 * 1000.0 * ftg.thickness_mm:.0f} mm^2/m",
            demand="Mu at column face",
            capacity=f"X: {ftg.bottom_bars_x} | Z: {ftg.bottom_bars_z}",
            ratio="INFO",
            status="INFO",
        ),
    ]

    limitations = _common_solver_limitations(project) + [
        CalcTraceLimitation(
            severity="warning",
            code="FTG_BIAXIAL_UPLIFT",
            title="Concentric Bearing Assumption (Uplift & Biaxial Eccentricity)",
            detail=(
                "Isolated footing sizing uses concentric vertical support reaction P_serv. Footings "
                "with large overturning moments (e = M/P > B/6) or net uplift require biaxial "
                "partial-contact bearing and top-mat tension checks."
            ),
        ),
        CalcTraceLimitation(
            severity="info",
            code="FTG_DOWELS_DEVELOPMENT",
            title="Column Dowel Bearing & Hook Development",
            detail=(
                "Verify column longitudinal bar compression development length and standard 90-deg "
                "hooks fit inside d = t - 75mm - db per NSCP 2015 Sec. 416.3."
            ),
        ),
        CalcTraceLimitation(
            severity="info",
            code="FTG_SETTLEMENT",
            title="Consolidation & Differential Settlement",
            detail=(
                "Bearing checks verify allowable stress q_a only; compressible cohesive or liquefiable "
                "strata require geotechnical settlement and liquefaction assessment."
            ),
        ),
    ]

    return MemberCalculationTrace(
        project_id=project.project_info.project_id,
        element_type="footing",
        element_id=f"N{ftg.node_id}",
        title=f"Isolated Footing {ftg.footing_tag} (Node N{ftg.node_id})",
        subtitle=(
            f"{ftg.grid_ref or 'Support'} · {ftg.b_m:.2f} x {ftg.l_m:.2f} m x "
            f"{ftg.thickness_mm:.0f} mm · Elev {ftg.base_elevation_m:.2f} m"
        ),
        design_code=project.project_info.design_code,
        governing_combo="ASD Bearing / LRFD Shear",
        governing_dcr=ftg.governing_dcr,
        status=ftg.status,
        solver_stability_status=ad.solver_stability_status or "STABLE",
        analysis_source=ad.source,
        engineer_approved=ad.engineer_approved,
        summary_callouts=[
            CalcTraceInput(label="Dimensions (B x L x t)", value=f"{ftg.b_m:.2f} x {ftg.l_m:.2f} m x {ftg.thickness_mm:.0f} mm"),
            CalcTraceInput(label="Bottom Bars X", value=ftg.bottom_bars_x),
            CalcTraceInput(label="Bottom Bars Z", value=ftg.bottom_bars_z),
            CalcTraceInput(label="Soil qa / Embedment Df", value=f"{qa:.0f} kPa / {df_m:.2f} m"),
        ],
        inputs=[
            CalcTraceInput(label="Allowable Bearing qa", value=f"{qa:.1f}", unit="kPa", source="Soil Params"),
            CalcTraceInput(label="Soil Unit Weight gamma_s", value=f"{gamma_s:.1f}", unit="kN/m^3", source="Soil Params"),
            CalcTraceInput(label="Embedment Depth Df", value=f"{df_m:.2f}", unit="m", source="Soil Params"),
            CalcTraceInput(label="Water Table Depth Dw", value=str(project.soil_investigation.water_table_depth_m if project.soil_investigation.water_table_depth_m is not None else "None / Dry"), unit="m", source="Soil Investigation"),
            CalcTraceInput(label="Concrete / Steel (f'c / fy)", value=f"{fc:.1f} / {fy:.0f}", unit="MPa", source="Material"),
            CalcTraceInput(label="Clear Cover / Eff. Depth d", value=f"{dp.clear_cover_footing_mm:.0f} / {d_mm:.0f}", unit="mm", source="NSCP 420.6.1"),
        ],
        steps=steps,
        limitations=limitations,
        notes=[],
    )


def _trace_slab(project: ProjectState, element_id: str) -> MemberCalculationTrace:
    ad = project.analysis_design
    assert ad is not None
    raw = str(element_id or "").strip()
    slab: SlabDesignSchedule | None = None
    if "::" in raw:
        lvl, pid = [p.strip() for p in raw.split("::", 1)]
        slab = next(
            (s for s in ad.slab_designs if s.floor_level.lower() == lvl.lower() and s.panel_id.lower() == pid.lower()),
            None,
        )
    if slab is None:
        slab = next((s for s in ad.slab_designs if s.panel_id.lower() == raw.lower()), None)
    if slab is None:
        raise KeyError(f"Slab panel '{element_id}' not found in analysis design results.")

    mat = project.member_sizing.material
    fc = mat.fc_mpa
    fy = mat.fy_main_mpa
    gamma_c = mat.density_kn_m3
    lx = max(0.5, min(slab.lx_m, slab.ly_m))
    ly = max(lx, max(slab.lx_m, slab.ly_m))
    m_ratio = lx / max(ly, 1e-6)
    fl = next((f for f in project.load_generation.floor_loads if f.floor_level == slab.floor_level), None)
    sdl = (fl.sdl_finish_kpa + fl.sdl_ceiling_mep_kpa + fl.sdl_partitions_kpa) if fl else 2.2
    ll = fl.live_load_kpa if fl else 2.4
    sw = gamma_c * (slab.thickness_mm / 1000.0)
    wu = 1.2 * (sw + sdl) + 1.6 * ll
    is_two_way = m_ratio >= 0.50
    t_min_mm = (
        max(100.0, (2.0 * (lx + ly) * 1000.0) / 180.0)
        if is_two_way
        else max(100.0, (lx * 1000.0) / 24.0)
    )

    steps = [
        CalcTraceStep(
            check_name="Slab Behavior & Minimum Thickness",
            code_clause="NSCP 2015 Sec. 408.3.1 / Table 407.3.1.1",
            equation="Two-way (m = Lx/Ly >= 0.5): t_min = max(100, 2*(Lx+Ly)/180); One-way: Lx/24",
            intermediate=f"Lx={lx:.2f} m, Ly={ly:.2f} m, m=Lx/Ly={m_ratio:.2f} ({'Two-Way' if is_two_way else 'One-Way'})",
            demand=f"t_min = {t_min_mm:.0f} mm",
            capacity=f"t_prov = {slab.thickness_mm:.0f} mm",
            ratio=f"{(t_min_mm / max(slab.thickness_mm, 1.0)):.2f}",
            status="PASS" if slab.thickness_mm >= t_min_mm - 1.0 else "FAIL",
        ),
        CalcTraceStep(
            check_name="Short-Span Flexural Reinforcement",
            code_clause="NSCP 2015 Sec. 408.6 / ACI Coefficient Method",
            equation="Mu = C * wu * Lx^2; rho_min = 0.0018",
            intermediate=f"wu = 1.2*({sw:.2f}+{sdl:.2f}) + 1.6*{ll:.2f} = {wu:.2f} kPa",
            demand="Short Cont(-) / Disc(-) / Pos(+)",
            capacity=f"{slab.short_span_cont_neg} / {slab.short_span_disc_neg} / {slab.short_span_pos}",
            ratio="INFO",
            status=slab.status,
        ),
        CalcTraceStep(
            check_name="Long-Span & Shrinkage/Temperature Steel",
            code_clause="NSCP 2015 Sec. 424.4.3 / 408.6",
            equation="As >= max(As_flex_long, 0.0018 * 1000 * t)",
            intermediate=f"As_min/m = {0.0018 * 1000.0 * slab.thickness_mm:.0f} mm^2/m, max spacing = min(3t, 300) mm",
            demand="Long Neg(-) / Long Pos(+)",
            capacity=f"{slab.long_span_neg} / {slab.long_span_pos}",
            ratio="INFO",
            status=slab.status,
        ),
    ]

    limitations = _common_solver_limitations(project) + [
        CalcTraceLimitation(
            severity="warning",
            code="SLAB_OPENINGS_POINT_LOADS",
            title="Uniform Load & Regular Edge-Supported Panel Assumption",
            detail=(
                "Coefficient Method slab schedules assume uniformly distributed gravity loads on "
                "beam-supported rectangular panels without major stair/shaft openings or heavy "
                "concentrated line/point loads (e.g., masonry partitions or equipment)."
            ),
        ),
        CalcTraceLimitation(
            severity="info",
            code="SLAB_LONG_TERM_DEFLECTION",
            title="Deflection Screened by Minimum Thickness",
            detail=(
                "Long-term creep and shrinkage deflections (lambda_delta * Delta_sus) are not "
                "explicitly integrated when thickness meets NSCP minimum thickness thresholds."
            ),
        ),
    ]

    return MemberCalculationTrace(
        project_id=project.project_info.project_id,
        element_type="slab",
        element_id=f"{slab.floor_level}::{slab.panel_id}",
        title=f"RC Slab Panel {slab.panel_id} ({slab.floor_level})",
        subtitle=f"{lx:.2f} x {ly:.2f} m · Thickness t = {slab.thickness_mm:.0f} mm",
        design_code=project.project_info.design_code,
        governing_combo="1.2D + 1.6L",
        governing_dcr=round(t_min_mm / max(slab.thickness_mm, 1.0), 3),
        status=slab.status,
        solver_stability_status=ad.solver_stability_status or "STABLE",
        analysis_source=ad.source,
        engineer_approved=ad.engineer_approved,
        summary_callouts=[
            CalcTraceInput(label="Short Cont (-)", value=slab.short_span_cont_neg),
            CalcTraceInput(label="Short Disc (-)", value=slab.short_span_disc_neg),
            CalcTraceInput(label="Short Pos (+)", value=slab.short_span_pos),
            CalcTraceInput(label="Long Neg / Pos", value=f"{slab.long_span_neg} / {slab.long_span_pos}"),
        ],
        inputs=[
            CalcTraceInput(label="Clear Panel Spans (Lx x Ly)", value=f"{lx:.2f} x {ly:.2f}", unit="m", source="Structural Model"),
            CalcTraceInput(label="Slab Thickness t", value=f"{slab.thickness_mm:.0f}", unit="mm", source="Member Sizing"),
            CalcTraceInput(label="Factored Gravity wu", value=f"{wu:.2f}", unit="kPa", source="Load Generation"),
            CalcTraceInput(label="Concrete / Steel (f'c / fy)", value=f"{fc:.1f} / {fy:.0f}", unit="MPa", source="Material"),
        ],
        steps=steps,
        limitations=limitations,
        notes=[],
    )


def _trace_retaining_wall(project: ProjectState, element_id: str) -> MemberCalculationTrace:
    ad = project.analysis_design
    assert ad is not None
    rw: RetainingWallDesign | None = next(
        (r for r in ad.retaining_wall_designs if r.wall_id.lower() == str(element_id).strip().lower()),
        None,
    )
    if rw is None:
        raise KeyError(f"Retaining wall '{element_id}' not found in analysis design results.")

    rwi: RetainingWallInput | None = next(
        (w for w in ad.retaining_wall_inputs if w.wall_id.lower() == rw.wall_id.lower()),
        None,
    )
    mat = project.member_sizing.material
    zone = project.load_generation.seismic.zone if project.load_generation else 4
    z_factor = 0.40 if zone == 4 else 0.20
    kh = 0.5 * z_factor

    if rwi is not None:
        qa_resolved = resolve_wall_allowable_bearing_kpa(project, rwi, ad.params)
        _, checks = _evaluate_retaining_wall(project, rwi, ad.params)
        qa_source = (
            f"Inherited from Project Soil qa ({qa_resolved:.1f} kPa)"
            if rwi.inherit_project_soil_qa
            else f"Wall-specific override ({qa_resolved:.1f} kPa)"
        )
        stem_mm = rwi.stem_thickness_mm
        base_w = rwi.base_width_m
        toe_w = min(rwi.toe_width_m, max(0.0, base_w - stem_mm / 1000.0))
        heel_w = max(0.0, base_w - toe_w - stem_mm / 1000.0)
        base_mm = rwi.base_thickness_mm
        phi_deg = rwi.friction_angle_deg
        gamma_s = rwi.soil_unit_weight_kn_m3
        surch = rwi.surcharge_kpa
        hw = rwi.water_table_height_m
        restrained = rwi.is_restrained_top
    else:
        qa_resolved = float(ad.params.soil_bearing_qa_kpa)
        checks = {
            "ot_fail": rw.fs_overturning < 1.5,
            "sl_fail": rw.fs_sliding < 1.5,
            "bearing_fail": rw.max_toe_bearing_kpa > qa_resolved,
            "stem_struct_fail": False,
            "base_struct_fail": False,
        }
        qa_source = f"Project Design Params ({qa_resolved:.1f} kPa)"
        stem_mm = max(250.0, round(rw.retained_height_m * 100.0 / 50.0) * 50.0)
        base_w = max(1.2, round(rw.retained_height_m * 0.65, 2))
        toe_w = round(0.28 * base_w, 2)
        heel_w = max(0.0, round(base_w - toe_w - stem_mm / 1000.0, 2))
        base_mm = max(300.0, stem_mm + 50.0)
        phi_deg = project.soil_investigation.friction_angle_deg
        gamma_s = project.soil_investigation.soil_unit_weight_kn_m3
        surch = 10.0
        hw = 0.0
        restrained = True

    steps = [
        CalcTraceStep(
            check_name="Lateral Earth & Mononobe-Okabe Seismic Coefficients",
            code_clause="NSCP 2015 Sec. 209 / Sec. 208",
            equation="Ka = (1-sin(phi))/(1+sin(phi)); K0 = 1-sin(phi); Kae via Mononobe-Okabe (kh = 0.5*Z)",
            intermediate=(
                f"Mode={'Restrained Top (K0)' if restrained else 'Free Cantilever (Ka)'}, "
                f"Ka={rw.ka:.3f}, K0={rw.k0:.3f}, Kae={rw.k_ae_seismic:.3f}, Zone Z={z_factor:.2f} (kh={kh:.2f})"
            ),
            demand=f"p_max={rw.max_lateral_pressure_kpa:.1f} kPa",
            capacity="Envelope Pressure",
            ratio="INFO",
            status="INFO",
        ),
        CalcTraceStep(
            check_name="Overturning Stability About Toe",
            code_clause="NSCP 2015 Sec. 209.4",
            equation="FS_ot = sum(M_resisting_eff) / sum(M_overturning) >= 1.50 (static), >= 1.10 (seismic)",
            intermediate=f"Base B={base_w:.2f} m (Toe={toe_w:.2f} m, Heel={heel_w:.2f} m)",
            demand="FS >= 1.50",
            capacity=f"FS = {rw.fs_overturning:.2f}",
            ratio=f"{(1.50 / max(rw.fs_overturning, 0.01)):.2f}",
            status="FAIL" if checks["ot_fail"] else "PASS",
        ),
        CalcTraceStep(
            check_name="Sliding Stability Along Base",
            code_clause="NSCP 2015 Sec. 209.4",
            equation="FS_sl = (mu*V_eff + 0.5*Pp) / H_thrust >= 1.50 (static), >= 1.10 (seismic)",
            intermediate=f"mu = tan(2*phi/3) = {math.tan(math.radians(2.0 * phi_deg / 3.0)):.3f}; hw={hw:.2f} m",
            demand="FS >= 1.50",
            capacity=f"FS = {rw.fs_sliding:.2f}",
            ratio=f"{(1.50 / max(rw.fs_sliding, 0.01)):.2f}",
            status="FAIL" if checks["sl_fail"] else "PASS",
        ),
        CalcTraceStep(
            check_name="Maximum Toe Soil Bearing Pressure",
            code_clause="NSCP 2015 Sec. 305.4",
            equation="q_toe <= allowable_bearing_kpa",
            intermediate=f"Bearing Limit Source: {qa_source}",
            demand=f"{rw.max_toe_bearing_kpa:.1f} kPa",
            capacity=f"{qa_resolved:.1f} kPa",
            ratio=f"{(rw.max_toe_bearing_kpa / max(qa_resolved, 1.0)):.2f}",
            status="FAIL" if checks["bearing_fail"] else "PASS",
        ),
        CalcTraceStep(
            check_name="RC Stem Flexure, Shear & Bar Selection",
            code_clause="NSCP 2015 Sec. 411 / 422 / ACI 318",
            equation="Vu <= 0.75*0.17*sqrt(f'c)*b*d; As_prov >= As_req (12->16->20->25mm ladder)",
            intermediate=f"Stem t={stem_mm:.0f} mm, Mu={rw.stem_mu_knm_per_m:.1f} kN·m/m, Vu={rw.stem_vu_kn_per_m:.1f} kN/m",
            demand=f"Mu={rw.stem_mu_knm_per_m:.1f} kN·m/m | Vu={rw.stem_vu_kn_per_m:.1f} kN/m",
            capacity=f"Vert: {rw.stem_vertical_bars} | Horiz: {rw.stem_horizontal_bars}",
            ratio="FAIL" if checks["stem_struct_fail"] else "PASS",
            status="FAIL" if checks["stem_struct_fail"] else "PASS",
        ),
        CalcTraceStep(
            check_name="Base Slab (Heel / Toe) Flexure, Shear & Rebar",
            code_clause="NSCP 2015 Sec. 413 / 422",
            equation="As_prov >= max(As_flex, 0.0018*1000*tb); Vu_base <= phi*Vc",
            intermediate=f"Base thickness tb={base_mm:.0f} mm",
            demand="Heel/Toe 1.4D-0.9q & 1.6q_toe",
            capacity=rw.base_heel_toe_bars,
            ratio="FAIL" if checks["base_struct_fail"] else "PASS",
            status="FAIL" if checks["base_struct_fail"] else "PASS",
        ),
    ]

    bearing_dcr = rw.max_toe_bearing_kpa / max(qa_resolved, 1.0)
    gov_dcr = round(max(bearing_dcr, 1.5 / max(rw.fs_overturning, 0.01), 1.5 / max(rw.fs_sliding, 0.01)), 3)

    limitations = _common_solver_limitations(project) + [
        CalcTraceLimitation(
            severity="warning",
            code="RW_GEOMETRY_ASSUMPTIONS",
            title="Vertical Stem, Horizontal Backfill & Wall Friction Assumptions",
            detail=(
                "Rankine/Mononobe-Okabe lateral pressures assume a vertical back face (beta = 0), "
                "horizontal backfill slope (i = 0), and wall-soil interface friction delta = phi/2. "
                "Sloping backfill, stepped walls, or cohesive clay backfill require dedicated geotechnical modeling."
            ),
        ),
        CalcTraceLimitation(
            severity="warning",
            code="RW_GLOBAL_STABILITY",
            title="Deep-Seated Global Slope & Liquefaction Stability Excluded",
            detail=(
                "Wall stability checks cover internal overturning, base sliding, and toe bearing only. "
                "Global circular-slip slope stability (Bishop/Spencer) and seismic liquefaction are "
                "outside this structural check."
            ),
        ),
        CalcTraceLimitation(
            severity="info",
            code="RW_DRAINAGE_PASSIVE",
            title="Subdrain Relief & Passive Key Mobilization",
            detail=(
                "Unless water_table_height_m > 0 is entered, full perforated-pipe gravel subdrainage "
                "is assumed. Passive soil resistance in front of the toe assumes 50% mobilization and "
                "uninterrupted soil cover over the base slab."
            ),
        ),
    ]

    return MemberCalculationTrace(
        project_id=project.project_info.project_id,
        element_type="retaining_wall",
        element_id=rw.wall_id,
        title=f"Retaining Wall {rw.wall_id}",
        subtitle=f"{rw.label} · H={rw.retained_height_m:.2f} m x L={rw.total_length_m:.1f} m",
        design_code=project.project_info.design_code,
        governing_combo="Static Earth + M-O Seismic (kh = 0.5*Z)",
        governing_dcr=gov_dcr,
        status=rw.status,
        solver_stability_status=ad.solver_stability_status or "STABLE",
        analysis_source=ad.source,
        engineer_approved=ad.engineer_approved,
        summary_callouts=[
            CalcTraceInput(label="Stem Vertical Bars", value=rw.stem_vertical_bars),
            CalcTraceInput(label="Stem Horizontal Bars", value=rw.stem_horizontal_bars),
            CalcTraceInput(label="Base Heel/Toe Bars", value=rw.base_heel_toe_bars),
            CalcTraceInput(label="FS OT / Sliding", value=f"{rw.fs_overturning:.2f} / {rw.fs_sliding:.2f}"),
        ],
        inputs=[
            CalcTraceInput(label="Wall Height H / Length L", value=f"{rw.retained_height_m:.2f} / {rw.total_length_m:.1f}", unit="m", source="Wall Input"),
            CalcTraceInput(label="Stem t / Base B x tb", value=f"{stem_mm:.0f}mm / {base_w:.2f}m x {base_mm:.0f}mm", unit="", source="Wall Input"),
            CalcTraceInput(label="Soil phi / gamma_s / q_surch", value=f"{phi_deg:.1f} deg / {gamma_s:.1f} / {surch:.1f}", unit="kPa", source="Wall Input"),
            CalcTraceInput(label="Allowable Bearing qa", value=f"{qa_resolved:.1f}", unit="kPa", source=qa_source),
            CalcTraceInput(label="Concrete / Steel (f'c / fy)", value=f"{mat.fc_mpa:.1f} / {mat.fy_main_mpa:.0f}", unit="MPa", source="Material"),
        ],
        steps=steps,
        limitations=limitations,
        notes=[],
    )


def _trace_roof_truss(project: ProjectState, element_id: str) -> MemberCalculationTrace:
    ad = project.analysis_design
    assert ad is not None
    truss: RoofTrussDesign | None = next(
        (t for t in ad.roof_truss_designs if t.truss_id.lower() == str(element_id).strip().lower()),
        None,
    )
    if truss is None:
        raise KeyError(f"Roof truss '{element_id}' not found in analysis design results.")

    wind_v = project.load_generation.wind.basic_wind_speed_kph if project.load_generation else 250.0
    gov_dcr = round(max(truss.max_chord_dcr, truss.max_web_dcr), 3)

    steps = [
        CalcTraceStep(
            check_name="Top & Bottom Chord Axial Strength / Buckling",
            code_clause="NSCP 2015 Sec. 505 / 506 (AISC 360 Ch. D & E)",
            equation="Pu <= phi*Pn (compression Fcr via KL/r; tension 0.90*Fy*Ag + uplift check)",
            intermediate=f"Top: {truss.top_chord_section} | Bot: {truss.bottom_chord_section}",
            demand="1.2D+1.6Lr & 0.9D+1.0W",
            capacity="DCR <= 1.000",
            ratio=f"{truss.max_chord_dcr:.3f}",
            status="PASS" if truss.max_chord_dcr <= 1.0 else "FAIL",
        ),
        CalcTraceStep(
            check_name="Web Diagonal / Vertical Member Axial Check",
            code_clause="NSCP 2015 Sec. 505 / 506",
            equation="Pu_web <= phi*Pn(KL/r)",
            intermediate=f"Section: {truss.web_section} ({truss.truss_type} geometry)",
            demand="Factored web axial",
            capacity="DCR <= 1.000",
            ratio=f"{truss.max_web_dcr:.3f}",
            status="PASS" if truss.max_web_dcr <= 1.0 else "FAIL",
        ),
        CalcTraceStep(
            check_name="Support Reactions & Roof Beam Load Transfer",
            code_clause="NSCP 2015 Sec. 203 / 207",
            equation="Equivalent line load w = R / truss_spacing transferred to roof beams when enabled",
            intermediate=(
                f"R_DL={truss.r_dl_kn:.2f} kN, R_LR={truss.r_lr_kn:.2f} kN, "
                f"R_WL_down={truss.r_wl_down_kn:.2f} kN, R_WL_uplift={truss.r_wl_uplift_kn:.2f} kN"
            ),
            demand=f"Target: {truss.target_floor_level}",
            capacity=f"{'Transferred' if truss.transferred_to_roof_beams else 'Standing'} · {truss.estimated_steel_kg:.1f} kg",
            ratio="INFO",
            status="INFO",
        ),
    ]

    limitations = _common_solver_limitations(project) + [
        CalcTraceLimitation(
            severity="warning",
            code="TRUSS_CONNECTIONS",
            title="Gusset Plates, Welds, Bolts & Block Shear Detailing",
            detail=(
                "Automated double-angle sizing checks member axial yielding/buckling only; welded or "
                "bolted gusset-plate connections, shear lag (U factor), and block shear must be detailed "
                "per NSCP 2015 Sec. 510."
            ),
        ),
        CalcTraceLimitation(
            severity="info",
            code="TRUSS_OUT_OF_PLANE",
            title="Out-of-Plane Purlin Bracing Assumption",
            detail=(
                "Top-chord buckling assumes panel-point lateral bracing via continuous roof purlins, "
                "sag rods, and diagonal eave/ridge X-bracing."
            ),
        ),
    ]

    return MemberCalculationTrace(
        project_id=project.project_info.project_id,
        element_type="roof_truss",
        element_id=truss.truss_id,
        title=f"Steel Roof Truss {truss.truss_id} ({truss.truss_type})",
        subtitle=f"Span {truss.span_m:.1f} m @ {truss.pitch_deg:.0f} deg · Spacing {truss.truss_spacing_m:.2f} m",
        design_code=project.project_info.design_code,
        governing_combo="1.2D+1.6Lr / Wind Uplift",
        governing_dcr=gov_dcr,
        status=truss.status,
        solver_stability_status=ad.solver_stability_status or "STABLE",
        analysis_source=ad.source,
        engineer_approved=ad.engineer_approved,
        summary_callouts=[
            CalcTraceInput(label="Top Chord", value=truss.top_chord_section),
            CalcTraceInput(label="Bottom Chord", value=truss.bottom_chord_section),
            CalcTraceInput(label="Web Members", value=truss.web_section),
            CalcTraceInput(label="Estimated Steel", value=f"{truss.estimated_steel_kg:.1f} kg"),
        ],
        inputs=[
            CalcTraceInput(label="Span / Pitch / Spacing", value=f"{truss.span_m:.2f}m / {truss.pitch_deg:.0f} deg / {truss.truss_spacing_m:.2f}m", unit="", source="Truss Input"),
            CalcTraceInput(label="Steel Yield Fy", value=f"{truss.steel_fy_mpa:.0f}", unit="MPa", source="Truss Input"),
            CalcTraceInput(label="Basic Wind Speed V", value=f"{wind_v:.0f}", unit="kph", source="Load Generation"),
            CalcTraceInput(label="Target Roof Level", value=truss.target_floor_level, unit="", source="Truss Input"),
        ],
        steps=steps,
        limitations=limitations,
        notes=[],
    )


def build_member_calculation_trace(
    project: ProjectState,
    element_type: str,
    element_id: str,
) -> MemberCalculationTrace:
    ad = project.analysis_design
    has_results = ad is not None and (
        ad.generated_at is not None
        or bool(
            ad.beam_designs
            or ad.column_designs
            or ad.footing_designs
            or ad.slab_designs
            or ad.retaining_wall_designs
            or ad.roof_truss_designs
        )
    )
    if not has_results:
        raise ValueError("Analysis and RC design have not been executed for this project.")
    norm_type = str(element_type or "").strip().lower()
    if norm_type not in _VALID_TYPES:
        raise ValueError(
            f"Unsupported element_type '{element_type}'. Expected one of: {', '.join(sorted(_VALID_TYPES))}."
        )
    if norm_type == "beam":
        return _trace_beam(project, element_id)
    if norm_type == "column":
        return _trace_column(project, element_id)
    if norm_type == "footing":
        return _trace_footing(project, element_id)
    if norm_type == "slab":
        return _trace_slab(project, element_id)
    if norm_type == "retaining_wall":
        return _trace_retaining_wall(project, element_id)
    return _trace_roof_truss(project, element_id)
