# Structural AI Office — Engineering Basis, Assumptions & Verification Manual

**Document Version:** `1.2`  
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
- **In-Plane Slab Diaphragm Coupling:** Non-void floor slab panels add physically scaled X-Z membrane diagonal struts ($k_{\text{axial}} = E_c (0.25 t_{\text{slab}})$) coupling floor translational/torsional motion without distorting vertical gravity load paths.
- **5% Accidental Torsion (NSCP Sec. 208.5.6):** Applied as a zero-net-sum nodal force couple ($M_{ta} = 0.05 L_{\perp} F_i$) across each diaphragm level for `EX+`, `EX-`, `EZ+`, `EZ-`.
- **Torsional Irregularity & Corner Drift (NSCP Table 208-10 & Sec. 208.6.4):** Evaluates corner-to-average elastic displacement ratio $\Delta_{\max}/\Delta_{\text{avg}}$ per story; flags `TORSIONAL_IRREGULARITY` with $A_x = \min(3.0, (\Delta_{\max} / 1.2\Delta_{\text{avg}})^2)$ when ratio $> 1.20$ and enforces extreme corner drift $\Delta_{\max}$ for story drift checks.
- **Element-Level Second-Order $P-\Delta$ (`[K + K_G]`, NSCP Sec. 208.10.3 / 406.6.4.4):** When enabled (`use_pdelta=True`), Pass 1 solves gravity axial compressions $P_g = 1.2 P_{DL} + 0.5 P_{LL}$ in every column; Pass 2 assembles the consistent 3D Euler-Bernoulli geometric stiffness matrix $[K_G]$ and solves lateral seismic cases directly against $[K_{ff} + K_G]$ so both displacements and member end-forces reflect second-order sway magnification.
- **Inelastic Story Drift (NSCP Sec. 208.6.4):** $\Delta_M = 0.7 R \Delta_S \le 0.025 h$ ($T < 0.7\text{ s}$) or $0.020 h$ ($T \ge 0.7\text{ s}$).

### 1.3 Formulation Differences vs. Bentley STAAD.Pro V8i SS6 Reference Models
Side-by-side comparison against the 6 permanent Bentley STAAD.Pro V8i SELECTseries 6 `.anl` reference runs achieves **100.0% completeness** and strict `MATCH` across reactions, beam moments/shears, and column axial/biaxial demands (`44/48` metrics `MATCH`, `0` `CHECK` failures). The only remaining `CLOSE` variances occur exclusively on `max_drift_ratio` in 4 of the 6 buildings due to three explicit formulation differences:
1. **Seismic Mass / Base Shear Boundary (`NSCP 2015 Sec. 208.5.2.1` vs. STAAD `LOAD R1 SELFWEIGHT Y -1.0`):** ASEO lumps only elevated story dead load (excluding `y = 0` grade tie beams and the lower half of ground-floor columns tributary to the foundation), whereas STAAD `DEFINE UBC LOAD` sums all `SELFWEIGHT Y -1.0` weight in `LOAD R1` and distributes the resulting base shear to elevated levels (`5.38%` to `17.72%` lower $V$ in ASEO depending on building height).
2. **Euler-Bernoulli vs. Timoshenko Shear Deformation:** ASEO uses 12-DOF Euler-Bernoulli frame elements while STAAD.Pro includes Timoshenko transverse shear flexibility (`k_s = 5/6`), accounting for `~0.9%–1.4%` stiffer lateral drift at identical base shear.
3. **5% Accidental Torsion (`NSCP Sec. 208.5.6`):** ASEO applies a zero-net-sum nodal torsional couple ($M_{ta} = 0.05 L_{\perp} F_i$) on every floor whereas baseline STAAD `UBC LOAD` without `ACC` eccentricity is purely translational.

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

1. **Dynamic Response Spectrum Analysis (NSCP Sec. 208.5.3):** The internal solver now supports both Equivalent Static (ELFP) and Guyan-condensed lumped-mass Dynamic Response Spectrum Analysis (NSCP Fig. 208-3 $S_a(T)$, 5% damped CQC modal combination, and Sec. 208.5.3.5 base-shear scaling). Full nonlinear time-history analysis remains outside scope and can be cross-checked via STAAD.Pro `.anl` import and our **Compare vs. STAAD** benchmark tool.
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
| `VV-10` | Atomic Storage, Rolling Backups & Audit Trail | Auto-recovery from backup after primary JSON corruption | Verified |
| `VV-11` | 2-Span Continuous Beam (Clapeyron 3-Moment Theorem) | $M^- = wL^2/8 = 108.0\text{ kN}\cdot\text{m}$, $V = 5wL/8 = 90.0\text{ kN}$ | `< 1%` |
| `VV-12` | ACI SP-17 / Nilson `450×450` Tied Column P-M Points | Concentric cap PASS, severe overload FAIL, low-axial tension PASS | Verified |
| `VV-13` | Element-Level $[K_G]$ $P-\Delta$ Magnification | Both lateral drift & column base sway moments magnify under $[K + K_G]$ | Verified |
| `VV-14` | Slab Diaphragm Membrane Coupling & Vertical Equilibrium | Multi-bay slab coupling preserves `< 0.1%` vertical equilibrium | `< 0.1%` |
| `VV-15` | Non-Destructive STAAD.Pro `.anl` Benchmark Diff API | Returns 10 structured variance rows without mutating saved DSM state | Verified |
| `VV-16` | NSCP 2015 Dynamic Response Spectrum (CQC & SDOF Exact) | Exact Fig. 208-3 $S_a(T)$, $T = 2\pi\sqrt{m/k}$, 100% mass part., Sec. 208.5.3.5 scaling | `< 0.2%` |

---

## 5. Data Reliability & Auditability (`backend/app/storage.py`)

- **Atomic Persistence:** All project saves write to a temporary file, call `os.fsync()`, and atomically swap via `os.replace()`.
- **Rolling Backups & Recovery:** The last 3 clean snapshots per project are automatically rotated under `<data_dir>/backups/<project_id>/`, with automatic fallback recovery in `load_project()` if a primary JSON file is ever corrupted.
- **Audit Trail:** Every project save appends a structured UTC event (`ts`, `user`, `action`, `project_id`, `nodes`, `members`, `design_approved`) to `<data_dir>/audit_log.jsonl`.
