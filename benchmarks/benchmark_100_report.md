# ASEO v1.2.0 — 100-Model Structural V&V Benchmark Report

- **ASEO Version:** `1.2.0`
- **Git Commit:** `b16105f` (`dirty`)
- **Generated (UTC):** `2026-12-10T00:25:41.769288+00:00`
- **OS / Platform:** `Windows-11-10.0.26200-SP0`
- **Total Runtime:** `138.65 s`
- **Environment:** Python `3.15.2`, NumPy `2.5.5`, SciPy `1.18.1`, PyNiteFEA `3.2.2`

## Per-Tier Scorecard

| Tier | Reference | Models | PASS | CLOSE | FAIL | PENDING_STAAD_ANL | Max Error |
|---|---|---:|---:|---:|---:|---:|---:|
| Tier 1 | Closed-Form Analytical / NSCP 2015 | 30 | **30** | 0 | 0 | 0 | `0.1032%` |
| Tier 2 | PyNiteFEA 3D Frame Solver | 55 | **55** | 0 | 0 | 0 | `0.0463%` |
| Tier 3 | Bentley STAAD.Pro V8i SS6 / 2025 | 15 | **9** | 6 | 0 | 0 | `18.77%` |
| **Total** | **All 3 Tiers** | **100** | **94** | **6** | **0** | **0** | — |

## Max Error Per Metric (Tier 2 PyNite & Tier 3 STAAD)

| Tier | Metric | Max |Diff %| |
|---|---|---:|
| Tier 2 (PyNite) | Beam Max Mu+ | `0.0000%` |
| Tier 2 (PyNite) | Beam Max Mu- | `0.0000%` |
| Tier 2 (PyNite) | Beam Max Vu | `0.0000%` |
| Tier 2 (PyNite) | Col Max Mux | `0.0000%` |
| Tier 2 (PyNite) | Col Max Muy | `0.0000%` |
| Tier 2 (PyNite) | Col Max Pu | `0.0000%` |
| Tier 2 (PyNite) | DL Sum Reaction Ry | `0.0000%` |
| Tier 2 (PyNite) | Max DL Vert Disp |dy| | `0.0000%` |
| Tier 2 (PyNite) | Max LRFD Support Pu | `0.0011%` |
| Tier 2 (PyNite) | Max LRFD Support V | `0.0463%` |
| Tier 2 (PyNite) | Max WX+ Horiz Disp | `0.0000%` |
| Tier 2 (PyNite) | Max WZ+ Horiz Disp | `0.0000%` |
| Tier 3 (STAAD.Pro) | Governing Beam Factored Shear (Vu) | `2.2500%` |
| Tier 3 (STAAD.Pro) | Governing Beam Negative Moment (Mu-) | `4.6900%` |
| Tier 3 (STAAD.Pro) | Governing Beam Positive Moment (Mu+) | `11.2300%` |
| Tier 3 (STAAD.Pro) | Governing Column Biaxial Moment (Mu) | `8.6400%` |
| Tier 3 (STAAD.Pro) | Governing Column Factored Axial (Pu) | `1.3000%` |
| Tier 3 (STAAD.Pro) | Peak Inelastic Story Drift Ratio | `18.7700%` |
| Tier 3 (STAAD.Pro) | Peak Support Reaction (Max Ry, ASD) | `0.8800%` |
| Tier 3 (STAAD.Pro) | Total Support Reaction Sum(Ry, ASD) | `1.1500%` |

## Discrepancy & Pending Tracker Register

| Model ID | Tier | Name | Severity | Details |
|---|---:|---|---|---|
| `T3-01` | 3 | 01_portal_1f | `DOCUMENTED_CLOSE` | Peak Inelastic Story Drift Ratio (-18.77%): W_aseo=414.85 kN vs W_staad=504.23 kN (-17.72% V); NSCP 2015 Sec. 208.5.2.1 excludes y=0 grade tie beams and lower half of 1F columns from seismic weight W (whereas STAAD LOAD R1 SELFWEIGHT Y -1.0 includes all self-weight for UBC base shear), plus ~1.1% Euler-Bernoulli vs. Timoshenko shear deformation. |
| `T3-02` | 3 | 02_rc_frame_3f | `DOCUMENTED_CLOSE` | Peak Inelastic Story Drift Ratio (-10.25%): W_aseo=2428.01 kN vs W_staad=2679.95 kN (-9.40% V); NSCP 2015 Sec. 208.5.2.1 excludes y=0 grade tie beams and lower half of 1F columns from seismic weight W (whereas STAAD LOAD R1 SELFWEIGHT Y -1.0 includes all self-weight for UBC base shear), plus ~1.1% Euler-Bernoulli vs. Timoshenko shear deformation. |
| `T3-04` | 3 | 04_torsional_irregular | `DOCUMENTED_CLOSE` | Peak Inelastic Story Drift Ratio (-10.15%): W_aseo=2622.32 kN vs W_staad=2885.99 kN (-9.14% V); NSCP 2015 Sec. 208.5.2.1 excludes y=0 grade tie beams and lower half of 1F columns from seismic weight W (whereas STAAD LOAD R1 SELFWEIGHT Y -1.0 includes all self-weight for UBC base shear), plus ~1.1% Euler-Bernoulli vs. Timoshenko shear deformation. |
| `T3-06` | 3 | 06_retaining_wall_foundation | `DOCUMENTED_CLOSE` | Peak Inelastic Story Drift Ratio (-17.00%): W_aseo=477.67 kN vs W_staad=568.45 kN (-15.97% V); NSCP 2015 Sec. 208.5.2.1 excludes y=0 grade tie beams and lower half of 1F columns from seismic weight W (whereas STAAD LOAD R1 SELFWEIGHT Y -1.0 includes all self-weight for UBC base shear), plus ~1.1% Euler-Bernoulli vs. Timoshenko shear deformation. |
| `T3-13` | 3 | 13_setback_tower_5f | `DOCUMENTED_CLOSE` | Governing Beam Positive Moment (Mu+) (+11.23%): Setback-transfer beam positive moment reversal (+11.23% conservative ASEO vs STAAD under governing 1.464 DL + EZ + 0.5 LL with Euler-Bernoulli vs. Timoshenko shear stiffness and flexible vs. rigid roof diaphragm at setback; 7/8 other metrics match within tolerance). |
| `T3-14` | 3 | 14_hybrid_releases_cantilever_2f | `DOCUMENTED_CLOSE` | Peak Inelastic Story Drift Ratio (-11.55%): W_aseo=1287.16 kN vs W_staad=1333.77 kN (-3.49% V) plus Euler-Bernoulli vs. Timoshenko shear deformation on pinned-beam 2-storey frame (7/8 force & reaction metrics match within 0.01%-0.26%). |

## Full 100-Model Benchmark Register

| ID | Tier | Category | Model | Status | Max Error | Notes |
|---|---:|---|---|---|---:|---|
| `T1-01` | 1 | Analytical Beams | Cantilever Beam — Full UDL | **PASS** | `0.0000%` |  |
| `T1-02` | 1 | Analytical Beams | Cantilever Column — Tip Point Load | **PASS** | `0.0000%` |  |
| `T1-03` | 1 | Analytical Beams | Simply Supported Beam — Full UDL | **PASS** | `0.0000%` |  |
| `T1-04` | 1 | Analytical Beams | Fixed-Fixed Beam — Full UDL | **PASS** | `0.0000%` |  |
| `T1-05` | 1 | Analytical Beams | Propped Cantilever Beam — Full UDL | **PASS** | `0.0000%` |  |
| `T1-06` | 1 | Analytical Beams | 2-Span Continuous Beam — Equal UDL | **PASS** | `0.0000%` |  |
| `T1-07` | 1 | Analytical Beams | 3-Span Continuous Beam — Equal UDL | **PASS** | `0.0000%` |  |
| `T1-08` | 1 | Analytical Beams | 4-Span Continuous Beam — Equal UDL | **PASS** | `0.0099%` |  |
| `T1-09` | 1 | Analytical Beams | Simply Supported Triangular Load — Exact M+ | **PASS** | `0.0000%` |  |
| `T1-10` | 1 | Analytical Beams | Simply Supported Partial UDL [1m, 4m] | **PASS** | `0.0000%` |  |
| `T1-11` | 1 | Analytical Beams | Simply Supported Sym. Trapezoidal Load | **PASS** | `0.0000%` |  |
| `T1-12` | 1 | Analytical Beams | Fixed-Fixed Beam — Sym. Partial UDL | **PASS** | `0.0000%` |  |
| `T1-13` | 1 | Analytical Frames | 2D Fixed-Base Portal Frame — Lateral Sway | **PASS** | `0.0000%` |  |
| `T1-14` | 1 | Analytical Frames | 2D Pinned-Base Portal Frame — Sway & Moment | **PASS** | `0.0000%` |  |
| `T1-15` | 1 | Analytical Frames | 3D 1-Storey 4-Column Equilibrium | **PASS** | `0.0194%` |  |
| `T1-16` | 1 | Analytical Frames | Second-Order P-Delta Cantilever Sway | **PASS** | `0.0093%` |  |
| `T1-17` | 1 | Analytical Frames | Sway Mechanism Detection (DSM Diagnostics) | **PASS** | `0.0000%` | status=MECHANISM_DETECTED |
| `T1-18` | 1 | Analytical Frames | All-Released 3D Truss Joint Stabilization | **PASS** | `0.0000%` | status=STABILIZED_ROTATIONAL_DOF |
| `T1-19` | 1 | Analytical Foundations | Retaining Wall Earth & Seismic Coeffs | **PASS** | `0.1032%` |  |
| `T1-20` | 1 | Analytical Foundations | Retaining Wall Stem Moment (Ka vs K0) | **PASS** | `0.0000%` |  |
| `T1-21` | 1 | Analytical Foundations | Retaining Wall Rebar Ladder & As_prov Check | **PASS** | `0.0000%` | 20mm @ 125mm o.c.; 25mm @ 100mm o.c. |
| `T1-22` | 1 | Analytical Foundations | Retaining Wall Base Slab & Soil qa Inheritance | **PASS** | `0.0000%` |  |
| `T1-23` | 1 | Analytical Foundations | Isolated Spread Footing Bearing & Punching | **PASS** | `0.0845%` |  |
| `T1-24` | 1 | Analytical Foundations | Combined Footing Centroid & Equilibrium | **PASS** | `0.0000%` |  |
| `T1-25` | 1 | Analytical RC Design | RC Beam Whitney Stress Block Flexure | **PASS** | `0.0032%` |  |
| `T1-26` | 1 | Analytical RC Design | RC Beam Transverse Shear (Vc + Vs) | **PASS** | `0.0000%` |  |
| `T1-27` | 1 | Analytical RC Design | Mixed Corner Bars & NSCP Spacing Limit | **PASS** | `0.0000%` |  |
| `T1-28` | 1 | Analytical RC Design | RC Column Axial & P-M Envelope Anchors | **PASS** | `0.0000%` |  |
| `T1-29` | 1 | Analytical RC Design | RC Column Biaxial P-M-M & Min Bar Floor | **PASS** | `0.0000%` |  |
| `T1-30` | 1 | Analytical Modal RSA | 2-DOF Modal Periods & NSCP 2015 RSA CQC | **PASS** | `0.0200%` |  |
| `T2-01` | 2 | PyNite Bare Regular | 1F 1x1 Portal Regular | **PASS** | `0.0034%` | nodes=8, members=8, slabs=0 |
| `T2-02` | 2 | PyNite Bare Regular | 1F 2x1 Frame Pinned Base | **PASS** | `0.0291%` | nodes=12, members=13, slabs=0 |
| `T2-03` | 2 | PyNite Bare Regular | 2F 2x2 Symmetric Regular | **PASS** | `0.0424%` | nodes=27, members=42, slabs=0 |
| `T2-04` | 2 | PyNite Bare Regular | 2F 2x2 Rotated Columns 90d | **PASS** | `0.0046%` | nodes=27, members=42, slabs=0 |
| `T2-05` | 2 | PyNite Bare Regular | 2F 3x2 Unequal Bays | **PASS** | `0.0463%` | nodes=36, members=58, slabs=0 |
| `T2-06` | 2 | PyNite Bare Regular | 3F 2x2 Uncracked Stiffness | **PASS** | `0.0005%` | nodes=36, members=63, slabs=0 |
| `T2-07` | 2 | PyNite Bare Regular | 3F 2x3 Rotated Columns 30d | **PASS** | `0.0238%` | nodes=48, members=87, slabs=0 |
| `T2-08` | 2 | PyNite Bare Regular | 3F 3x3 Commercial Grid | **PASS** | `0.0267%` | nodes=64, members=120, slabs=0 |
| `T2-09` | 2 | PyNite Bare Regular | 3F 1x3 Long Corridor | **PASS** | `0.0041%` | nodes=32, members=54, slabs=0 |
| `T2-10` | 2 | PyNite Bare Regular | 4F 2x2 High Strength fc=42 | **PASS** | `0.0043%` | nodes=45, members=84, slabs=0 |
| `T2-11` | 2 | PyNite Bare Regular | 4F 3x2 Hybrid Pinned/Fixed Base | **PASS** | `0.0344%` | nodes=60, members=116, slabs=0 |
| `T2-12` | 2 | PyNite Bare Regular | 4F 2x2 Tall Soft First Storey | **PASS** | `0.0368%` | nodes=45, members=84, slabs=0 |
| `T2-13` | 2 | PyNite Bare Regular | 4F 3x3 Rotated Cols 45d | **PASS** | `0.0097%` | nodes=80, members=160, slabs=0 |
| `T2-14` | 2 | PyNite Bare Regular | 5F 2x2 Slender Office | **PASS** | `0.0057%` | nodes=54, members=105, slabs=0 |
| `T2-15` | 2 | PyNite Bare Regular | 5F 3x2 Unequal Storey Heights | **PASS** | `0.0095%` | nodes=72, members=145, slabs=0 |
| `T2-16` | 2 | PyNite Bare Regular | 5F 2x3 Deep Spans 7.5m | **PASS** | `0.0093%` | nodes=72, members=145, slabs=0 |
| `T2-17` | 2 | PyNite Bare Regular | 6F 2x2 High-Rise Frame | **PASS** | `0.0098%` | nodes=63, members=126, slabs=0 |
| `T2-18` | 2 | PyNite Bare Regular | 6F 3x2 Rectangular Cols | **PASS** | `0.0115%` | nodes=84, members=174, slabs=0 |
| `T2-19` | 2 | PyNite Bare Regular | 6F 2x3 Low Grade fc=21 Uncracked | **PASS** | `0.0208%` | nodes=84, members=174, slabs=0 |
| `T2-20` | 2 | PyNite Bare Regular | 2F 2x2 Heavy Gravity | **PASS** | `0.0002%` | nodes=27, members=42, slabs=0 |
| `T2-21` | 2 | PyNite Bare Irregular | 2F L-Shaped Plan | **PASS** | `0.0019%` | nodes=24, members=36, slabs=0 |
| `T2-22` | 2 | PyNite Bare Irregular | 3F L-Shaped Re-entrant | **PASS** | `0.0265%` | nodes=44, members=78, slabs=0 |
| `T2-23` | 2 | PyNite Bare Irregular | 3F U-Shaped Courtyard | **PASS** | `0.0074%` | nodes=48, members=84, slabs=0 |
| `T2-24` | 2 | PyNite Bare Irregular | 4F U-Shaped Deep Wing | **PASS** | `0.0119%` | nodes=80, members=156, slabs=0 |
| `T2-25` | 2 | PyNite Bare Irregular | 3F T-Shaped Wing | **PASS** | `0.0203%` | nodes=40, members=69, slabs=0 |
| `T2-26` | 2 | PyNite Bare Irregular | 4F Vertical Setback Podium | **PASS** | `0.0306%` | nodes=54, members=100, slabs=0 |
| `T2-27` | 2 | PyNite Bare Irregular | 5F Setback Tower | **PASS** | `0.0269%` | nodes=63, members=121, slabs=0 |
| `T2-28` | 2 | PyNite Bare Irregular | 4F L-Plan + Setback Roof | **PASS** | `0.0074%` | nodes=51, members=94, slabs=0 |
| `T2-29` | 2 | PyNite Bare Irregular | 2F Stepped Bay Sizes | **PASS** | `0.0153%` | nodes=36, members=58, slabs=0 |
| `T2-30` | 2 | PyNite Bare Irregular | 3F L-Plan Pinned Base | **PASS** | `0.0287%` | nodes=32, members=54, slabs=0 |
| `T2-31` | 2 | PyNite Bare Complex | 3F Transfer Girder & Discont Col | **PASS** | `0.0286%` | nodes=38, members=66, slabs=0 |
| `T2-32` | 2 | PyNite Bare Complex | 4F Transfer + Pinned Sec Beams | **PASS** | `0.0109%` | nodes=62, members=119, slabs=0 |
| `T2-33` | 2 | PyNite Bare Complex | 2F 2.0m Balcony Cantilevers | **PASS** | `0.0114%` | nodes=29, members=44, slabs=0 |
| `T2-34` | 2 | PyNite Bare Complex | 3F 2.5m Cantilever + Releases | **PASS** | `0.0186%` | nodes=50, members=89, slabs=0 |
| `T2-35` | 2 | PyNite Bare Complex | 3F Pinned Interior Beams | **PASS** | `0.0206%` | nodes=48, members=87, slabs=0 |
| `T2-36` | 2 | PyNite Bare Complex | 4F Torsional Stiffness Eccentricity | **PASS** | `0.0236%` | nodes=45, members=84, slabs=0 |
| `T2-37` | 2 | PyNite Bare Complex | 3F Eccentric + Rotated Columns | **PASS** | `0.0247%` | nodes=48, members=87, slabs=0 |
| `T2-38` | 2 | PyNite Bare Complex | 4F Transfer + Cantilever Combo | **PASS** | `0.0129%` | nodes=49, members=89, slabs=0 |
| `T2-39` | 2 | PyNite Bare Complex | 5F Hybrid Base + Eccentric | **PASS** | `0.0005%` | nodes=54, members=105, slabs=0 |
| `T2-40` | 2 | PyNite Bare Complex | 2F Transfer + L-Shape Plan | **PASS** | `0.0273%` | nodes=26, members=39, slabs=0 |
| `T2-41` | 2 | PyNite Diaphragm Struts | 2F Regular + Diaphragm Struts | **PASS** | `0.0337%` | nodes=27, members=42, slabs=8 |
| `T2-42` | 2 | PyNite Diaphragm Struts | 3F Regular + Diaphragm Struts | **PASS** | `0.0261%` | nodes=36, members=63, slabs=12 |
| `T2-43` | 2 | PyNite Diaphragm Struts | 4F 3x2 + Diaphragm Struts | **PASS** | `0.0367%` | nodes=60, members=116, slabs=24 |
| `T2-44` | 2 | PyNite Diaphragm Struts | 5F Tower + Diaphragm Struts | **PASS** | `0.0183%` | nodes=54, members=105, slabs=20 |
| `T2-45` | 2 | PyNite Diaphragm Struts | 6F High-Rise + Diaphragm Struts | **PASS** | `0.0141%` | nodes=63, members=126, slabs=24 |
| `T2-46` | 2 | PyNite Diaphragm Struts | 3F L-Plan + Diaphragm Struts | **PASS** | `0.0074%` | nodes=32, members=54, slabs=9 |
| `T2-47` | 2 | PyNite Diaphragm Struts | 4F U-Plan + Diaphragm Struts | **PASS** | `0.0240%` | nodes=60, members=112, slabs=20 |
| `T2-48` | 2 | PyNite Diaphragm Struts | 3F T-Plan + Diaphragm Struts | **PASS** | `0.0367%` | nodes=40, members=69, slabs=12 |
| `T2-49` | 2 | PyNite Diaphragm Struts | 4F Setback + Diaphragm Struts | **PASS** | `0.0405%` | nodes=54, members=100, slabs=20 |
| `T2-50` | 2 | PyNite Diaphragm Struts | 4F Soft Storey + Diaphragm Struts | **PASS** | `0.0342%` | nodes=45, members=84, slabs=16 |
| `T2-51` | 2 | PyNite Diaphragm Struts | 3F Torsional Eccentric + Diaphragm | **PASS** | `0.0209%` | nodes=36, members=63, slabs=12 |
| `T2-52` | 2 | PyNite Diaphragm Struts | 3F Transfer Girder + Diaphragm | **PASS** | `0.0296%` | nodes=38, members=66, slabs=12 |
| `T2-53` | 2 | PyNite Diaphragm Struts | 3F Pinned Sec Beams + Diaphragm | **PASS** | `0.0125%` | nodes=48, members=87, slabs=18 |
| `T2-54` | 2 | PyNite Diaphragm Struts | 3F Cantilever + Diaphragm Struts | **PASS** | `0.0224%` | nodes=38, members=65, slabs=12 |
| `T2-55` | 2 | PyNite Diaphragm Struts | 4F Rotated 45d Cols + Diaphragm | **PASS** | `0.0164%` | nodes=45, members=84, slabs=16 |
| `T3-01` | 3 | STAAD.Pro V8i SS6 (Populated .anl) | 01_portal_1f | **CLOSE** | `18.7700%` | engine=Bentley STAAD.Pro V8i SELECTseries 6; completeness=100.0%; match=7/8, documented_close=1 |
| `T3-02` | 3 | STAAD.Pro V8i SS6 (Populated .anl) | 02_rc_frame_3f | **CLOSE** | `10.2500%` | engine=Bentley STAAD.Pro V8i SELECTseries 6; completeness=100.0%; match=7/8, documented_close=1 |
| `T3-03` | 3 | STAAD.Pro V8i SS6 (Populated .anl) | 03_irregular_5f | **PASS** | `8.6600%` | engine=Bentley STAAD.Pro V8i SELECTseries 6; completeness=100.0%; match=8/8, documented_close=0 |
| `T3-04` | 3 | STAAD.Pro V8i SS6 (Populated .anl) | 04_torsional_irregular | **CLOSE** | `10.1500%` | engine=Bentley STAAD.Pro V8i SELECTseries 6; completeness=100.0%; match=7/8, documented_close=1 |
| `T3-05` | 3 | STAAD.Pro V8i SS6 (Populated .anl) | 05_split_level_mezzanine | **PASS** | `8.8300%` | engine=Bentley STAAD.Pro V8i SELECTseries 6; completeness=100.0%; match=8/8, documented_close=0 |
| `T3-06` | 3 | STAAD.Pro V8i SS6 (Populated .anl) | 06_retaining_wall_foundation | **CLOSE** | `17.0000%` | engine=Bentley STAAD.Pro V8i SELECTseries 6; completeness=100.0%; match=7/8, documented_close=1 |
| `T3-07` | 3 | STAAD.Pro 2025 (Evaluated .anl) | 07_dynamic_rsa_3f | **PASS** | `7.5200%` | STAAD.Pro 2025 SPECTRUM CQC X/Z (NSCP 2015 Fig. 208-3, 5% damping, scaled to 0.90 V_static) vs ASEO CQC RSA.; engine=Bentley STAAD.Pro 2025; completeness=100.0%; match=8/8, documented_close=0 |
| `T3-08` | 3 | STAAD.Pro 2025 (Evaluated .anl) | 08_closely_spaced_modes_4f | **PASS** | `8.3200%` | STAAD.Pro 2025 SPECTRUM CQC X/Z testing Der Kiureghian modal cross-correlation (scaled to 0.90 V_static).; engine=Bentley STAAD.Pro 2025; completeness=100.0%; match=8/8, documented_close=0 |
| `T3-09` | 3 | STAAD.Pro 2025 (Evaluated .anl) | 09_torsional_ax_irregular_3f | **PASS** | `8.4500%` | Asymmetric west-bay column stiffening driving Delta_max/Delta_avg > 1.20 and NSCP Eq. 208-18 Ax.; engine=Bentley STAAD.Pro 2025; completeness=100.0%; match=8/8, documented_close=0 |
| `T3-10` | 3 | STAAD.Pro 2025 (Evaluated .anl) | 10_soft_storey_4f | **PASS** | `5.0200%` | High ground-floor interstorey drift and soft-storey stiffness ratio screening.; engine=Bentley STAAD.Pro 2025; completeness=100.0%; match=8/8, documented_close=0 |
| `T3-11` | 3 | STAAD.Pro 2025 (Evaluated .anl) | 11_transfer_girder_3f | **PASS** | `7.2000%` | Deep 400x750 transfer girder at 2F carrying discontinuous column C-TRANS from 2F to 3F.; engine=Bentley STAAD.Pro 2025; completeness=100.0%; match=8/8, documented_close=0 |
| `T3-12` | 3 | STAAD.Pro 2025 (Evaluated .anl) | 12_l_shaped_diaphragm_3f | **PASS** | `3.6300%` | Re-entrant L-shaped floor diaphragm under bidirectional NSCP 2015 seismic & wind loads.; engine=Bentley STAAD.Pro 2025; completeness=100.0%; match=8/8, documented_close=0 |
| `T3-13` | 3 | STAAD.Pro 2025 (Evaluated .anl) | 13_setback_tower_5f | **CLOSE** | `11.2300%` | Vertical geometric mass/stiffness irregularity above 2F.; engine=Bentley STAAD.Pro 2025; completeness=100.0%; match=7/8, documented_close=1 |
| `T3-14` | 3 | STAAD.Pro 2025 (Evaluated .anl) | 14_hybrid_releases_cantilever_2f | **CLOSE** | `11.5500%` | MEMBER RELEASE interior secondary girders + 2.0 m exterior cantilevered balconies.; engine=Bentley STAAD.Pro 2025; completeness=100.0%; match=7/8, documented_close=1 |
| `T3-15` | 3 | STAAD.Pro 2025 (Evaluated .anl) | 15_combined_mat_rw_surcharge | **PASS** | `5.7900%` | STAAD.Pro validates superstructure forces and column reactions; combined footing & retaining-wall stability/rebar are cross-verified analytically in Tier 1.; engine=Bentley STAAD.Pro 2025; completeness=100.0%; match=8/8, documented_close=0 |
