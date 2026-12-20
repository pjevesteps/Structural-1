"""
Export 9 High-Value Tier 3 STAAD.Pro V8i SS6 Benchmark Packages
==============================================================
Generates 9 standalone benchmark folders under `benchmarks/staad_tier3/<slug>/`,
each containing:
  - `aseo_model.json` (validated ProjectState with ASEO 3D DSM baseline)
  - `staad/<slug>.std` (ready for batch execution in Bentley STAAD.Pro V8i SS6)

Models #07 and #08 inject valid STAAD.Pro V8i `SPECTRUM CQC X/Z` response-spectrum
blocks (NSCP 2015 Fig. 208-3, 5% damping, mass reference load, `CUT OFF MODE SHAPE 12`).
Model #15 exports the loaded superstructure + support reactions to `.std` while explicitly
annotating that foundation/retaining-wall stability & rebar are verified in Tier 1.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.design.foundation_suite import design_combined_footings
from backend.app.design.rc_design import run_analysis_and_design
from backend.app.design.response_spectrum import nscp2015_spectral_accel_g
from backend.app.design.retaining_wall import design_retaining_wall
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.models import (
    AnalyticalMember,
    AnalyticalNode,
    Column,
    DesignParameters,
    GridLine,
    Grids,
    Level,
    MaterialProperties,
    MemberPropertyAssignment,
    ProjectInfo,
    ProjectState,
    RetainingWallInput,
    SectionDefinition,
)
from backend.app.sizing.engine import auto_size_members
from backend.app.staad import build_staad_text
from backend.app.storage import _migrate_project_dict

TIER3_DIR = ROOT / "benchmarks" / "staad_tier3"


@dataclass(frozen=True)
class Tier3PackageSpec:
    slug: str
    title: str
    scope_note: str


TIER3_SPECS: list[Tier3PackageSpec] = [
    Tier3PackageSpec(
        "07_dynamic_rsa_3f",
        "Dynamic CQC Response Spectrum Analysis (3-Storey Regular Frame)",
        "STAAD.Pro 2025 SPECTRUM CQC X/Z (NSCP 2015 Fig. 208-3, 5% damping, scaled to 0.90 V_static) vs ASEO CQC RSA.",
    ),
    Tier3PackageSpec(
        "08_closely_spaced_modes_4f",
        "Closely Spaced Modal Coupling (4-Storey Near-Square Biaxial Frame)",
        "STAAD.Pro 2025 SPECTRUM CQC X/Z testing Der Kiureghian modal cross-correlation (scaled to 0.90 V_static).",
    ),
    Tier3PackageSpec(
        "09_torsional_ax_irregular_3f",
        "Plan Torsional Irregularity Ax > 1.0 (3-Storey Stiff-Core Asymmetric Frame)",
        "Asymmetric west-bay column stiffening driving Delta_max/Delta_avg > 1.20 and NSCP Eq. 208-18 Ax.",
    ),
    Tier3PackageSpec(
        "10_soft_storey_4f",
        "Tall First Soft-Storey Frame (4-Storey, 5.4 m Ground Level)",
        "High ground-floor interstorey drift and soft-storey stiffness ratio screening.",
    ),
    Tier3PackageSpec(
        "11_transfer_girder_3f",
        "Transfer Girder & Discontinuous Upper Column (3-Storey Frame)",
        "Deep 400x750 transfer girder at 2F carrying discontinuous column C-TRANS from 2F to 3F.",
    ),
    Tier3PackageSpec(
        "12_l_shaped_diaphragm_3f",
        "L-Shaped Irregular Rigid Diaphragm (3-Storey Frame)",
        "Re-entrant L-shaped floor diaphragm under bidirectional NSCP 2015 seismic & wind loads.",
    ),
    Tier3PackageSpec(
        "13_setback_tower_5f",
        "Vertical Setback Tower (5-Storey 3x2 Podium to 2x2 Upper Tower)",
        "Vertical geometric mass/stiffness irregularity above 2F.",
    ),
    Tier3PackageSpec(
        "14_hybrid_releases_cantilever_2f",
        "Hybrid Pinned Interior Beams & Exterior Cantilevers (2-Storey Frame)",
        "MEMBER RELEASE interior secondary girders + 2.0 m exterior cantilevered balconies.",
    ),
    Tier3PackageSpec(
        "15_combined_mat_rw_surcharge",
        "Heavy Perimeter Frame + Combined Footing & Retaining Wall Surcharge",
        "STAAD.Pro validates superstructure forces and column reactions; combined footing & retaining-wall stability/rebar are cross-verified analytically in Tier 1.",
    ),
]


def _pi(pid: str, name: str, fc: float = 28.0) -> ProjectInfo:
    return ProjectInfo(
        project_id=pid,
        project_name=name,
        location="Manila, Philippines",
        design_code="NSCP 2015",
        materials={"fc_mpa": fc, "fy_mpa": 415.0, "concrete_density_kn_m3": 24.0},
    )


def _inject_set_nl(std_text: str, nl_limit: int = 60) -> str:
    """Insert `SET NL <nl_limit>` immediately after `UNIT METER KN` if not already present."""
    lines = std_text.splitlines()
    if any(ln.strip().upper().startswith("SET NL ") for ln in lines):
        return std_text
    out: list[str] = []
    inserted = False
    for line in lines:
        out.append(line)
        if not inserted and line.strip().upper().startswith("UNIT "):
            out.append(f"SET NL {nl_limit}")
            inserted = True
    return "\n".join(out) + ("\n" if std_text.endswith("\n") else "")


def _should_strip_non_slab_diaphragms(project: ProjectState) -> bool:
    """
    Return True when non-slab elevated diaphragms should be stripped from STAAD output
    based on structural geometry rather than model slugs:
      - Vertical footprint variation across elevated levels (e.g., setback towers or
        cantilevered floor overhangs), OR
      - Presence of cantilever beams or beam-end moment releases.
    """
    elev_levels = [lv for lv in project.levels if lv.elevation_m > 0.05]
    footprints: set[tuple[float, float, float, float]] = set()
    for lv in elev_levels:
        pts = [
            (round(n.x_m, 2), round(n.z_m, 2))
            for n in project.structural_model.nodes
            if n.floor_level == lv.id
        ]
        if pts:
            xs = [pt[0] for pt in pts]
            zs = [pt[1] for pt in pts]
            footprints.add((min(xs), max(xs), min(zs), max(zs)))
    if len(footprints) > 1:
        return True

    if any(m.member_type == "cantilever_beam" for m in project.structural_model.members):
        return True

    member_assignments = getattr(project.member_sizing, "member_assignments", ()) or ()
    if any(
        a.release_start_moment or a.release_end_moment
        for a in member_assignments
    ):
        return True

    return False


def _strip_non_slab_diaphragms(std_text: str, project: ProjectState) -> str:
    """
    Remove `DIA <idx> TYPE RIG HEI <elev>` lines for elevated levels that have no
    non-void `slab_panels`, so STAAD matches ASEO's physical diaphragm modeling.
    """
    slab_levels = {
        sp.floor_level
        for sp in project.structural_model.slab_panels
        if sp.slab_action != "void"
    }
    slab_elevs = {
        round(lv.elevation_m, 2)
        for lv in project.levels
        if lv.id in slab_levels
    }
    dia_re = re.compile(r"^\s*DIA\s+\d+\s+TYPE\s+RIG\s+HEI\s+([0-9]+(?:\.[0-9]+)?)\b", re.IGNORECASE)
    lines = std_text.splitlines()
    out: list[str] = []
    kept_dia_count = 0
    for line in lines:
        m = dia_re.match(line)
        if m:
            hei = round(float(m.group(1)), 2)
            if not any(abs(hei - se) <= 0.05 for se in slab_elevs):
                continue
            kept_dia_count += 1
        out.append(line)
    # If all DIA lines were removed, also strip orphan FLOOR DIAPHRAGM header
    if kept_dia_count == 0:
        out = [ln for ln in out if ln.strip().upper() != "FLOOR DIAPHRAGM"]
    return "\n".join(out) + ("\n" if std_text.endswith("\n") else "")


def _inject_mass_reference_load(lines: list[str]) -> list[str]:
    """
    Inject `LOAD R2 LOADTYPE Mass TITLE SEISMIC MASS MODEL (DL)` inside `DEFINE REFERENCE LOADS`
    with 3-axis `SELFWEIGHT X/Y/Z 1.0` and positive-magnitude `GX/GY/GZ` copies of `R1`'s
    `MEMBER LOAD` statements so STAAD.Pro 2025 `SPECTRUM CQC` builds full 3D dynamic mass.
    """
    start_idx = next((i for i, ln in enumerate(lines) if ln.strip().upper() == "DEFINE REFERENCE LOADS"), None)
    end_idx = next((i for i, ln in enumerate(lines) if ln.strip().upper() == "END DEFINE REFERENCE LOADS"), None)
    if start_idx is None or end_idx is None or end_idx <= start_idx:
        return lines

    ref_block = lines[start_idx + 1 : end_idx]
    if any("LOADTYPE MASS" in ln.upper() for ln in ref_block):
        return lines

    load_hdr_re = re.compile(r"^\s*LOAD\s+(R\d+)\b", re.IGNORECASE)
    existing_ids = {m.group(1).upper() for ln in ref_block if (m := load_hdr_re.match(ln))}
    next_k = 2
    while f"R{next_k}" in existing_ids:
        next_k += 1
    mass_ref_id = f"R{next_k}"

    # Collect logical MEMBER LOAD statements belonging to LOAD R1
    in_r1 = False
    in_member_load = False
    r1_stmts: list[list[str]] = []
    cur_stmt: list[str] = []
    for ln in ref_block:
        up = ln.strip().upper()
        if m := load_hdr_re.match(ln):
            if cur_stmt:
                r1_stmts.append(cur_stmt)
                cur_stmt = []
            in_r1 = m.group(1).upper() == "R1"
            in_member_load = False
            continue
        if not in_r1:
            continue
        if up == "MEMBER LOAD":
            in_member_load = True
            continue
        if up.startswith(("SELFWEIGHT", "JOINT LOAD", "ELEMENT LOAD", "FLOOR LOAD", "ONEWAY LOAD")):
            if cur_stmt:
                r1_stmts.append(cur_stmt)
                cur_stmt = []
            in_member_load = False
            continue
        if in_member_load and ln.strip():
            cur_stmt.append(ln)
            if not ln.rstrip().endswith("-"):
                r1_stmts.append(cur_stmt)
                cur_stmt = []
    if cur_stmt:
        r1_stmts.append(cur_stmt)

    dir_pat = re.compile(r"\b(TRAP|UNI)\s+G[XYZ]\b", re.IGNORECASE)
    neg_num_pat = re.compile(r"(?<![\w.])-(?=\d)")

    mass_lines: list[str] = [
        f"LOAD {mass_ref_id} LOADTYPE Mass TITLE SEISMIC MASS MODEL (DL)",
        "SELFWEIGHT X 1.0",
        "SELFWEIGHT Y 1.0",
        "SELFWEIGHT Z 1.0",
    ]
    if r1_stmts:
        mass_lines.append("MEMBER LOAD")
        for dir_spec in ("GX", "GY", "GZ"):
            for stmt in r1_stmts:
                for raw_ln in stmt:
                    m_dir = dir_pat.search(raw_ln)
                    if m_dir is None:
                        mass_lines.append(raw_ln)
                    else:
                        prefix = raw_ln[: m_dir.start()] + f"{m_dir.group(1).upper()} {dir_spec}"
                        suffix = neg_num_pat.sub("", raw_ln[m_dir.end() :])
                        mass_lines.append(prefix + suffix)

    return lines[:end_idx] + mass_lines + lines[end_idx:]


def _inject_spectrum_cqc(std_text: str, project: ProjectState) -> str:
    """
    Replace static UBC seismic LOAD 1..4 blocks in generated STAAD text with canonical
    STAAD.Pro `SPECTRUM CQC X/Z` blocks using NSCP 2015 Fig. 208-3 spectral curve,
    NSCP Sec. 208.5.3.5 base-shear scale factors, and explicit `LOAD R2 LOADTYPE Mass`
    3-axis inertial mass (with no `SELFWEIGHT X/Y/Z` override in `LOAD 1`).
    """
    ss = project.load_generation.seismic_summary
    seis = project.load_generation.seismic
    ca = ss.ca if ss is not None else 0.44
    cv = ss.cv if ss is not None else 0.64
    r_fac = max(seis.r_factor_x, 1.0)
    base_scale_ms2 = (9.81 * seis.importance_factor_i) / r_fac

    rs = getattr(project.analysis_design, "response_spectrum_summary", None)
    sf_x = float(rs.scale_factor_x) if (rs is not None and rs.scale_factor_x and rs.scale_factor_x > 0) else 1.0
    sf_z = float(rs.scale_factor_z) if (rs is not None and rs.scale_factor_z and rs.scale_factor_z > 0) else 1.0
    scale_x = base_scale_ms2 * sf_x
    scale_z = base_scale_ms2 * sf_z

    periods = [0.0, 0.08, 0.15, 0.25, 0.40, 0.55, 0.75, 1.00, 1.50, 2.00, 3.00, 4.00]
    spec_pairs = "\n".join(f"{t:.3f} {nscp2015_spectral_accel_g(t, ca, cv):.4f}" for t in periods)

    lines = _inject_mass_reference_load(_inject_set_nl(std_text, nl_limit=60).splitlines())
    out: list[str] = []
    skip_until_load5 = False
    for line in lines:
        up = line.strip().upper()
        if up.startswith("DEFINE UBC LOAD"):
            skip_until_load5 = True
            out.append("CUT OFF MODE SHAPE 12")
            continue
        if skip_until_load5:
            if up.startswith("LOAD 5 "):
                skip_until_load5 = False
                out.extend([
                    "LOAD 1 LOADTYPE Seismic TITLE DYNAMIC RSA +X (NSCP 2015 CQC)",
                    f"SPECTRUM CQC X {scale_x:.4f} ACC DAMP 0.05 LIN",
                    spec_pairs,
                    "PERFORM ANALYSIS",
                    "CHANGE",
                    "LOAD 2 LOADTYPE Seismic TITLE DYNAMIC RSA -X (NSCP 2015 CQC)",
                    f"SPECTRUM CQC X {-scale_x:.4f} ACC DAMP 0.05 LIN",
                    spec_pairs,
                    "PERFORM ANALYSIS",
                    "CHANGE",
                    "LOAD 3 LOADTYPE Seismic TITLE DYNAMIC RSA +Z (NSCP 2015 CQC)",
                    f"SPECTRUM CQC Z {scale_z:.4f} ACC DAMP 0.05 LIN",
                    spec_pairs,
                    "PERFORM ANALYSIS",
                    "CHANGE",
                    "LOAD 4 LOADTYPE Seismic TITLE DYNAMIC RSA -Z (NSCP 2015 CQC)",
                    f"SPECTRUM CQC Z {-scale_z:.4f} ACC DAMP 0.05 LIN",
                    spec_pairs,
                    "PERFORM ANALYSIS",
                    "CHANGE",
                ])
                out.append(line)
            continue
        out.append(line)
    return "\n".join(out) + "\n"


def _inject_ubc_accidental_torsion(
    std_text: str,
    acc: float = 0.05,
    dec: float = 1.0,
    acc_z: float | None = None,
    flip_z_sign: bool = False,
) -> str:
    """
    Append NSCP 2015 Sec. 208.5.6 5% accidental torsion (DEC 1.0 ACC ±...) to static UBC LOAD 1..4
    lines, aligning the 3D right-hand torsion sign with solver.py while keeping load IDs and
    LOAD COMB IDs unchanged for exact anl_parser parity.
    """
    def _fmt_mag(val: float) -> str:
        s = f"{abs(val):.4f}".rstrip("0").rstrip(".")
        return s if s else "0"

    acc_x_mag = _fmt_mag(acc)
    acc_z_mag = _fmt_mag(acc_z if acc_z is not None else acc)
    out: list[str] = []
    for line in std_text.splitlines():
        m = re.match(r"^(\s*UBC\s+LOAD\s+([XZ])\s+([+-]?[0-9.]+)\s*)$", line, re.IGNORECASE)
        if m and "ACC" not in line.upper():
            direction = m.group(2).upper()
            val = float(m.group(3))
            if direction == "X":
                acc_str = acc_x_mag if val >= 0.0 else f"-{acc_x_mag}"
            elif flip_z_sign:
                acc_str = acc_z_mag if val >= 0.0 else f"-{acc_z_mag}"
            else:
                acc_str = f"-{acc_z_mag}" if val >= 0.0 else acc_z_mag
            out.append(f"{line.rstrip()} DEC {dec:.1f} ACC {acc_str}")
        else:
            out.append(line)
    return "\n".join(out) + ("\n" if std_text.endswith("\n") else "")


def _make_grid_project(
    slug: str,
    title: str,
    x_lines: list[tuple[str, float]],
    z_lines: list[tuple[str, float]],
    storey_heights: list[float],
    col_filter=None,
    col_size_fn=None,
    use_rsa: bool = False,
) -> ProjectState:
    elevs = [0.0]
    for h in storey_heights:
        elevs.append(round(elevs[-1] + h, 3))
    n_st = len(storey_heights)
    levels = [Level(id="BASE", elevation_m=0.0)] + [
        Level(id=f"{i + 1}F" if i < n_st else "ROOF", elevation_m=elevs[i])
        for i in range(1, n_st + 1)
    ]
    cols: list[Column] = []
    for xl, gx in x_lines:
        for zl, gz in z_lines:
            if col_filter is not None and not col_filter(xl, zl):
                continue
            bw, dw = col_size_fn(xl, zl) if col_size_fn else (400.0, 400.0)
            cols.append(Column(id=f"C-{xl}{zl}", grid=f"{xl}-{zl}", x_m=gx, y_m=gz, width_mm=bw, depth_mm=dw))

    p = ProjectState(
        project_info=_pi(f"TIER3-{slug.upper()}", title),
        levels=levels,
        grids=Grids(
            x_grids=[GridLine(label=l, coord_m=c) for l, c in x_lines],
            y_grids=[GridLine(label=l, coord_m=c) for l, c in z_lines],
        ),
        columns=cols,
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.load_generation.seismic.use_response_spectrum = use_rsa
    p.load_generation = generate_loads(p)
    return p


def _finalize_package(spec: Tier3PackageSpec, p: ProjectState, use_rsa: bool = False) -> Path:
    ad, res = run_analysis_and_design(p)
    p.analysis_design = ad

    # Attach secondary elements for Model #15 so its full JSON captures combined footing + retaining wall
    if spec.slug == "15_combined_mat_rw_surcharge":
        sup_nodes = sorted((n.node_id for n in p.structural_model.nodes if n.is_support))
        if len(sup_nodes) >= 2:
            p.merged_footing_groups = [sup_nodes[:2]]
            ad.combined_footing_designs = design_combined_footings(p, ad.support_reactions, ad.params)
        rw_in = RetainingWallInput(
            wall_id="RW-15",
            label="Perimeter Surcharge Retaining Wall",
            retained_height_m=3.0,
            total_length_m=10.0,
            stem_thickness_mm=300.0,
            base_width_m=2.6,
            toe_width_m=0.5,
            base_thickness_mm=350.0,
            surcharge_kpa=20.0,
            allowable_bearing_kpa=ad.params.soil_bearing_qa_kpa,
            inherit_project_soil_qa=True,
        )
        ad.retaining_wall_inputs = [rw_in]
        ad.retaining_wall_designs = [design_retaining_wall(p, rw_in, ad.params)]

    folder = TIER3_DIR / spec.slug
    staad_dir = folder / "staad"
    staad_dir.mkdir(parents=True, exist_ok=True)
    (folder / "aseo_model.json").write_text(p.model_dump_json(indent=2), encoding="utf-8")

    std_text = _render_tier3_std_text(spec.slug, p, use_rsa=use_rsa, analysis_results=res)
    (staad_dir / f"{spec.slug}.std").write_text(std_text, encoding="utf-8")
    return folder


def _derive_ubc_accidental_torsion(
    project: ProjectState,
    analysis_results=None,
) -> tuple[float, float, bool] | None:
    """
    Derive NSCP 2015 Eq. 208-18 accidental torsion eccentricity (Ax * 0.05) and Z twist sign.

    Returns None when max(Ax_x, Ax_z) <= 1.001 (no torsional amplification beyond the base
    5% eccentricity), preserving plain `UBC LOAD X/Z ±1.0` lines for STAAD reference parity.
    """
    if analysis_results is None:
        _, analysis_results = run_analysis_and_design(project)
    ax_map = getattr(analysis_results, "torsional_ax_by_floor", None) or {}
    if not ax_map:
        return None
    max_ax_x = max((float(v.get("ax_x", 1.0)) for v in ax_map.values()), default=1.0)
    max_ax_z = max((float(v.get("ax_z", 1.0)) for v in ax_map.values()), default=1.0)
    if max_ax_x <= 1.001 and max_ax_z <= 1.001:
        return None
    acc_x = round(0.05 * max_ax_x, 4)
    acc_z = round(0.05 * max_ax_z, 4)

    gov_z_lvl = max(ax_map.items(), key=lambda kv: float(kv[1].get("ax_z", 1.0)))[0]
    ez_disp = (getattr(analysis_results, "case_displacements_mm", None) or {}).get("EZ+", {})
    lvl_nodes = [
        n
        for n in project.structural_model.nodes
        if n.floor_level == gov_z_lvl and n.node_id in ez_disp
    ]
    flip_z_sign = False
    if lvl_nodes:
        xs = [n.x_m for n in lvl_nodes]
        x_min, x_max = min(xs), max(xs)
        if x_max - x_min > 0.2:
            left = [ez_disp[n.node_id][2] for n in lvl_nodes if abs(n.x_m - x_min) <= 0.1]
            right = [ez_disp[n.node_id][2] for n in lvl_nodes if abs(n.x_m - x_max) <= 0.1]
            if left and right:
                flip_z_sign = (sum(right) / len(right)) < (sum(left) / len(left))
    return acc_x, acc_z, flip_z_sign


def _render_tier3_std_text(
    slug: str,
    project: ProjectState,
    use_rsa: bool = False,
    analysis_results=None,
) -> str:
    """Render STAAD .std text for a Tier 3 package with general solver-derived overrides."""
    std_text = build_staad_text(project)
    is_rsa = bool(use_rsa or getattr(project.load_generation.seismic, "use_response_spectrum", False))
    if is_rsa:
        std_text = _inject_spectrum_cqc(std_text, project)
    if _should_strip_non_slab_diaphragms(project):
        std_text = _strip_non_slab_diaphragms(std_text, project)
    if not is_rsa:
        derived = _derive_ubc_accidental_torsion(project, analysis_results=analysis_results)
        if derived is not None:
            acc_x, acc_z, flip_z_sign = derived
            std_text = _inject_ubc_accidental_torsion(
                std_text,
                acc=acc_x,
                acc_z=acc_z,
                flip_z_sign=flip_z_sign,
            )
    return std_text


def regenerate_std_for_slugs(slugs: list[str]) -> list[Path]:
    """Regenerate ONLY the `.std` files for the requested slugs from their existing `aseo_model.json`."""
    known = {s.slug for s in TIER3_SPECS}
    updated: list[Path] = []
    for slug in slugs:
        if slug not in known:
            raise ValueError(f"Unknown Tier 3 slug: {slug!r}")
        folder = TIER3_DIR / slug
        model_path = folder / "aseo_model.json"
        if not model_path.is_file():
            raise FileNotFoundError(f"Missing {model_path}; run full export first.")
        raw = json.loads(model_path.read_text(encoding="utf-8"))
        proj = ProjectState.model_validate(_migrate_project_dict(raw))
        use_rsa = bool(proj.load_generation.seismic.use_response_spectrum)
        std_path = folder / "staad" / f"{slug}.std"
        std_path.parent.mkdir(parents=True, exist_ok=True)
        std_path.write_text(_render_tier3_std_text(slug, proj, use_rsa=use_rsa), encoding="utf-8")
        updated.append(std_path)
    return updated


def build_all_tier3_packages() -> list[Path]:
    generated: list[Path] = []
    spec_by_slug = {s.slug: s for s in TIER3_SPECS}

    # 07_dynamic_rsa_3f
    p07 = _make_grid_project(
        "07_dynamic_rsa_3f", spec_by_slug["07_dynamic_rsa_3f"].title,
        [("A", 0.0), ("B", 5.5), ("C", 11.0)], [("1", 0.0), ("2", 5.0), ("3", 10.0)],
        [3.6, 3.2, 3.2], use_rsa=True,
    )
    generated.append(_finalize_package(spec_by_slug["07_dynamic_rsa_3f"], p07, use_rsa=True))

    # 08_closely_spaced_modes_4f
    p08 = _make_grid_project(
        "08_closely_spaced_modes_4f", spec_by_slug["08_closely_spaced_modes_4f"].title,
        [("A", 0.0), ("B", 5.2), ("C", 10.4)], [("1", 0.0), ("2", 5.0), ("3", 10.0)],
        [3.8, 3.2, 3.2, 3.2],
        col_size_fn=lambda xl, zl: (450.0, 450.0),
        use_rsa=True,
    )
    generated.append(_finalize_package(spec_by_slug["08_closely_spaced_modes_4f"], p08, use_rsa=True))

    # 09_torsional_ax_irregular_3f
    p09 = _make_grid_project(
        "09_torsional_ax_irregular_3f", spec_by_slug["09_torsional_ax_irregular_3f"].title,
        [("A", 0.0), ("B", 5.0), ("C", 10.0), ("D", 15.0)], [("1", 0.0), ("2", 5.0), ("3", 10.0)],
        [3.8, 3.2, 3.2],
        col_size_fn=lambda xl, zl: (700.0, 700.0) if xl == "A" else (300.0, 300.0),
    )
    generated.append(_finalize_package(spec_by_slug["09_torsional_ax_irregular_3f"], p09))

    # 10_soft_storey_4f
    p10 = _make_grid_project(
        "10_soft_storey_4f", spec_by_slug["10_soft_storey_4f"].title,
        [("A", 0.0), ("B", 5.5), ("C", 11.0)], [("1", 0.0), ("2", 5.0), ("3", 10.0)],
        [5.4, 3.2, 3.2, 3.2],
        col_size_fn=lambda xl, zl: (450.0, 450.0),
    )
    generated.append(_finalize_package(spec_by_slug["10_soft_storey_4f"], p10))

    # 11_transfer_girder_3f (explicit transfer girder at 2F supporting discontinuous midspan column up to 3F/ROOF)
    p11 = _make_grid_project(
        "11_transfer_girder_3f", spec_by_slug["11_transfer_girder_3f"].title,
        [("A", 0.0), ("B", 6.0), ("C", 11.0)], [("1", 0.0), ("2", 4.5), ("3", 9.0)],
        [4.0, 3.2, 3.2],
    )
    # Split line (A-1)-(B-1) on 2F, 3F, and ROOF at x=3.0 m and insert discontinuous column above 2F!
    sm11 = p11.structural_model
    sz11 = p11.member_sizing
    sz11.sections.append(SectionDefinition(section_id="B_TR", label="B_TR (400x750)", category="primary_beam", width_mm=400.0, depth_mm=750.0))
    next_nid = max(n.node_id for n in sm11.nodes) + 1
    next_mid = max(m.member_id for m in sm11.members) + 1
    mid_nodes_by_lvl: dict[str, int] = {}
    for lvl_id, elev in (("2F", 4.0), ("3F", 7.2), ("ROOF", 10.4)):
        # Find beam spanning (0, elev, 0) <-> (6, elev, 0)
        target_b = next(
            m for m in sm11.members
            if m.member_type != "column"
            and abs(next(n for n in sm11.nodes if n.node_id == m.start_node).y_m - elev) < 0.05
            and abs(next(n for n in sm11.nodes if n.node_id == m.start_node).z_m) < 0.05
            and abs(next(n for n in sm11.nodes if n.node_id == m.end_node).z_m) < 0.05
            and {round(next(n for n in sm11.nodes if n.node_id == m.start_node).x_m, 1), round(next(n for n in sm11.nodes if n.node_id == m.end_node).x_m, 1)} == {0.0, 6.0}
        )
        n_mid = AnalyticalNode(node_id=next_nid, x_m=3.0, y_m=elev, z_m=0.0, floor_level=lvl_id)
        mid_nodes_by_lvl[lvl_id] = next_nid
        next_nid += 1
        sm11.nodes.append(n_mid)
        s_old, e_old = target_b.start_node, target_b.end_node
        target_b.end_node = n_mid.node_id
        target_b.length_m = 3.0
        new_b = AnalyticalMember(member_id=next_mid, member_type="primary_beam", start_node=n_mid.node_id, end_node=e_old, floor_level=lvl_id, length_m=3.0)
        next_mid += 1
        sm11.members.append(new_b)
        sec_use = "B_TR" if lvl_id == "2F" else next(a.section_id for a in sz11.member_assignments if a.member_id == target_b.member_id)
        if lvl_id == "2F":
            for a in sz11.member_assignments:
                if a.member_id == target_b.member_id:
                    a.section_id = "B_TR"
        sz11.member_assignments.append(MemberPropertyAssignment(member_id=new_b.member_id, section_id=sec_use))
    for fl_bot, fl_top, h_c in (("2F", "3F", 3.2), ("3F", "ROOF", 3.2)):
        c_disc = AnalyticalMember(
            member_id=next_mid, member_type="column",
            start_node=mid_nodes_by_lvl[fl_bot], end_node=mid_nodes_by_lvl[fl_top],
            floor_level=fl_bot, length_m=h_c,
        )
        next_mid += 1
        sm11.members.append(c_disc)
        sz11.member_assignments.append(MemberPropertyAssignment(member_id=c_disc.member_id, section_id="C1"))
    p11.load_generation = generate_loads(p11)
    generated.append(_finalize_package(spec_by_slug["11_transfer_girder_3f"], p11))

    # 12_l_shaped_diaphragm_3f (omit C-3 column to form clean L-shape footprint)
    p12 = _make_grid_project(
        "12_l_shaped_diaphragm_3f", spec_by_slug["12_l_shaped_diaphragm_3f"].title,
        [("A", 0.0), ("B", 5.0), ("C", 10.0)], [("1", 0.0), ("2", 5.0), ("3", 10.0)],
        [3.6, 3.2, 3.2],
        col_filter=lambda xl, zl: not (xl == "C" and zl == "3"),
    )
    generated.append(_finalize_package(spec_by_slug["12_l_shaped_diaphragm_3f"], p12))

    # 13_setback_tower_5f (3x2 podium on 1F/2F stepping back to 2x2 upper storeys above 2F)
    p13 = _make_grid_project(
        "13_setback_tower_5f", spec_by_slug["13_setback_tower_5f"].title,
        [("A", 0.0), ("B", 5.0), ("C", 10.0), ("D", 14.5)], [("1", 0.0), ("2", 5.0), ("3", 10.0)],
        [4.0, 3.4, 3.2, 3.2, 3.0],
        col_size_fn=lambda xl, zl: (500.0, 500.0),
    )
    # Prune Grid D members/nodes strictly above 3F (elev > 7.5 m) to create a true vertical setback
    sm13 = p13.structural_model
    drop_nids = {n.node_id for n in sm13.nodes if n.x_m > 13.0 and n.y_m > 7.5}
    sm13.members = [m for m in sm13.members if m.start_node not in drop_nids and m.end_node not in drop_nids]
    keep_mids = {m.member_id for m in sm13.members}
    sm13.nodes = [n for n in sm13.nodes if n.node_id not in drop_nids]
    sm13.slab_panels = [sp for sp in sm13.slab_panels if not (sp.floor_level in ("4F", "ROOF") and max(pt[0] for pt in sp.polygon_m) > 13.0)]
    p13.member_sizing.member_assignments = [a for a in p13.member_sizing.member_assignments if a.member_id in keep_mids]
    p13.load_generation = generate_loads(p13)
    generated.append(_finalize_package(spec_by_slug["13_setback_tower_5f"], p13))

    # 14_hybrid_releases_cantilever_2f (interior beam end releases + 2.0 m cantilevered overhangs at 2F)
    p14 = _make_grid_project(
        "14_hybrid_releases_cantilever_2f", spec_by_slug["14_hybrid_releases_cantilever_2f"].title,
        [("A", 0.0), ("B", 5.0), ("C", 10.0)], [("1", 0.0), ("2", 4.5), ("3", 9.0)],
        [3.6, 3.2],
    )
    sm14 = p14.structural_model
    sz14 = p14.member_sizing
    node_by_id14 = {n.node_id: n for n in sm14.nodes}
    for m in sm14.members:
        if m.member_type != "column":
            na = node_by_id14[m.start_node]
            nb = node_by_id14[m.end_node]
            if abs(na.z_m - 4.5) < 0.1 and abs(nb.z_m - 4.5) < 0.1:
                for a in sz14.member_assignments:
                    if a.member_id == m.member_id:
                        a.release_start_moment = True
                        a.release_end_moment = True
    # Add two 2.0 m cantilever overhangs on 2F (x=10 -> 12)
    next_nid14 = max(n.node_id for n in sm14.nodes) + 1
    next_mid14 = max(m.member_id for m in sm14.members) + 1
    for z_v in (0.0, 4.5):
        n_root = next(n for n in sm14.nodes if abs(n.x_m - 10.0) < 0.1 and abs(n.y_m - 3.6) < 0.1 and abs(n.z_m - z_v) < 0.1)
        n_tip = AnalyticalNode(node_id=next_nid14, x_m=12.0, y_m=3.6, z_m=z_v, floor_level="2F")
        next_nid14 += 1
        sm14.nodes.append(n_tip)
        m_cant = AnalyticalMember(member_id=next_mid14, member_type="cantilever_beam", start_node=n_root.node_id, end_node=n_tip.node_id, floor_level="2F", length_m=2.0)
        next_mid14 += 1
        sm14.members.append(m_cant)
        sz14.member_assignments.append(MemberPropertyAssignment(member_id=m_cant.member_id, section_id="B1"))
    p14.load_generation = generate_loads(p14)
    generated.append(_finalize_package(spec_by_slug["14_hybrid_releases_cantilever_2f"], p14))

    # 15_combined_mat_rw_surcharge
    p15 = _make_grid_project(
        "15_combined_mat_rw_surcharge", spec_by_slug["15_combined_mat_rw_surcharge"].title,
        [("A", 0.0), ("B", 1.8), ("C", 7.0)], [("1", 0.0), ("2", 5.0)],
        [3.6, 3.2],
        col_size_fn=lambda xl, zl: (450.0, 450.0),
    )
    p15.analysis_design.params = DesignParameters(soil_bearing_qa_kpa=160.0)
    p15.soil_investigation.allowable_bearing_kpa = 160.0
    generated.append(_finalize_package(spec_by_slug["15_combined_mat_rw_surcharge"], p15))

    return generated


if __name__ == "__main__":
    cli_slugs = [a.strip() for a in sys.argv[1:] if a.strip()]
    if cli_slugs:
        std_paths = regenerate_std_for_slugs(cli_slugs)
        print(f"Regenerated {len(std_paths)} Tier 3 .std file(s):")
        for sp in std_paths:
            print(f"  - {sp.relative_to(ROOT)}")
    else:
        paths = build_all_tier3_packages()
        print(f"Exported {len(paths)} Tier 3 STAAD packages under {TIER3_DIR}:")
        for p in paths:
            print(f"  - {p.relative_to(ROOT)}")
