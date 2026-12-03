"""
Generate Ready-to-Run STAAD.Pro Benchmark Packages under benchmarks/
====================================================================
Builds 3 clean, anonymized RC reference buildings:
  1. benchmarks/01_portal_1f/         (1-storey fixed-base RC portal frame)
  2. benchmarks/02_rc_frame_3f/       (3-storey regular RC SMRF building)
  3. benchmarks/04_torsional_irregular/ (3-storey plan-asymmetric torsion-irregular building)

Each folder receives:
  - aseo_model.json (ProjectState with generated geometry, sizing, loads & ASEO DSM design)
  - staad/model.std (ready-to-run STAAD.Pro input file with PRINT SUPPORT REACTION / JOINT DISPLACEMENT / MEMBER FORCES)
  - hand_calcs.md   (independent hand calculations + ASEO DSM baseline numbers for side-by-side STAAD comparison)
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.design.rc_design import run_analysis_and_design
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.models import Column, GridLine, Grids, Level, ProjectInfo, ProjectState
from backend.app.sizing.engine import auto_size_members
from backend.app.staad import build_staad_text

BENCH_ROOT = Path(__file__).resolve().parent


def _pi(pid: str, name: str) -> ProjectInfo:
    return ProjectInfo(
        project_id=pid,
        project_name=name,
        location="Baguio City, Philippines",
        design_code="NSCP 2015",
        materials={"fc_mpa": 28.0, "fy_mpa": 415.0, "concrete_density_kn_m3": 24.0},
    )


def _build_package(slug: str, project: ProjectState, description: str) -> None:
    folder = BENCH_ROOT / slug
    staad_dir = folder / "staad"
    staad_dir.mkdir(parents=True, exist_ok=True)

    project.structural_model = generate_structural_model(project)
    project.member_sizing = auto_size_members(project)
    project.load_generation = generate_loads(project)
    ad_state, analysis = run_analysis_and_design(project)
    project.analysis_design = ad_state

    # Save anonymized ASEO ProjectState
    (folder / "aseo_model.json").write_text(project.model_dump_json(indent=2), encoding="utf-8")

    # Export ready-to-run STAAD.Pro .std file
    std_text = build_staad_text(project)
    (staad_dir / "model.std").write_text(std_text, encoding="utf-8")

    # Write independent baseline & hand-calculation comparison template
    ss = project.load_generation.seismic_summary
    sum_ry_asd = sum(r.max_asd_fy_kn for r in ad_state.support_reactions)
    max_ry_asd = max((r.max_asd_fy_kn for r in ad_state.support_reactions), default=0.0)
    max_mu_neg = max((max(b.mu_neg_start_knm, b.mu_neg_end_knm) for b in ad_state.beam_designs), default=0.0)
    max_mu_pos = max((b.mu_pos_mid_knm for b in ad_state.beam_designs), default=0.0)
    max_vu = max((b.vu_max_kn for b in ad_state.beam_designs), default=0.0)
    max_pu = max((c.pu_max_kn for c in ad_state.column_designs), default=0.0)
    max_drift = max((max(d.drift_ratio_x, d.drift_ratio_z) for d in ad_state.story_drifts), default=0.0)

    ax_lines = []
    for fl, info in (analysis.torsional_ax_by_floor or {}).items():
        ax_lines.append(
            f"- `{fl}`: ratio_x={info.get('ratio_x')}, Ax_x={info.get('ax_x')} | "
            f"ratio_z={info.get('ratio_z')}, Ax_z={info.get('ax_z')}"
        )

    md = f"""# {project.project_info.project_name} (`{slug}`)

## Overview
{description}

- **Nodes:** {len(project.structural_model.nodes)} | **Members:** {len(project.structural_model.members)} | **Supports:** {len(ad_state.support_reactions)}
- **Materials:** $f'_c = 28.0\\,\\text{{MPa}}$, $f_y = 415.0\\,\\text{{MPa}}$, $\\gamma_c = 24.0\\,\\text{{kN/m}}^3$
- **NSCP 2015 Static Base Shear:** $W = {ss.total_seismic_weight_kn:.1f}\\,\\text{{kN}}$, $T = {ss.period_t_sec:.3f}\\,\\text{{s}}$, $V_x = {ss.v_design_x_kn:.2f}\\,\\text{{kN}}$

## ASEO 3D DSM Baseline Summary (for Side-by-Side STAAD.Pro Verification)

| Metric | ASEO 3D DSM | STAAD.Pro (`.anl`) | Tolerance |
|---|---:|---:|---:|
| Total Support Reaction $\\sum R_y$ (ASD) | `{sum_ry_asd:.2f} kN` | *Run `staad/model.std`* | `±2.0%` |
| Peak Support Reaction $\\max R_y$ (ASD) | `{max_ry_asd:.2f} kN` | *Run `staad/model.std`* | `±5.0%` |
| Governing Beam $M_u^-$ | `{max_mu_neg:.2f} kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $M_u^+$ | `{max_mu_pos:.2f} kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $V_u$ | `{max_vu:.2f} kN` | *Run `staad/model.std`* | `±10.0%` |
| Governing Column $P_u$ | `{max_pu:.2f} kN` | *Run `staad/model.std`* | `±5.0%` |
| Peak Inelastic Story Drift Ratio | `{max_drift:.4f}` | *Run `staad/model.std`* | `±10.0%` |

## Torsional Amplification ($A_x$, NSCP Eq. 208-18)
{chr(10).join(ax_lines) if ax_lines else "- No elevated floors with >=4 diaphragm nodes."}

## How to Complete STAAD.Pro External Validation
1. Open `benchmarks/{slug}/staad/model.std` in **STAAD.Pro**.
2. Click **Run Analysis** (ensure no syntax warnings).
3. Copy the unmodified output file to `benchmarks/{slug}/staad/model.anl`.
4. Run:
   ```bash
   python benchmarks/run_staad_benchmark.py
   pytest backend/tests/test_staad_reference_buildings.py -v
   ```
"""
    (folder / "hand_calcs.md").write_text(md, encoding="utf-8")
    print(f"Generated {slug}: {len(project.structural_model.nodes)} nodes, {len(project.structural_model.members)} members")


def main() -> None:
    # 1. 01_portal_1f
    p1 = ProjectState(
        project_info=_pi("BENCH-PORTAL-1F", "1-Storey RC Portal Frame Benchmark"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.6)],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=5.0)],
        ),
        columns=[
            Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=400, depth_mm=400),
            Column(id="C2", grid="B-1", x_m=6.0, y_m=0.0, width_mm=400, depth_mm=400),
            Column(id="C3", grid="A-2", x_m=0.0, y_m=5.0, width_mm=400, depth_mm=400),
            Column(id="C4", grid="B-2", x_m=6.0, y_m=5.0, width_mm=400, depth_mm=400),
        ],
    )
    _build_package("01_portal_1f", p1, "Single-bay 6.0 m × 5.0 m × 3.6 m fixed-base RC portal frame for baseline gravity, lateral sway, and support reaction verification.")

    # 2. 02_rc_frame_3f
    p2 = ProjectState(
        project_info=_pi("BENCH-FRAME-3F", "3-Storey Regular RC SMRF Building Benchmark"),
        levels=[
            Level(id="BASE", elevation_m=0.0),
            Level(id="2F", elevation_m=3.5),
            Level(id="3F", elevation_m=6.7),
            Level(id="ROOF", elevation_m=9.9),
        ],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=5.5), GridLine(label="C", coord_m=11.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=4.5), GridLine(label="3", coord_m=9.0)],
        ),
        columns=[
            Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=400, depth_mm=400),
            Column(id="C2", grid="B-1", x_m=5.5, y_m=0.0, width_mm=450, depth_mm=450),
            Column(id="C3", grid="C-1", x_m=11.0, y_m=0.0, width_mm=400, depth_mm=400),
            Column(id="C4", grid="A-2", x_m=0.0, y_m=4.5, width_mm=450, depth_mm=450),
            Column(id="C5", grid="B-2", x_m=5.5, y_m=4.5, width_mm=500, depth_mm=500),
            Column(id="C6", grid="C-2", x_m=11.0, y_m=4.5, width_mm=450, depth_mm=450),
            Column(id="C7", grid="A-3", x_m=0.0, y_m=9.0, width_mm=400, depth_mm=400),
            Column(id="C8", grid="B-3", x_m=5.5, y_m=9.0, width_mm=450, depth_mm=450),
            Column(id="C9", grid="C-3", x_m=11.0, y_m=9.0, width_mm=400, depth_mm=400),
        ],
    )
    _build_package("02_rc_frame_3f", p2, "Regular 2×2 bay, 3-storey RC SMRF building (11.0 m × 9.0 m, H = 9.9 m) for multi-storey gravity equilibrium, NSCP static base shear, member envelopes, and drift validation.")

    # 3. 04_torsional_irregular
    p3 = ProjectState(
        project_info=_pi("BENCH-TOR-3F", "3-Storey Torsional-Irregular RC Building Benchmark"),
        levels=[
            Level(id="BASE", elevation_m=0.0),
            Level(id="2F", elevation_m=3.6),
            Level(id="3F", elevation_m=6.8),
            Level(id="ROOF", elevation_m=10.0),
        ],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0), GridLine(label="C", coord_m=12.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=8.0)],
        ),
        columns=[
            # Stiff 650x650 columns on Grid 1 vs flexible 300x300 columns on Grid 2
            Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=650, depth_mm=650),
            Column(id="C2", grid="B-1", x_m=6.0, y_m=0.0, width_mm=650, depth_mm=650),
            Column(id="C3", grid="C-1", x_m=12.0, y_m=0.0, width_mm=650, depth_mm=650),
            Column(id="C4", grid="A-2", x_m=0.0, y_m=8.0, width_mm=300, depth_mm=300),
            Column(id="C5", grid="B-2", x_m=6.0, y_m=8.0, width_mm=300, depth_mm=300),
            Column(id="C6", grid="C-2", x_m=12.0, y_m=8.0, width_mm=300, depth_mm=300),
        ],
    )
    _build_package("04_torsional_irregular", p3, "Plan-asymmetric 3-storey RC building (650×650 stiff line vs 300×300 flexible line) verifying torsional irregularity (Delta_max/Delta_avg > 1.20), NSCP Eq. 208-18 Ax amplification, and extreme corner drift.")

    # 4. 03_irregular_5f (5-storey irregular RSA with tall ground story & asymmetric stiffness)
    p4 = ProjectState(
        project_info=_pi("BENCH-IRR-5F", "5-Storey Irregular RC Building (Dynamic RSA Benchmark)"),
        levels=[
            Level(id="BASE", elevation_m=0.0),
            Level(id="2F", elevation_m=4.5),
            Level(id="3F", elevation_m=7.5),
            Level(id="4F", elevation_m=10.5),
            Level(id="5F", elevation_m=13.5),
            Level(id="ROOF", elevation_m=16.5),
        ],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0), GridLine(label="C", coord_m=12.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=8.0)],
        ),
        columns=[
            Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=600, depth_mm=600),
            Column(id="C2", grid="B-1", x_m=6.0, y_m=0.0, width_mm=600, depth_mm=600),
            Column(id="C3", grid="C-1", x_m=12.0, y_m=0.0, width_mm=600, depth_mm=600),
            Column(id="C4", grid="A-2", x_m=0.0, y_m=8.0, width_mm=400, depth_mm=400),
            Column(id="C5", grid="B-2", x_m=6.0, y_m=8.0, width_mm=400, depth_mm=400),
            Column(id="C6", grid="C-2", x_m=12.0, y_m=8.0, width_mm=400, depth_mm=400),
        ],
    )
    p4.load_generation.seismic.use_response_spectrum = True
    _build_package("03_irregular_5f", p4, "5-storey vertically & torsionally irregular RC building (4.5 m tall ground story + asymmetric stiffness) verifying NSCP Sec. 208.5.3 Dynamic RSA CQC, >=90% modal mass participation, and automatic 100% irregular base-shear scaling.")

    # 5. 05_split_level_mezzanine
    p5 = ProjectState(
        project_info=_pi("BENCH-MEZZ-2F", "Split-Level Mezzanine RC Building Benchmark"),
        levels=[
            Level(id="BASE", elevation_m=0.0),
            Level(id="MEZZ", elevation_m=2.4),
            Level(id="2F", elevation_m=4.2),
            Level(id="ROOF", elevation_m=7.4),
        ],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=5.0), GridLine(label="C", coord_m=10.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=6.0)],
        ),
        columns=[
            Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=450, depth_mm=450),
            Column(id="C2", grid="B-1", x_m=5.0, y_m=0.0, width_mm=450, depth_mm=450),
            Column(id="C3", grid="C-1", x_m=10.0, y_m=0.0, width_mm=450, depth_mm=450),
            Column(id="C4", grid="A-2", x_m=0.0, y_m=6.0, width_mm=450, depth_mm=450),
            Column(id="C5", grid="B-2", x_m=5.0, y_m=6.0, width_mm=450, depth_mm=450),
            Column(id="C6", grid="C-2", x_m=10.0, y_m=6.0, width_mm=450, depth_mm=450),
        ],
    )
    p5.load_generation.seismic.use_response_spectrum = True
    _build_package("05_split_level_mezzanine", p5, "Split-level / mezzanine RC frame (MEZZ at +2.4 m, 2F at +4.2 m, ROOF at +7.4 m) testing irregular 100% RSA scaling, short-story stiffness contrast, and soft-story diagnostics.")

    # 6. 06_retaining_wall_foundation
    from backend.app.models import RetainingWallInput
    p6 = ProjectState(
        project_info=_pi("BENCH-RW-FTG", "Retaining Wall & Spread Foundation Benchmark"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.5), Level(id="ROOF", elevation_m=6.7)],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=5.5)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=5.0)],
        ),
        columns=[
            Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=400, depth_mm=400),
            Column(id="C2", grid="B-1", x_m=5.5, y_m=0.0, width_mm=400, depth_mm=400),
            Column(id="C3", grid="A-2", x_m=0.0, y_m=5.0, width_mm=400, depth_mm=400),
            Column(id="C4", grid="B-2", x_m=5.5, y_m=5.0, width_mm=400, depth_mm=400),
        ],
    )
    p6.soil_investigation.friction_angle_deg = 30.0
    p6.soil_investigation.allowable_bearing_kpa = 200.0
    p6.analysis_design.retaining_wall_inputs = [
        RetainingWallInput(wall_id="RW-01", retained_height_m=3.0, total_length_m=10.0, base_width_m=2.6)
    ]
    _build_package("06_retaining_wall_foundation", p6, "2-storey RC frame with spread footings (qa = 200 kPa) and 3.0 m cantilever retaining wall (phi = 30 deg, Rankine Ka = 0.333, Mononobe-Okabe Kae) for geotechnical & foundation validation.")


if __name__ == "__main__":
    main()
