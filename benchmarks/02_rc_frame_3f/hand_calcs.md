# 3-Storey Regular RC SMRF Building Benchmark (`02_rc_frame_3f`)

## Overview
Regular 2×2 bay, 3-storey RC SMRF building (11.0 m × 9.0 m, H = 9.9 m) for multi-storey gravity equilibrium, NSCP static base shear, member envelopes, and drift validation.

- **Nodes:** 36 | **Members:** 75 | **Supports:** 9
- **Materials:** $f'_c = 28.0\,\text{MPa}$, $f_y = 415.0\,\text{MPa}$, $\gamma_c = 24.0\,\text{kN/m}^3$
- **NSCP 2015 Static Base Shear:** $W = 2428.0\,\text{kN}$, $T = 0.408\,\text{s}$, $V_x = 377.06\,\text{kN}$

## ASEO 3D DSM Baseline Summary (for Side-by-Side STAAD.Pro Verification)

| Metric | ASEO 3D DSM | STAAD.Pro (`.anl`) | Tolerance |
|---|---:|---:|---:|
| Total Support Reaction $\sum R_y$ (ASD) | `3541.83 kN` | *Run `staad/model.std`* | `±2.0%` |
| Peak Support Reaction $\max R_y$ (ASD) | `568.63 kN` | *Run `staad/model.std`* | `±5.0%` |
| Governing Beam $M_u^-$ | `152.67 kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $M_u^+$ | `62.35 kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $V_u$ | `104.62 kN` | *Run `staad/model.std`* | `±10.0%` |
| Governing Column $P_u$ | `630.80 kN` | *Run `staad/model.std`* | `±5.0%` |
| Peak Inelastic Story Drift Ratio | `0.9368` | *Run `staad/model.std`* | `±10.0%` |

## Torsional Amplification ($A_x$, NSCP Eq. 208-18)
- `2F`: ratio_x=1.062, Ax_x=1.0 | ratio_z=1.077, Ax_z=1.0
- `3F`: ratio_x=1.063, Ax_x=1.0 | ratio_z=1.075, Ax_z=1.0
- `ROOF`: ratio_x=1.069, Ax_x=1.0 | ratio_z=1.078, Ax_z=1.0

## How to Complete STAAD.Pro External Validation
1. Open `benchmarks/02_rc_frame_3f/staad/model.std` in **STAAD.Pro**.
2. Click **Run Analysis** (ensure no syntax warnings).
3. Copy the unmodified output file to `benchmarks/02_rc_frame_3f/staad/model.anl`.
4. Run:
   ```bash
   python benchmarks/run_staad_benchmark.py
   pytest backend/tests/test_staad_reference_buildings.py -v
   ```
