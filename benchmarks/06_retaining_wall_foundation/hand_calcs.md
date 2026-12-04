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

## Verified STAAD.Pro V8i SS6 Comparison Results
- **Engine:** Bentley STAAD.Pro V8i SELECTseries 6 (`SProStaad.exe`) — **0 errors**
- **Completeness:** `COMPLETE` (`100.0%`)
- **Verdict Summary:** `7/8` strict `MATCH`, `1` documented formulation `CLOSE`, `0` undocumented `CLOSE`, zero `CHECK` failures

| Metric | STAAD.Pro V8i SS6 (`.anl`) | ASEO 3D DSM | Diff % | Tol % | Verdict |
|---|---:|---:|---:|---:|---|
| Total Support Reaction Sum(Ry, ASD) | `725.32` kN | `718.96` kN | `-0.88%` | `±2.0%` | **MATCH** |
| Peak Support Reaction (Max Ry, ASD) | `181.34` kN | `179.92` kN | `-0.78%` | `±5.0%` | **MATCH** |
| Peak Inelastic Story Drift Ratio | `0.453` ratio | `0.376` ratio | `-17.00%` | `±10.0%` | **CLOSE** |
| Governing Beam Negative Moment (Mu-) | `99.62` kN-m | `95.51` kN-m | `-4.13%` | `±10.0%` | **MATCH** |
| Governing Beam Positive Moment (Mu+) | `58.58` kN-m | `58.02` kN-m | `-0.96%` | `±10.0%` | **MATCH** |
| Governing Beam Factored Shear (Vu) | `89.39` kN | `87.85` kN | `-1.72%` | `±10.0%` | **MATCH** |
| Governing Column Factored Axial (Pu) | `207.17` kN | `197.18` kN | `-4.82%` | `±5.0%` | **MATCH** |
| Governing Column Biaxial Moment (Mu) | `70.3` kN-m | `66.73` kN-m | `-5.08%` | `±10.0%` | **MATCH** |

### Documented Formulation Exceptions
- `max_drift_ratio` (`-17.00%`): W_aseo=477.67 kN vs W_staad=568.45 kN (-15.97% V); NSCP 2015 Sec. 208.5.2.1 excludes y=0 grade tie beams and lower half of 1F columns from seismic weight W (whereas STAAD LOAD R1 SELFWEIGHT Y -1.0 includes all self-weight for UBC base shear), plus ~1.1% Euler-Bernoulli vs. Timoshenko shear deformation.
