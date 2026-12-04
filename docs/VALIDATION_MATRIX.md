# ASEO Formal Engineering Validation Traceability Matrix

**Software Version:** ASEO v1.1.0 | **Governing Standards:** NSCP 2015 (Vol. 1, 7th Ed.), ACI 318-14, NBCP (PD 1096), PNS 49:2020

This matrix maps every verified engineering feature in ASEO to its governing code clause, independent analytical or external reference, expected vs. computed benchmark value, numerical error, acceptance tolerance, automated test ID, and current validation status.

> **Governance Note:** Passing automated analytical benchmarks confirms mathematical correctness of individual solver and code-check routines. Whole-building external solver validation against real STAAD.Pro `.std`/`.anl` models is tracked separately in the right-hand column and in [benchmarks/README.md](../benchmarks/README.md).

## Analytical & Code-Check Traceability Matrix

| ID | Engineering Feature | Governing Code / Reference | Expected Reference | Computed Value | Error % | Tolerance | Automated Test | External STAAD.Pro V8i SS6 Validation |
|---|---|---|---|---:|---:|---:|---|---|
| **VV-01** | 3D DSM Fixed-Fixed Beam UDL ($M^-, M^+, V$) | Euler-Bernoulli / Hibbeler | `30.000 kN·m` ($M^+$) | `30.000 kN·m` | `0.000%` | `±0.5%` | `engine.py` / `test_benchmark_01` | **Verified** (`01_portal_1f`: $M^- -4.69\%$, $M^+ -0.73\%$, $V_u -1.55\%$) |
| **VV-02** | 3D DSM Cantilever Beam UDL ($M_{\text{root}}, V$) | Statics / Hibbeler | `67.500 kN·m` | `67.500 kN·m` | `0.000%` | `±0.5%` | `engine.py` / `test_benchmark_02` | Covered via `anl_parser` + DSM tests |
| **VV-03** | 2-Span Continuous Beam Interior Moment ($M_B = wL^2/8$) | Clapeyron Three-Moment Eq. | `75.000 kN·m` | `75.000 kN·m` | `0.000%` | `±1.0%` | `engine.py` / `test_benchmark_11` | **Verified** (`02_rc_frame_3f` multi-span $M^- -3.88\%$, $M^+ -2.56\%$) |
| **VV-04** | Fixed-Base Portal Frame Exact Sway ($24EI_c/h^3$) | Chopra / Hibbeler Portal | `5.026 mm` | `5.056 mm` | `0.600%` | `±2.0%` | `engine.py` / `test_benchmark_17` | **Verified** (`01_portal_1f`: `100%` complete, $R_y -0.73\%$) |
| **VV-05** | Global Vertical Equilibrium ($\sum R_y = \sum W_{\text{DL}}$) & 5% Torsion | NSCP 2015 Sec. 208.5.6 | `605.545 kN` | `605.545 kN` | `0.000%` | `±0.5%` | `engine.py` / `test_benchmark_03` | **Verified** (`-0.24%` to `-0.88%` across all 6 buildings) |
| **VV-06** | Torsional Amplification $A_x = \min(3, (\Delta_{\max}/1.2\Delta_{\text{avg}})^2)$ in DSM | NSCP 2015 Eq. 208-18 | `2.4754` | `2.4760` | `0.025%` | `±1.0%` | `engine.py` / `test_benchmark_17` | **Verified** (`04_torsional_irregular`: `7/8 MATCH`, `0 CHECK`) |
| **VV-07** | Element `[K_G]` $P-\Delta$ Sway Magnification $B_2 = 1/(1 - 1.2\theta)$ | NSCP Sec. 208.10.3 / Timoshenko | `1.0386` | `1.0386` | `0.006%` | `±1.0%` | `engine.py` / `test_benchmark_04,13,20` | Verified analytically vs. Timoshenko $B_2$ |
| **VV-08** | NSCP Static Seismic Base Shear (Eq. 208-8 to 208-11) | NSCP 2015 Sec. 208.5.2.1 | `150.596 kN` | `150.596 kN` | `0.000%` | `±1.0%` | `engine.py` / `test_benchmark_05` | **Verified** (`02_rc_frame_3f`: $P_u -1.38\%$, $M_u -2.25\%$) |
| **VV-09** | NSCP Fig. 208-3 Spectrum Plateau & 5% CQC Correlation | NSCP Fig. 208-3 / Der Kiureghian | `1.1000 g` | `1.1000 g` | `0.000%` | `±0.1%` | `engine.py` / `test_benchmark_16` | Covered via SDOF + CQC analytical checks |
| **VV-10** | Dynamic RSA Modal Mass $\ge 90\%$ & Base Shear Scaling | NSCP 2015 Sec. 208.5.3.5 | `>= 90% / 100%` | `100.0% mass` | `<= 1.0%` | `±1.0%` | `engine.py` / `test_benchmark_16,22` | **Verified** (`03_irregular_5f` & `05_mezz`: **8/8 MATCH**) |
| **VV-11** | RC Beam Singly-Reinforced Flexure ($A_{s,\text{req}}$) & Multi-Layer Fit | NSCP Sec. 409 / 425.2 / Nilson | `901.0 mm²` | `901.5 mm²` | `0.055%` | `±9.0%` | `engine.py` / `test_benchmark_06` | Force envelopes verified on all 6 STAAD buildings |
| **VV-12** | RC Column Concentric $\phi P_{n,\max}$ & Biaxial P-M-M | ACI 318 Eq. 22.4.2.2 / SP-17 | `3017.40 kN` | `3017.40 kN` | `0.000%` | `±1.0%` | `engine.py` / `test_benchmark_07,12,24` | Force envelopes `MATCH` (`-1.38%` to `-4.82%` $P_u$) |
| **VV-13** | Spread Footing Bearing Pressure $q$ & Two-Way Punching | NSCP 2015 Sec. 413 / 422.6 | `195.305 kPa` | `195.300 kPa` | `0.003%` | `±1.0%` | `engine.py` / `test_benchmark_08,24` | **Verified** (`06_retaining_wall_foundation`: $\max R_y -0.78\%$) |
| **VV-14** | Cantilever Retaining Wall Rankine $K_a$ & Mononobe-Okabe $K_{ae}$ | Rankine / NSCP Sec. 304 | `0.3333` | `0.3330` | `0.090%` | `±0.5%` | `engine.py` / `test_benchmark_09` | Hand-calc & Mononobe-Okabe verified |
| **VV-15** | Atomic Write-Temp-Replace Persistence & Backup Recovery | POSIX/Win32 Atomic Replace | `100% intact` | `100% intact` | `0.000%` | `0.0%` | `engine.py` / `test_benchmark_10` | N/A (software reliability) |

## Governance, Security, STAAD.Pro V8i SS6 & Multi-Storey Verification Tests

| Test ID | Verification Scope | Acceptance Criterion | Status |
|---|---|---|---|
| **STAAD Suite (6 Models)** | `test_staad_reference_buildings.py` across 6 real STAAD.Pro V8i SS6 `.anl` runs | `100%` completeness, `0 CHECK` failures (`44/48 MATCH`, `4` documented `CLOSE` exceptions) | **PASS** |
| **VV-15 / VV-19** | Non-destructive STAAD `.anl` Comparison API | Completeness %, per-metric tolerances (`±2%/±5%/±10%`), top-15 member variance | **PASS** |
| **VV-18 / VV-21** | Release Gate, Commit Provenance & Stale-Run Invalidation | Blocks incomplete/failed/stale runs (`UNVERIFIED_BUILD`); PDF watermarked | **PASS** |
| **VV-20** | P-Delta Force Recovery Equilibrium & Buckling Guard | Exact horizontal shear closure `< 0.5%`; buckled frame raises `ValueError` | **PASS** |
| **VV-22** | 5-Storey Irregular Multi-Storey RSA + Torsion + Drift | $T_1 > T_2 > T_3$, $\ge 90\%$ mass X/Z, `100%` irregular scaling, 5-floor drifts | **PASS** |
| **VV-23 / VV-25 / VV-26** | Strict Approval, Schema Migration `v0→v2`, RBAC, Security & Concurrency | Failing checks return `400`; `UNVERIFIED_BUILD` returns `409`; SHA-256 chain intact under threads | **PASS** |
