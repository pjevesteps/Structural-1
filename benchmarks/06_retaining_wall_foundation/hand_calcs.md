# Retaining Wall & Spread Foundation Benchmark (`06_retaining_wall_foundation`)

## Overview
2-storey RC frame with spread footings (qa = 200 kPa) and 3.0 m cantilever retaining wall (phi = 30 deg, Rankine Ka = 0.333, Mononobe-Okabe Kae) for geotechnical & foundation validation.

- **Nodes:** 12 | **Members:** 20 | **Supports:** 4
- **Materials:** $f'_c = 28.0\,\text{MPa}$, $f_y = 415.0\,\text{MPa}$, $\gamma_c = 24.0\,\text{kN/m}^3$
- **NSCP 2015 Static Base Shear:** $W = 477.7\,\text{kN}$, $T = 0.304\,\text{s}$, $V_x = 74.18\,\text{kN}$

## ASEO 3D DSM Baseline Summary (for Side-by-Side STAAD.Pro Verification)

| Metric | ASEO 3D DSM | STAAD.Pro (`.anl`) | Tolerance |
|---|---:|---:|---:|
| Total Support Reaction $\sum R_y$ (ASD) | `718.96 kN` | *Run `staad/model.std`* | `±2.0%` |
| Peak Support Reaction $\max R_y$ (ASD) | `179.92 kN` | *Run `staad/model.std`* | `±5.0%` |
| Governing Beam $M_u^-$ | `95.51 kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $M_u^+$ | `58.02 kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $V_u$ | `87.85 kN` | *Run `staad/model.std`* | `±10.0%` |
| Governing Column $P_u$ | `197.18 kN` | *Run `staad/model.std`* | `±5.0%` |
| Peak Inelastic Story Drift Ratio | `0.3758` | *Run `staad/model.std`* | `±10.0%` |

## Torsional Amplification ($A_x$, NSCP Eq. 208-18)
- `2F`: ratio_x=1.042, Ax_x=1.0 | ratio_z=1.048, Ax_z=1.0
- `ROOF`: ratio_x=1.049, Ax_x=1.0 | ratio_z=1.053, Ax_z=1.0

## How to Complete STAAD.Pro External Validation
1. Open `benchmarks/06_retaining_wall_foundation/staad/model.std` in **STAAD.Pro**.
2. Click **Run Analysis** (ensure no syntax warnings).
3. Copy the unmodified output file to `benchmarks/06_retaining_wall_foundation/staad/model.anl`.
4. Run:
   ```bash
   python benchmarks/run_staad_benchmark.py
   pytest backend/tests/test_staad_reference_buildings.py -v
   ```
