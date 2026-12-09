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
import math
from pathlib import Path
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
        "STAAD.Pro V8i SPECTRUM CQC X/Z (NSCP 2015 Fig. 208-3, 5% damping) vs ASEO CQC RSA.",
    ),
    Tier3PackageSpec(
        "08_closely_spaced_modes_4f",
        "Closely Spaced Modal Coupling (4-Storey Near-Square Biaxial Frame)",
        "STAAD.Pro V8i SPECTRUM CQC X/Z testing Der Kiureghian modal cross-correlation.",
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


def _inject_spectrum_cqc(std_text: str, project: ProjectState) -> str:
    """
    Replace static UBC seismic LOAD 1..4 blocks in generated STAAD text with canonical
    STAAD.Pro V8i `SPECTRUM CQC X/Z` blocks using NSCP 2015 Fig. 208-3 spectral curve.
    """
    ss = project.load_generation.seismic_summary
    seis = project.load_generation.seismic
    ca = ss.ca if ss is not None else 0.44
    cv = ss.cv if ss is not None else 0.64
    r_fac = max(seis.r_factor_x, 1.0)
    scale_ms2 = (9.81 * seis.importance_factor_i) / r_fac

    periods = [0.0, 0.08, 0.15, 0.25, 0.40, 0.55, 0.75, 1.00, 1.50, 2.00, 3.00, 4.00]
    spec_pairs = "\n".join(f"{t:.3f} {nscp2015_spectral_accel_g(t, ca, cv):.4f}" for t in periods)

    lines = std_text.splitlines()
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
                    "SELFWEIGHT X 1.0",
                    "SELFWEIGHT Y 1.0",
                    "SELFWEIGHT Z 1.0",
                    f"SPECTRUM CQC X {scale_ms2:.4f} ACC DAMP 0.05 LIN",
                    spec_pairs,
                    "PERFORM ANALYSIS",
                    "CHANGE",
                    "LOAD 2 LOADTYPE Seismic TITLE DYNAMIC RSA -X (NSCP 2015 CQC)",
                    f"SPECTRUM CQC X {-scale_ms2:.4f} ACC DAMP 0.05 LIN",
                    spec_pairs,
                    "PERFORM ANALYSIS",
                    "CHANGE",
                    "LOAD 3 LOADTYPE Seismic TITLE DYNAMIC RSA +Z (NSCP 2015 CQC)",
                    f"SPECTRUM CQC Z {scale_ms2:.4f} ACC DAMP 0.05 LIN",
                    spec_pairs,
                    "PERFORM ANALYSIS",
                    "CHANGE",
                    "LOAD 4 LOADTYPE Seismic TITLE DYNAMIC RSA -Z (NSCP 2015 CQC)",
                    f"SPECTRUM CQC Z {-scale_ms2:.4f} ACC DAMP 0.05 LIN",
                    spec_pairs,
                    "PERFORM ANALYSIS",
                    "CHANGE",
                ])
                out.append(line)
            continue
        out.append(line)
    return "\n".join(out) + "\n"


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
    ad, _ = run_analysis_and_design(p)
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

    std_text = build_staad_text(p)
    if use_rsa:
        std_text = _inject_spectrum_cqc(std_text, p)
    (staad_dir / f"{spec.slug}.std").write_text(std_text, encoding="utf-8")
    return folder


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
    paths = build_all_tier3_packages()
    print(f"Exported {len(paths)} Tier 3 STAAD packages under {TIER3_DIR}:")
    for p in paths:
        print(f"  - {p.relative_to(ROOT)}")
