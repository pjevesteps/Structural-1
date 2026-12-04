# 5-Storey Irregular RC Building (Dynamic RSA Benchmark) (`03_irregular_5f`)

## Overview
5-storey vertically & torsionally irregular RC building (4.5 m tall ground story + asymmetric stiffness) verifying NSCP Sec. 208.5.3 Dynamic RSA CQC, >=90% modal mass participation, and automatic 100% irregular base-shear scaling.

- **Nodes:** 36 | **Members:** 72 | **Supports:** 6
- **Materials:** $f'_c = 28.0\,\text{MPa}$, $f_y = 415.0\,\text{MPa}$, $\gamma_c = 24.0\,\text{kN/m}^3$
- **NSCP 2015 Static Base Shear:** $W = 5052.2\,\text{kN}$, $T = 0.599\,\text{s}$, $V_x = 784.57\,\text{kN}$

## ASEO 3D DSM Baseline Summary (for Side-by-Side STAAD.Pro Verification)

| Metric | ASEO 3D DSM | STAAD.Pro (`.anl`) | Tolerance |
|---|---:|---:|---:|
| Total Support Reaction $\sum R_y$ (ASD) | `7495.51 kN` | *Run `staad/model.std`* | `±2.0%` |
| Peak Support Reaction $\max R_y$ (ASD) | `1547.11 kN` | *Run `staad/model.std`* | `±5.0%` |
| Governing Beam $M_u^-$ | `635.64 kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $M_u^+$ | `303.84 kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $V_u$ | `282.22 kN` | *Run `staad/model.std`* | `±10.0%` |
| Governing Column $P_u$ | `1906.11 kN` | *Run `staad/model.std`* | `±5.0%` |
| Peak Inelastic Story Drift Ratio | `2.7656` | *Run `staad/model.std`* | `±10.0%` |

## Torsional Amplification ($A_x$, NSCP Eq. 208-18)
- `2F`: ratio_x=1.03, Ax_x=1.0 | ratio_z=1.092, Ax_z=1.0
- `3F`: ratio_x=1.028, Ax_x=1.0 | ratio_z=1.094, Ax_z=1.0
- `4F`: ratio_x=1.027, Ax_x=1.0 | ratio_z=1.095, Ax_z=1.0
- `5F`: ratio_x=1.026, Ax_x=1.0 | ratio_z=1.095, Ax_z=1.0
- `ROOF`: ratio_x=1.028, Ax_x=1.0 | ratio_z=1.097, Ax_z=1.0

## How to Complete STAAD.Pro External Validation
1. Open `benchmarks/03_irregular_5f/staad/model.std` in **STAAD.Pro**.
2. Click **Run Analysis** (ensure no syntax warnings).
3. Copy the unmodified output file to `benchmarks/03_irregular_5f/staad/model.anl`.
4. Run:
   ```bash
   python benchmarks/run_staad_benchmark.py
   pytest backend/tests/test_staad_reference_buildings.py -v
   ```

## Verified STAAD.Pro V8i SS6 Comparison Results
- **Engine:** Bentley STAAD.Pro V8i SELECTseries 6 (`SProStaad.exe`) — **0 errors**
- **Completeness:** `COMPLETE` (`100.0%`)
- **Verdict Summary:** `8/8` strict `MATCH`, `0` documented formulation `CLOSE`, `0` undocumented `CLOSE`, zero `CHECK` failures

| Metric | STAAD.Pro V8i SS6 (`.anl`) | ASEO 3D DSM | Diff % | Tol % | Verdict |
|---|---:|---:|---:|---:|---|
| Total Support Reaction Sum(Ry, ASD) | `7545.73` kN | `7495.51` kN | `-0.67%` | `±2.0%` | **MATCH** |
| Peak Support Reaction (Max Ry, ASD) | `1558.0` kN | `1547.11` kN | `-0.70%` | `±5.0%` | **MATCH** |
| Peak Inelastic Story Drift Ratio | `2.966` ratio | `2.766` ratio | `-6.74%` | `±10.0%` | **MATCH** |
| Governing Beam Negative Moment (Mu-) | `658.92` kN-m | `635.64` kN-m | `-3.53%` | `±10.0%` | **MATCH** |
| Governing Beam Positive Moment (Mu+) | `294.54` kN-m | `303.84` kN-m | `+3.16%` | `±10.0%` | **MATCH** |
| Governing Beam Factored Shear (Vu) | `288.25` kN | `282.22` kN | `-2.09%` | `±10.0%` | **MATCH** |
| Governing Column Factored Axial (Pu) | `1941.43` kN | `1906.11` kN | `-1.82%` | `±5.0%` | **MATCH** |
| Governing Column Biaxial Moment (Mu) | `484.89` kN-m | `472.55` kN-m | `-2.54%` | `±10.0%` | **MATCH** |
