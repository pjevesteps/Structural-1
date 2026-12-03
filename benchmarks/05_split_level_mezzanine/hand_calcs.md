# Split-Level Mezzanine RC Building Benchmark (`05_split_level_mezzanine`)

## Overview
Split-level / mezzanine RC frame (MEZZ at +2.4 m, 2F at +4.2 m, ROOF at +7.4 m) testing irregular 100% RSA scaling, short-story stiffness contrast, and soft-story diagnostics.

- **Nodes:** 24 | **Members:** 46 | **Supports:** 6
- **Materials:** $f'_c = 28.0\,\text{MPa}$, $f_y = 415.0\,\text{MPa}$, $\gamma_c = 24.0\,\text{kN/m}^3$
- **NSCP 2015 Static Base Shear:** $W = 1597.5\,\text{kN}$, $T = 0.328\,\text{s}$, $V_x = 248.08\,\text{kN}$

## ASEO 3D DSM Baseline Summary (for Side-by-Side STAAD.Pro Verification)

| Metric | ASEO 3D DSM | STAAD.Pro (`.anl`) | Tolerance |
|---|---:|---:|---:|
| Total Support Reaction $\sum R_y$ (ASD) | `2268.46 kN` | *Run `staad/model.std`* | `±2.0%` |
| Peak Support Reaction $\max R_y$ (ASD) | `478.25 kN` | *Run `staad/model.std`* | `±5.0%` |
| Governing Beam $M_u^-$ | `154.14 kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $M_u^+$ | `76.16 kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $V_u$ | `109.40 kN` | *Run `staad/model.std`* | `±10.0%` |
| Governing Column $P_u$ | `553.56 kN` | *Run `staad/model.std`* | `±5.0%` |
| Peak Inelastic Story Drift Ratio | `0.4845` | *Run `staad/model.std`* | `±10.0%` |

## Torsional Amplification ($A_x$, NSCP Eq. 208-18)
- `MEZZ`: ratio_x=1.036, Ax_x=1.0 | ratio_z=1.09, Ax_z=1.0
- `2F`: ratio_x=1.035, Ax_x=1.0 | ratio_z=1.088, Ax_z=1.0
- `ROOF`: ratio_x=1.046, Ax_x=1.0 | ratio_z=1.097, Ax_z=1.0

## How to Complete STAAD.Pro External Validation
1. Open `benchmarks/05_split_level_mezzanine/staad/model.std` in **STAAD.Pro**.
2. Click **Run Analysis** (ensure no syntax warnings).
3. Copy the unmodified output file to `benchmarks/05_split_level_mezzanine/staad/model.anl`.
4. Run:
   ```bash
   python benchmarks/run_staad_benchmark.py
   pytest backend/tests/test_staad_reference_buildings.py -v
   ```
