# Structural AI Office — Engineering Basis, Assumptions & Verification Manual

**Document Version:** `1.0`  
**Governing Codes:**
- National Structural Code of the Philippines (**NSCP 2015**, Volume 1, 7th Edition)
- Building Code Requirements for Structural Concrete (**ACI 318-14**)
- National Building Code of the Philippines (**NBCP / PD 1096**, Section 302-5)
- Philippine National Standard for Steel Bars (**PNS 49:2020**)

---

## 1. Analytical Model & 3D Frame Solver (`backend/app/design/solver.py`)

### 1.1 Coordinate System & Element Formulation
- **Global Axes:** Right-handed **Y-Up** (matching STAAD.Pro): `X` = plan horizontal, `Y` = vertical elevation, `Z` = plan depth.
- **Element Stiffness:** 12-DOF 3D Euler-Bernoulli prismatic frame element (axial, St. Venant torsion $J$, biaxial bending $I_y, I_z$) with static condensation for pinned end-moment releases (e.g., secondary beams).
- **Distributed Loads:** Consistent fixed-end forces computed via 4-point Gauss-Legendre quadrature (exact up to degree-7 polynomials for uniform, partial, and trapezoidal tributary loads).
- **Cracked Section Stiffness Modifiers (NSCP 2015 Sec. 406.6.3.1):**
  - Columns: $0.70 I_g$
  - Beams: $0.35 I_g$

### 1.2 Seismic Analysis & Lateral Stability
- **Seismic Base Elevation (NSCP Sec. 208.5.1):** Below-grade foundation pedestal levels (`FTG < -0.05 m`) with a ground-floor diaphragm (`GF ≈ 0.0 m`) above automatically use `GF` as the seismic base for $h_n$, $W$, and story drift.
- **Equivalent Static Base Shear (NSCP Sec. 208.5.2):**
  $$T = C_t h_n^{3/4}, \quad V = \frac{C_v I}{R T} W, \quad V_{\min} \le V \le V_{\max}, \quad V \ge \frac{0.8 Z N_v I}{R} W \text{ (Zone 4)}$$
- **5% Accidental Torsion (NSCP Sec. 208.5.6):** Applied as a zero-net-sum nodal force couple ($M_{ta} = 0.05 L_{\perp} F_i$) across each diaphragm level for `EX+`, `EX-`, `EZ+`, `EZ-`.
- **Torsional Irregularity (NSCP Table 208-10):** Evaluates corner-to-average elastic displacement ratio $\Delta_{\max}/\Delta_{\text{avg}}$ per story; flags `TORSIONAL_IRREGULARITY` and reports $A_x = \min(3.0, (\Delta_{\max} / 1.2\Delta_{\text{avg}})^2)$ when ratio $> 1.20$.
- **Second-Order $P-\Delta$ Amplification (NSCP Sec. 208.10.3 / 406.6.4.4):** When enabled (`use_pdelta=True`), computes story stability index $\theta = \frac{P_{cum}\Delta_s}{V_s h_s}$; amplifies lateral displacements by $\frac{1}{1 - \min(\theta, 0.25)}$ whenever $\theta > 0.05$.
- **Inelastic Story Drift (NSCP Sec. 208.6.4):** $\Delta_M = 0.7 R \Delta_S \le 0.025 h$ ($T < 0.7\text{ s}$) or $0.020 h$ ($T \ge 0.7\text{ s}$).

---

## 2. Reinforced Concrete Member Design (`backend/app/design/`)

| Element | Governing Clauses | Key Implemented Checks |
| :--- | :--- | :--- |
| **RC Beams** | NSCP Sec. 409, 418.6, 422, 425.2 | Flexure ($\phi = 0.90$), One-way shear ($\phi = 0.75$), SMRF `2h` confinement stirrups, Multi-layer bar row splitting (`s_min = max(25mm, db, 4/3 d_agg)`) with centroid $d_{\text{eff}}$ reduction, Threshold torsion $T_{cr}/4$, Skin bars ($h \ge 900\text{ mm}$) |
| **RC Columns** | NSCP Sec. 410, 418.7, 422.4 | Biaxial P-M-M interaction ($\phi = 0.65\text{–}0.90$), SMRF steel ratio $1.0\% \le \rho \le 6.0\%$, Symmetric perimeter bar layout, Stability Index $Q$ & slenderness $k l_u / r$, Confined plastic hinge ties ($l_o$), Strong-Column/Weak-Beam ($\sum M_{nc} / \sum M_{nb} \ge 1.20$) & Joint Shear |
| **Spread, Combined & Mat Footings** | NSCP Sec. 304, 413, 422.6, 425.4 | Service soil bearing $q_{\max} \le q_a$, 4-corner uplift check & top-mat detailing, Overturning & sliding FS, One-way shear at $d$, Two-way punching shear at $d/2$, Development length $L_d$, Column-to-footing bearing $\phi P_{nb}$ |
| **Cantilever Retaining Walls** | NSCP Sec. 208, 304, 411 | Rankine active $K_a = \tan^2(45^\circ - \phi/2)$, At-rest $K_0 = 1 - \sin\phi$, Mononobe-Okabe seismic $K_{ae}$, Overturning/Sliding/Bearing FS, Stem & continuous strip footing heel/toe flexure |

---

## 3. Explicit Scope Boundaries & Engineering Limitations

1. **Equivalent Static Seismic Only:** The internal solver performs Equivalent Static Lateral Force (ELFP) analysis. Structures with severe vertical/plan irregularities requiring Dynamic Response Spectrum Analysis (NSCP Sec. 208.5.3) or Time-History Analysis should be cross-checked via STAAD.Pro `.anl` import and our built-in **Compare vs. STAAD** benchmark tool.
2. **Rigid Floor Diaphragm & Slab Modeling:** Floor slabs are distributed to supporting beams via yield-line tributary areas (`one-way` / `two-way`), not meshed shell finite elements. Long-term cracked-slab deflection checks ($\Delta_{lt}$) for transfer or flat-plate slabs require independent verification.
3. **Soil-Structure Interaction:** Supports are modeled as ideal `FIXED` or `PINNED` restraints (rigid foundation assumption); flexible subgrade spring modeling (`ks`) is used only for mat foundation pressure checks.
4. **Professional Sign-Off Required:** Per **NBCP (PD 1096) Section 302-5**, all computer-aided outputs, reinforcement schedules, DXF drawings, and OBO reports must be independently reviewed, verified, signed, and sealed by a licensed Civil/Structural Engineer of Record prior to permit submittal or construction.

---

## 4. Independent Verification & Validation (V&V) Benchmark Suite

Automated in [`backend/tests/test_engineering_benchmarks.py`](../backend/tests/test_engineering_benchmarks.py) and executed via `pytest`:

| Benchmark ID | Reference Problem | Exact Analytical Target | Acceptance Tolerance |
| :--- | :--- | :--- | :--- |
| `VV-01` | Fixed-Fixed Beam under UDL ($L=6\text{ m}, w=20\text{ kN/m}$) | $M^- = 60.0\text{ kN}\cdot\text{m}$, $M^+ = 30.0\text{ kN}\cdot\text{m}$, $V = 60.0\text{ kN}$ | `< 1–2%` |
| `VV-02` | Cantilever Beam under UDL ($L=3\text{ m}, w=15\text{ kN/m}$) | $M_{\text{root}} = 67.5\text{ kN}\cdot\text{m}$, $V = 45.0\text{ kN}$, $R_y = 45.0\text{ kN}$ | `< 1%` |
| `VV-03` | 3D Multi-Storey Portal Frame Equilibrium & 5% Torsion | $\sum R_y = \sum F_y$ (DL, LL), torsional differential $> 1\%$ | `< 0.1%` eq. |
| `VV-04` | Second-Order $P-\Delta$ Sway Amplification | $\Delta_{P-\Delta} \ge \Delta_{\text{elastic}}$ when $\theta > 0.05$ | Monotonic |
| `VV-05` | NSCP 2015 Sec. 208.5.2 Seismic Base Shear | Exact $T = C_t h_n^{3/4}$ and $V_{\text{design}} = \max(\min(V, V_{\max}), V_{\min}, V_{\min,Z4})$ | `< 1%` |
| `VV-06` | RC Beam Flexure, Shear & Sec. 425.2 Multi-Layer Split | Nilson $A_{s,\text{req}} \approx 901\text{ mm}^2$, `3-16@300 -> [3]`, `7-16@350 -> [5,2]` | Exact / `< 5%` |
| `VV-07` | RC Column Biaxial P-M-M Interaction | Monotonic DCR growth with $(P_u, M_u)$ | Verified |
| `VV-08` | Spread Footing Bearing, 1-Way & Punching Shear | $q \le q_a$, punching & 1-way DCR $\le 1.0$, $BL \ge P_s / q_{\text{net}}$ | Verified |
| `VV-09` | Retaining Wall Rankine $K_a$ & Mononobe-Okabe $K_{ae}$ | $K_a = 0.3333$, $K_0 = 0.5000$ ($\phi = 30^\circ$), $K_{ae} > K_a$ | `< 0.5%` |

---

## 5. Data Reliability & Auditability (`backend/app/storage.py`)

- **Atomic Persistence:** All project saves write to a temporary file, call `os.fsync()`, and atomically swap via `os.replace()`.
- **Rolling Backups & Recovery:** The last 3 clean snapshots per project are automatically rotated under `<data_dir>/backups/<project_id>/`, with automatic fallback recovery in `load_project()` if a primary JSON file is ever corrupted.
- **Audit Trail:** Every project save appends a structured UTC event (`ts`, `user`, `action`, `project_id`, `nodes`, `members`, `design_approved`) to `<data_dir>/audit_log.jsonl`.
