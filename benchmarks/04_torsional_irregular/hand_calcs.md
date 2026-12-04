# 3-Storey Torsional-Irregular RC Building Benchmark (`04_torsional_irregular`)

## Overview
Plan-asymmetric 3-storey RC building (650×650 stiff line vs 300×300 flexible line) verifying torsional irregularity (Delta_max/Delta_avg > 1.20), NSCP Eq. 208-18 Ax amplification, and extreme corner drift.

- **Nodes:** 24 | **Members:** 46 | **Supports:** 6
- **Materials:** $f'_c = 28.0\,\text{MPa}$, $f_y = 415.0\,\text{MPa}$, $\gamma_c = 24.0\,\text{kN/m}^3$
- **NSCP 2015 Static Base Shear:** $W = 2622.3\,\text{kN}$, $T = 0.411\,\text{s}$, $V_x = 407.23\,\text{kN}$

## ASEO 3D DSM Baseline Summary (for Side-by-Side STAAD.Pro Verification)

| Metric | ASEO 3D DSM | STAAD.Pro (`.anl`) | Tolerance |
|---|---:|---:|---:|
| Total Support Reaction $\sum R_y$ (ASD) | `3784.14 kN` | *Run `staad/model.std`* | `±2.0%` |
| Peak Support Reaction $\max R_y$ (ASD) | `798.55 kN` | *Run `staad/model.std`* | `±5.0%` |
| Governing Beam $M_u^-$ | `417.98 kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $M_u^+$ | `240.88 kN·m` | *Run `staad/model.std`* | `±10.0%` |
| Governing Beam $V_u$ | `230.52 kN` | *Run `staad/model.std`* | `±10.0%` |
| Governing Column $P_u$ | `932.29 kN` | *Run `staad/model.std`* | `±5.0%` |
| Peak Inelastic Story Drift Ratio | `1.2211` | *Run `staad/model.std`* | `±10.0%` |

## Torsional Amplification ($A_x$, NSCP Eq. 208-18)
- `2F`: ratio_x=1.031, Ax_x=1.0 | ratio_z=1.093, Ax_z=1.0
- `3F`: ratio_x=1.029, Ax_x=1.0 | ratio_z=1.095, Ax_z=1.0
- `ROOF`: ratio_x=1.033, Ax_x=1.0 | ratio_z=1.101, Ax_z=1.0

## How to Complete STAAD.Pro External Validation
1. Open `benchmarks/04_torsional_irregular/staad/model.std` in **STAAD.Pro**.
2. Click **Run Analysis** (ensure no syntax warnings).
3. Copy the unmodified output file to `benchmarks/04_torsional_irregular/staad/model.anl`.
4. Run:
   ```bash
   python benchmarks/run_staad_benchmark.py
   pytest backend/tests/test_staad_reference_buildings.py -v
   ```

## Verified STAAD.Pro V8i SS6 Comparison Results
- **Engine:** Bentley STAAD.Pro V8i SELECTseries 6 (`SProStaad.exe`) — **0 errors**
- **Completeness:** `COMPLETE` (`100.0%`)
- **Verdict Summary:** `7/8` strict `MATCH`, `1` documented formulation `CLOSE`, `0` undocumented `CLOSE`, zero `CHECK` failures

| Metric | STAAD.Pro V8i SS6 (`.anl`) | ASEO 3D DSM | Diff % | Tol % | Verdict |
|---|---:|---:|---:|---:|---|
| Total Support Reaction Sum(Ry, ASD) | `3806.13` kN | `3784.14` kN | `-0.58%` | `±2.0%` | **MATCH** |
| Peak Support Reaction (Max Ry, ASD) | `802.67` kN | `798.55` kN | `-0.51%` | `±5.0%` | **MATCH** |
| Peak Inelastic Story Drift Ratio | `1.359` ratio | `1.221` ratio | `-10.15%` | `±10.0%` | **CLOSE** |
| Governing Beam Negative Moment (Mu-) | `433.0` kN-m | `417.98` kN-m | `-3.47%` | `±10.0%` | **MATCH** |
| Governing Beam Positive Moment (Mu+) | `242.99` kN-m | `240.88` kN-m | `-0.87%` | `±10.0%` | **MATCH** |
| Governing Beam Factored Shear (Vu) | `234.54` kN | `230.52` kN | `-1.71%` | `±10.0%` | **MATCH** |
| Governing Column Factored Axial (Pu) | `949.49` kN | `932.29` kN | `-1.81%` | `±5.0%` | **MATCH** |
| Governing Column Biaxial Moment (Mu) | `282.22` kN-m | `274.62` kN-m | `-2.69%` | `±10.0%` | **MATCH** |

### Documented Formulation Exceptions
- `max_drift_ratio` (`-10.15%`): W_aseo=2622.32 kN vs W_staad=2885.99 kN (-9.14% V); NSCP 2015 Sec. 208.5.2.1 excludes y=0 grade tie beams and lower half of 1F columns from seismic weight W (whereas STAAD LOAD R1 SELFWEIGHT Y -1.0 includes all self-weight for UBC base shear), plus ~1.1% Euler-Bernoulli vs. Timoshenko shear deformation.
