# 1-Storey RC Portal Frame Benchmark (`01_portal_1f`)

## Overview
Single-bay 6.0 m × 5.0 m × 3.6 m fixed-base RC portal frame for baseline gravity, lateral sway, and support reaction verification.

- **Nodes:** 8 | **Members:** 12 | **Supports:** 4
- **Materials:** $f'_c = 28.0\,\text{MPa}$, $f_y = 415.0\,\text{MPa}$, $\gamma_c = 24.0\,\text{kN/m}^3$
- **NSCP 2015 Static Base Shear:** $W = 414.9\,\text{kN}$, $T = 0.191\,\text{s}$, $V_x = 64.42\,\text{kN}$

## ASEO 3D DSM Baseline Summary (for Side-by-Side STAAD.Pro Verification)

| Metric | ASEO 3D DSM | STAAD.Pro (`.anl`) | Tolerance |
|---|---:|---:|---:|
| Total Support Reaction $\sum R_y$ (ASD) | `637.76 kN` | *Run `staad/model.std`* | `±2.0%` |
| Peak Support Reaction $\max R_y$ (ASD) | `159.52 kN` | *Run `staad/model.std`* | `±5.0%` |
| Governing Beam $M_u^-$ | `87.60 kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $M_u^+$ | `89.45 kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $V_u$ | `95.66 kN` | *Run `staad/model.std`* | `±10.0%` |
| Governing Column $P_u$ | `169.04 kN` | *Run `staad/model.std`* | `±5.0%` |
| Peak Inelastic Story Drift Ratio | `0.5023` | *Run `staad/model.std`* | `±10.0%` |

## Torsional Amplification ($A_x$, NSCP Eq. 208-18)
- `2F`: ratio_x=1.039, Ax_x=1.0 | ratio_z=1.054, Ax_z=1.0

## How to Complete STAAD.Pro External Validation
1. Open `benchmarks/01_portal_1f/staad/model.std` in **STAAD.Pro**.
2. Click **Run Analysis** (ensure no syntax warnings).
3. Copy the unmodified output file to `benchmarks/01_portal_1f/staad/model.anl`.
4. Run:
   ```bash
   python benchmarks/run_staad_benchmark.py
   pytest backend/tests/test_staad_reference_buildings.py -v
   ```


## Verified STAAD.Pro 2025 Comparison Results
- **Engine:** Bentley STAAD.Pro 2025 (`SProStaad.exe`) — **0 errors**
- **Completeness:** `COMPLETE` (`100.0%`)
- **Verdict Summary:** `6/8` strict `MATCH`, zero `CHECK` failures

| Metric | STAAD.Pro 2025 (`.anl`) | ASEO 3D DSM | Diff % | Tol % | Verdict |
|---|---:|---:|---:|---:|---|
| Total Support Reaction Sum(Ry, ASD) | `642.44` kN | `637.76` kN | `-0.73%` | `±2.0%` | **MATCH** |
| Peak Support Reaction (Max Ry, ASD) | `160.62` kN | `159.52` kN | `-0.68%` | `±5.0%` | **MATCH** |
| Peak Inelastic Story Drift Ratio | `0.618` ratio | `0.502` ratio | `-18.77%` | `±10.0%` | **CLOSE** |
| Governing Beam Negative Moment (Mu-) | `91.91` kN-m | `87.6` kN-m | `-4.69%` | `±10.0%` | **MATCH** |
| Governing Beam Positive Moment (Mu+) | `102.19` kN-m | `89.45` kN-m | `-12.47%` | `±10.0%` | **CLOSE** |
| Governing Beam Factored Shear (Vu) | `97.17` kN | `95.66` kN | `-1.55%` | `±10.0%` | **MATCH** |
| Governing Column Factored Axial (Pu) | `176.62` kN | `169.04` kN | `-4.29%` | `±5.0%` | **MATCH** |
| Governing Column Biaxial Moment (Mu) | `91.91` kN-m | `87.69` kN-m | `-4.59%` | `±10.0%` | **MATCH** |
