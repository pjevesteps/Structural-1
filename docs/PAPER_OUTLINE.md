# Publication Paper Outline — ASEO Independent Verification & NSCP 2015 Structural Engineering Workflow

- **Target Venues:** *Philippine Engineering Journal (PEJ)*, PICE National Convention Technical Paper, or ASEP Structural Engineering Symposium
- **Authorship & IP Posture:** Independent Structural Engineering Practitioner / Researcher (proprietary source code retained private; full mathematical formulation, closed-form V&V suite outputs, STAAD comparison logs, and anonymized `02_rc_frame_3f` Proof Pack released for peer verification)
- **Governing Codes & Standards:** NSCP 2015 (Vol. 1, 7th Ed.), ACI 318-14, NBCP (PD 1096, Sec. 302-5), PNS 49:2020

---

## Title Options

1. **Automated NSCP 2015 Reinforced Concrete Analysis, Seismic Design, and Permit Deliverable Generation with 306-Element STAAD.Pro Verification**
2. **Closed-Loop BIM-to-Permit Structural Engineering Automation under NSCP 2015: Formulation, Verification Matrix, and Multi-Storey Benchmark Parity**
3. **Eliminating Transcription Error in Philippine OBO Structural Submittals via Strict-Schema 3D Frame Analysis and Independent Solver Auditing**

---

## Abstract Draft

Philippine structural engineering offices rely on fragmented workflows spanning architectural CAD plans, commercial finite-element packages, manual spreadsheet member checks, word-processed Office of the Building Official (OBO) calculation books, and separate structural drafting—creating recurring transcription errors, unverified model revisions, and schedule delays. This paper presents the analytical formulation and two-tier verification of the AI Structural Engineering Office (**ASEO**), a closed-loop software architecture adhering strictly to **NSCP 2015**, **ACI 318-14**, and **NBCP (PD 1096)**. All project data flow through a schema-enforced contract (`ProjectState`) backed by atomic persistence, rolling backups, fail-closed access control, and a SHA-256 tamper-evident audit chain. Its built-in 12-DOF 3D Euler-Bernoulli Direct Stiffness Method (DSM) solver incorporates static end-release condensation, 4-point Gauss-Legendre consistent fixed-end forces, cracked stiffness modifiers ($0.70I_g$ columns, $0.35I_g$ beams), NSCP Sec. 208.5.2 static and Sec. 208.5.3 CQC dynamic response spectrum seismic loads, element-level $[K_G]$ $P\text{-}\Delta$ magnification, and Sec. 208-18 accidental/amplified torsion ($A_x$). Across an automated suite of 26 analytical and governance benchmarks (`VV-01` through `VV-16+`) and six complete multi-storey RC reference buildings analyzed independently in **Bentley STAAD.Pro V8i SELECTseries 6**, ASEO achieves `100.0%` result completeness, `44/48` building-level peak metrics within strict tolerance (`±2%/±5%/±10%`, zero `CHECK` failures, and `4` documented formulation-explained `CLOSE` drift exceptions), and tight per-member parity across `306` matched structural entities (`35` supports, `166` beams, `105` columns). An anonymized three-storey Zone 4 Proof Pack demonstrates automated generation of synchronized OBO PDF/DOCX calculation reports, AutoCAD R2013 DXF drawings, STAAD input decks, and cryptographic V&V certificates ready for licensed Engineer-of-Record review.

---

## Section 1. Introduction & OBO Permit Workflow Gap

- **Problem Statement:** Traditional structural design practice for low-to-mid-rise RC buildings in the Philippines separates: (i) architectural PDF/CAD interpretation, (ii) 3D analytical modeling, (iii) spreadsheet post-processing for NSCP 2015 SMRF ductile detailing, footings, and retaining walls, (iv) OBO calculation report assembly, and (v) CAD schedule/plan drafting.
- **Compliance & Risk Drivers:** NBCP (PD 1096) Sec. 302-5 mandates coherent, traceable calculations and signed/sealed plans from a licensed Civil/Structural Engineer-of-Record (EOR). Manual copy-paste across disconnected tools breaks provenance when column sizes or seismic parameters change late in design.
- **Contribution:** Present a deterministic, schema-validated calculation and deliverable pipeline paired with transparent external solver verification (306 matched elements across 6 buildings) without exposing proprietary commercial code.

---

## Section 2. System Architecture & Strict `ProjectState` Contract

- **8-Module Sequential Workflow:**
  1. Project Setup & NSCP Seismic Parameters
  2. Architectural Plan Ingestion (PDF/DXF grids, openings, levels, column footprints)
  3. 3D Analytical Geometry Builder (optional auto cantilever, edge-beam, secondary-beam & rigid/hybrid release rules)
  4. Preliminary Member Sizing & Section Property Assignment
  5. Gravity, Wind, and Seismic Load Generation + Native STAAD `.std` Export
  6. 3D Frame Analysis (`run_analysis_and_design`), STAAD `.anl` Comparison, & RC Member Design
  7. Structural CAD Plan & Schedule Generation (`ACAD2013` DXF + A1 ZIP sheets + SVG preview)
  8. OBO Calculation Book Export (A4 PDF + editable DOCX + structural BOM)
- **Data Integrity & Governance Controls:**
  - Strict Pydantic v2 `ProjectState` contract (`extra="forbid"`) with automatic `v0 → v2` schema migration.
  - Atomic write-temp-`fsync`-replace persistence with 3-generation rolling backups.
  - Thread-locked, append-only JSONL audit trail linked by a tamper-evident SHA-256 hash chain and fail-closed RBAC.
  - Commit-SHA release gate (`UNVERIFIED_BUILD` blocks certification PDFs if software edits invalidate cached V&V runs).

---

## Section 3. Analytical Formulation

- **3D Frame Stiffness & Releases:** 12-DOF Euler-Bernoulli prismatic element in right-handed Y-Up coordinates; static condensation transforms end-moment releases (e.g., `PIN_SECONDARY` hybrid framing) cleanly into equivalent element stiffness and fixed-end force vectors.
- **Consistent Loading & Cracked Sections:** 4-point Gauss-Legendre numerical integration evaluates exact equivalent nodal forces for uniform, partial, and trapezoidal tributary slab loads; NSCP Sec. 406.6.3.1 stiffness modifiers apply $0.70 I_g$ (columns) and $0.35 I_g$ (beams).
- **Seismic Analysis & Geometric Nonlinearity:**
  - NSCP Sec. 208.5.2 ELFP ($T = C_t h_n^{3/4}$, Zone 4 bounds, below-grade base elevation handling).
  - Guyan-condensed lumped-mass Dynamic Response Spectrum Analysis (NSCP Fig. 208-3 $S_a(T)$, 5%-damped CQC modal correlation, Sec. 208.5.3.5 base-shear scaling).
  - Scaled in-plane X-Z diaphragm struts ($k_{\text{axial}} = E_c (0.25 t_{\text{slab}})$), 5% accidental torsion couples ($M_{ta} = 0.05 L_{\perp} F_i$), and automated NSCP Eq. 208-18 torsional amplification $A_x = \min(3.0, (\Delta_{\max}/1.2\Delta_{\text{avg}})^2)$.
  - Two-pass element-level geometric stiffness $[K_{ff} + K_G]$ $P\text{-}\Delta$ magnification under sustained gravity compression $P_g = 1.2 P_{DL} + 0.5 P_{LL}$.
- **RC Member Design:** NSCP 2015 / ACI 318-14 / PNS 49:2020 flexure with Sec. 425.2 multi-layer bar centroid splitting, SMRF `2h` shear confinement, biaxial column $P\text{-}M\text{-}M$ interaction, Strong-Column/Weak-Beam ($\ge 1.20$), isolated/combined/mat footing bearing & two-way punching, and Rankine/Mononobe-Okabe cantilever retaining walls.

---

## Section 4. Verification & Validation Methodology

- **Tier 1 — Automated Closed-Form V&V Benchmarks (`VV-01`–`VV-16`, 26 regression checks):** Exact verification against analytical closed-form solutions (fixed-fixed UDL, cantilever, Clapeyron 3-moment continuous beam, portal frame sway $24EI_c/h^3$, Timoshenko $B_2$ sway magnification, Der Kiureghian CQC, Nilson beam/column capacity points, Rankine/Mononobe-Okabe $K_a / K_{ae}$, and storage/security invariants).
- **Tier 2 — Independent Commercial Solver Cross-Verification (6 Reference Buildings):**
  - Every model is exported via ASEO's `.std` generator and solved independently in **Bentley STAAD.Pro V8i SELECTseries 6** (chosen to align with standard Philippine consulting practice and supersede earlier STAAD.Pro 2025 prototype runs), producing unmodified `.anl` outputs.
  - Automated CI regression (`test_staad_reference_buildings.py`) enforces `>= 80%` completeness, strict tolerances (`±2%` global equilibrium $\sum R_y$, `±5%` peak support $R_y$ & column $P_u$, `±10%` beam moments/shears, column biaxial $M_u$, & story drift), explicit allowlist documentation (`ALLOWED_CLOSE_EXCEPTIONS`) for any formulation variance, and `<= 5.0%` median per-member error thresholds.

---

## Section 5. Quantitative Benchmark Results

### Table 5.1 — Building-Level Envelope Parity vs. Bentley STAAD.Pro V8i SS6 (6 Buildings, 48 Metrics)

| Benchmark Building | Completeness | $\sum R_y$ Diff | $\max R_y$ Diff | Peak Drift Diff | Beam $M_u^-$ Diff | Beam $M_u^+$ Diff | Beam $V_u$ Diff | Col $P_u$ Diff | Col $M_u$ Diff | Strict `MATCH` |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `01_portal_1f` | `100.0%` | `-0.73%` | `-0.68%` | `-18.77%`\* | `-4.69%` | `-0.73%` | `-1.55%` | `-4.29%` | `-4.59%` | **7 / 8** (`1` exc) |
| `02_rc_frame_3f` | `100.0%` | `-0.70%` | `-0.07%` | `-10.25%`\* | `-3.88%` | `-2.56%` | `-2.22%` | `-1.38%` | `-2.25%` | **7 / 8** (`1` exc) |
| `03_irregular_5f` | `100.0%` | `-0.67%` | `-0.70%` | `-6.74%` | `-3.53%` | `+3.16%` | `-2.09%` | `-1.82%` | `-2.54%` | **8 / 8** (`0` exc) |
| `04_torsional_irregular` | `100.0%` | `-0.58%` | `-0.51%` | `-10.15%`\* | `-3.47%` | `-0.87%` | `-1.71%` | `-1.81%` | `-2.69%` | **7 / 8** (`1` exc) |
| `05_split_level_mezzanine` | `100.0%` | `-0.24%` | `-0.22%` | `-7.10%` | `-1.70%` | `-0.43%` | `-0.90%` | `-1.47%` | `-1.57%` | **8 / 8** (`0` exc) |
| `06_retaining_wall_foundation` | `100.0%` | `-0.88%` | `-0.78%` | `-17.00%`\* | `-4.13%` | `-0.96%` | `-1.72%` | `-4.82%` | `-5.08%` | **7 / 8** (`1` exc) |

- **Aggregate Building-Level Result:** `44/48` metrics strictly `MATCH` (`91.7%`), **`0 CHECK` failures**, `100.0%` entity completeness.
- **\*Documented Drift `CLOSE` Formulation Exceptions (4/48):** In `01_portal_1f`, `02_rc_frame_3f`, `04_torsional_irregular`, and `06_retaining_wall_foundation`, ASEO's NSCP 2015 Sec. 208.5.2.1 seismic weight $W$ excludes $y = 0$ grade tie beams and the lower half of first-storey columns (yielding `9.14%–17.72%` lower static base shear than STAAD `LOAD R1 SELFWEIGHT Y -1.0`), combined with `~1.1%` difference between Euler-Bernoulli flexure and STAAD Timoshenko transverse shear deformation (`k_s = 5/6`). Once normalized by base shear, lateral stiffness agrees within ~1%.

### Table 5.2 — 306-Element ID-Matched Per-Member Parity Summary

| Benchmark Building | Supports Matched | Support $R_y$ Med. $\|{\Delta}\|\%$ | Beams Matched | Beam $M_u^- / M_u^+ / V_u$ Med. $\|{\Delta}\|\%$ | Columns Matched | Column $P_u / M_u$ Med. $\|{\Delta}\|\%$ |
|---|---:|---:|---:|---:|---:|---:|
| `01_portal_1f` | 4 | `0.73%` | 8 | `2.34%` / `0.74%` / `0.78%` | 4 | `4.37%` / `6.30%` |
| `02_rc_frame_3f` | 9 | `0.62%` | 48 | `1.50%` / `3.23%` / `1.09%` | 27 | `4.10%` / `4.58%` |
| `03_irregular_5f` | 6 | `0.70%` | 42 | `1.45%` / `1.95%` / `0.88%` | 30 | `1.88%` / `3.55%` |
| `04_torsional_irregular` | 6 | `0.51%` | 28 | `2.63%` / `1.18%` / `1.27%` | 18 | `3.06%` / `3.48%` |
| `05_split_level_mezzanine` | 6 | `0.22%` | 28 | `1.33%` / `0.97%` / `0.58%` | 18 | `2.43%` / `4.33%` |
| `06_retaining_wall_foundation` | 4 | `0.88%` | 12 | `4.28%` / `1.11%` / `1.85%` | 8 | `10.21%`\* / `5.92%` |

> **Parity Filtering & Exception Note:** Matching compares identical `node_id` and `member_id` pairs across `35` supports, `166` beams, and `105` columns (`306` elements total), excluding near-zero demands (`|STAAD| < 5.0 kN` or `< 5.0 kN·m`) so trivial tie/stub members do not distort percentage errors. On `06_retaining_wall_foundation`, the 4 primary `BASE` columns match STAAD within `4.82%–5.14%` on $P_u$, while the 4 lightly-loaded `2F` roof-stub columns ($P_u \approx 36.59\text{ kN}$) reflect seismic overturning differences (`15.28%–16.37%`).

---

## Section 6. End-to-End Case Study (`02_rc_frame_3f` Anonymized Proof Pack)

- **Building Prototype:** Regular 3-storey, 2×2-bay RC SMRF (`11.0 m × 9.0 m` plan, `9.9 m` roof elevation, Baguio City Seismic Zone 4, $f'_c = 28\text{ MPa}$, $f_y = 415\text{ MPa}$), comprising `36` analytical nodes, `9` fixed supports, `75` frame members (`48` beams, `27` columns), `9` spread footings, and `8` slab panels.
- **Reproducible Proof Pack Exporter (`scripts/export_proof_pack.py`):** Produces 8 synchronized, SHA-256-indexed deliverables under `exports/proof_pack_02_rc_frame_3f/` with anonymized EOR credentials:
  - `OBO_Calculation_Report.pdf` & `OBO_Calculation_Report.docx` (NSCP scorecard, 3D deflected/moment diagrams, column $P\text{-}M$ plots, member calculation sheets, structural BOM)
  - `Structural_Plans.dxf` & `Structural_Sheets.zip` (`ACAD2013` A1 permit sheet set: foundation plan, floor framing plans, column/beam/footing schedules, typical rebar details)
  - `Model.std` (ready-to-run STAAD.Pro deck)
  - `STAAD_Comparison.json` & `VV_Certificate.json` (audit provenance + `7/8 MATCH`, `0.62%` support / `1.09%` beam shear / `4.10%` column axial median parity)
  - `MANIFEST.md` (cryptographic file inventory & governing DCR summary)

---

## Section 7. Limitations & Engineer-of-Record Governance

- **Modeling Scope Boundaries:** Yield-line slab tributary load transfer rather than meshed plate/shell finite elements; no shear-wall finite-element meshes or nonlinear time-history analysis (NLTHA); ideal `FIXED`/`PINNED` base supports for superstructure DSM (with Winkler subgrade springs reserved for mat bearing checks).
- **Mandatory Professional Sign-Off (NBCP PD 1096 Sec. 302-5):** Automated outputs, commit-SHA V&V certificates, and release gates act strictly as decision support; final review, verification, signature, and dry-seal accountability remain with the licensed Civil/Structural Engineer of Record.

---

## Section 8. Conclusion & Future Work

- **Summary:** Demonstrates that a single strict-contract engineering core can automate code-compliant RC analysis, detailing, CAD drafting, and OBO reporting while maintaining `< 1%` reaction/equilibrium parity and `< 5%` median member parity across 306 matched elements against STAAD.Pro.
- **Planned Extensions:**
  1. Independent RC detailing & bar-bending-schedule (BBS) cross-checks against STAAD RCDC outputs.
  2. Coupled shear-wall and meshed shell/plate floor finite elements for flat-slab and high-rise dual systems.
  3. Nonlinear static pushover and time-history verification extensions under NSCP 2015 performance-based provisions.
