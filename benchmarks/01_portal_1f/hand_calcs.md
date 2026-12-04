# 1-Storey RC Portal Frame Benchmark (`01_portal_1f`)

## Overview
Single-bay 6.0 m × 5.0 m × 3.6 m fixed-base RC portal frame for baseline gravity, lateral sway, and support reaction verification.

- **Nodes:** 8 | **Members:** 12 | **Supports:** 4
- **Materials:** $f'_c = 28.0\,\text{MPa}$, $f_y = 415.0\,\text{MPa}$, $\gamma_c = 23.54\,\text{kN/m}^3$, $E_c = 24{,}870{,}062.32\,\text{kN/m}^2$, $\nu = 0.17$
- **NSCP 2015 Static Base Shear:** $W = 414.85\,\text{kN}$, $T = 0.191\,\text{s}$, $V_x = 64.42\,\text{kN}$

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

## Step-by-Step Closed-Form Hand Calculations

### 1. Total Gravity Weight $W$ (NSCP 2015 Sec. 208.5.2.1)
Plan footprint $6.0\text{ m} \times 5.0\text{ m} = 30.0\text{ m}^2$, story height $h = 3.6\text{ m}$, $\gamma_c = 23.54\text{ kN/m}^3$:
- **130 mm RC slab self-weight:** $30.0 \times 0.130 \times 23.54 = 91.806\text{ kN}$
- **Floor superimposed dead load (SDL):** $30.0 \times (1.2 + 0.5 + 1.0) = 81.000\text{ kN}$
- **Exterior CHB perimeter walls:** $(2 \times 6.0 + 2 \times 5.0) \times 7.5 = 165.000\text{ kN}$
- **2F beams self-weight:** $2(0.25 \times 0.50 \times 6.0) + 2(0.25 \times 0.45 \times 5.0) = 2.625\text{ m}^3 \times 23.54 = 61.792\text{ kN}$
- **Top half of 1F columns (`C1` 300×300):** $4 \times (0.30 \times 0.30 \times 1.8) \times 23.54 = 15.254\text{ kN}$
- **ASEO Seismic Weight $W_{\text{ASEO}}$:** $91.806 + 81.000 + 165.000 + 61.792 + 15.254 = \mathbf{414.852\text{ kN}}$

> *Note vs. STAAD.Pro `LOAD R1 SELFWEIGHT Y -1.0`:* STAAD includes grade-level tie beams (`TB1+TB2` $= 74.151\text{ kN}$) and the bottom half of 1F columns ($15.254\text{ kN}$) in `LOAD R1`, summing to $W_{\text{STAAD}} = 504.23\text{ kN}$ ($W_{\text{ASEO}}$ is **$-17.72\%$** lower, matching NSCP Sec. 208.5.2.1 elevated seismic mass).

### 2. NSCP 2015 Equivalent Static Base Shear $V$
- **Fundamental period (Method A):** $T = C_t h_n^{3/4} = 0.0731 \times 3.6^{0.75} = \mathbf{0.1910\text{ s}}$
- **Seismic coefficients (Zone 4, Soil $S_D$, Source A @ 5 km):** $N_a = 1.2$, $N_v = 1.6 \implies C_a = 0.44 \times 1.2 = 0.528$, $C_v = 0.64 \times 1.6 = 1.024$, $R = 8.5$, $I = 1.0$.
- **Base shear coefficient:**
  $$C_{s,\text{basic}} = \frac{C_v I}{R T} = \frac{1.024 \times 1.0}{8.5 \times 0.1910} = 0.6306 \quad (\text{capped by } C_{s,\max} = \frac{2.5 C_a I}{R} = \frac{2.5 \times 0.528}{8.5} = \mathbf{0.15529})$$
- **Design base shear:** $V_{\text{ASEO}} = 0.155294 \times 414.852 = \mathbf{64.424\text{ kN}}$ (vs. STAAD `UBC`: $0.15529 \times 504.23 = 78.30\text{ kN}$, **$-17.72\%$**).

### 3. Closed-Form Portal Frame Lateral Sway $\Delta$ & Drift Ratio
- **Cracked moments of inertia (NSCP Sec. 406.6.3.1):**
  $$I_c = 0.70 \frac{0.30^4}{12} = 4.725 \times 10^{-4}\text{ m}^4, \quad I_{b1} = 0.35 \frac{0.25 \times 0.50^3}{12} = 9.115 \times 10^{-4}\text{ m}^4, \quad I_{b2} = 0.35 \frac{0.25 \times 0.45^3}{12} = 6.645 \times 10^{-4}\text{ m}^4$$
- **Beam-to-column relative stiffness ratios ($E_c = 24{,}870{,}062.32\text{ kN/m}^2$):**
  $$k_x = \frac{I_{b1}/6.0}{I_c/3.6} = 1.1574, \quad k_z = \frac{I_{b2}/5.0}{I_c/3.6} = 1.0125$$
- **Two parallel fixed-base portal frames ($\Delta = \frac{V h^3}{48 E I_c}\frac{6k+4}{6k+1}$):**
  - X-dir: $\Delta_x = \mathbf{7.341\text{ mm}}$ (ASEO 3D DSM avg `7.348 mm`, `+0.10%`).
  - Z-dir (governing): $\Delta_z = \mathbf{7.588\text{ mm}}$ (ASEO 3D DSM avg `7.598 mm`, `+0.13%`).
- **Peak inelastic story drift ratio (NSCP Sec. 208.6.4, $T < 0.7\text{ s}$):**
  $$\Delta_M = 0.7 R \Delta_z = 0.7 \times 8.5 \times 7.598 = 45.21\text{ mm}, \quad \Delta_{\text{allow}} = 0.025 \times 3600 = 90.0\text{ mm} \implies \frac{\Delta_M}{\Delta_{\text{allow}}} = \mathbf{0.5023}$$
- **Comparison vs. STAAD at equal base shear:** Scaling ASEO's Euler-Bernoulli sway by $V_{\text{STAAD}}/V_{\text{ASEO}}$ gives $9.235\text{ mm}$ vs. STAAD Timoshenko `9.341 mm` (`-1.14%` shear-deformation residual).

### 4. Primary Beam `M9` (`B1`, 250×500, $L = 6.0\text{ m}$) Gravity End & Midspan Moments
- **Uniform DL:** $w_{\text{uni}} = 0.25 \times 0.50 \times 23.54 + 7.50 = 10.4425\text{ kN/m}$
- **Symmetric trapezoidal slab DL ($a = 2.5\text{ m}$, $r = a/L = 5/12$):** $w_{\text{trap}} = 7.6505 + 6.7500 = 14.4005\text{ kN/m}$
- **Unfactored DL end shear:** $R_{\text{DL}} = 0.5 \left[10.4425 \times 6.0 + 14.4005 \times (6.0 - 2.5)\right] = \mathbf{56.528\text{ kN}}$ (STAAD `LC 9` $= 56.53\text{ kN}$)
- **Fixed-end moment:**
  $$\text{FEM}_{\text{uni}} = \frac{10.4425 \times 6^2}{12} = 31.327\text{ kN}\cdot\text{m}, \quad \text{FEM}_{\text{trap}} = \frac{14.4005 \times 6^2}{12}(1 - 2r^2 + r^3) = 31.326\text{ kN}\cdot\text{m} \implies \text{FEM}_{\text{DL}} = 62.654\text{ kN}\cdot\text{m}$$
- **Simple-span midspan moment:**
  $$M_{0,\text{DL}} = \frac{10.4425 \times 6^2}{8} + 14.4005\left(\frac{6^2}{8} - \frac{2.5^2}{6}\right) = 46.991 + 49.802 = \mathbf{96.793\text{ kN}\cdot\text{m}}$$
- **Frame continuity with column joint flexibility ($M_{\text{end,DL}} = \frac{\text{FEM}_{\text{DL}}}{1 + 0.5 k_x}$):**
  $$M_{\text{end,DL}} = \frac{62.654}{1 + 0.5(1.1574)} = \mathbf{39.687\text{ kN}\cdot\text{m}} \text{ (STAAD } 39.54\text{ kN}\cdot\text{m),} \quad M_{\text{mid,DL}} = 96.793 - 39.687 = \mathbf{57.106\text{ kN}\cdot\text{m}}$$

## How to Complete STAAD.Pro External Validation
1. Open `benchmarks/01_portal_1f/staad/model.std` in **STAAD.Pro**.
2. Click **Run Analysis** (ensure no syntax warnings).
3. Copy the unmodified output file to `benchmarks/01_portal_1f/staad/model.anl`.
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
| Total Support Reaction Sum(Ry, ASD) | `642.44` kN | `637.76` kN | `-0.73%` | `±2.0%` | **MATCH** |
| Peak Support Reaction (Max Ry, ASD) | `160.62` kN | `159.52` kN | `-0.68%` | `±5.0%` | **MATCH** |
| Peak Inelastic Story Drift Ratio | `0.618` ratio | `0.502` ratio | `-18.77%` | `±10.0%` | **CLOSE** |
| Governing Beam Negative Moment (Mu-) | `91.91` kN-m | `87.6` kN-m | `-4.69%` | `±10.0%` | **MATCH** |
| Governing Beam Positive Moment (Mu+) | `90.11` kN-m | `89.45` kN-m | `-0.73%` | `±10.0%` | **MATCH** |
| Governing Beam Factored Shear (Vu) | `97.17` kN | `95.66` kN | `-1.55%` | `±10.0%` | **MATCH** |
| Governing Column Factored Axial (Pu) | `176.62` kN | `169.04` kN | `-4.29%` | `±5.0%` | **MATCH** |
| Governing Column Biaxial Moment (Mu) | `91.91` kN-m | `87.69` kN-m | `-4.59%` | `±10.0%` | **MATCH** |

### Documented Formulation Exceptions
- `max_drift_ratio` (`-18.77%`): W_aseo=414.85 kN vs W_staad=504.23 kN (-17.72% V); NSCP 2015 Sec. 208.5.2.1 excludes y=0 grade tie beams and lower half of 1F columns from seismic weight W (whereas STAAD LOAD R1 SELFWEIGHT Y -1.0 includes all self-weight for UBC base shear), plus ~1.1% Euler-Bernoulli vs. Timoshenko shear deformation.
