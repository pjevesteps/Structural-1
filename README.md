# StructFlow (AI Structural Engineering Office)

[![StructFlow CI & V&V Release Gate](https://github.com/pjevesteps/Structural-1/actions/workflows/ci.yml/badge.svg)](https://github.com/pjevesteps/Structural-1/actions/workflows/ci.yml)

**StructFlow** *(formerly ASEO)* is an integrated structural modeling, analysis, reinforced concrete design, permit drawing, and OBO calculation report workstation targeting **NSCP 2015 (Vol. 1, 7th Ed.)**, **ACI 318-14**, **NBCP (PD 1096) Sec. 302-5**, and **PNS 49:2020**.

- **Live Private Beta Deployment:** https://structural-1-production.up.railway.app *(invite-only authenticated beta workspace & installable mobile/tablet PWA)*

> **Private Beta & Engineering Responsibility Notice**
> StructFlow is an engineering workstation in controlled **Private Beta**. Passing the built-in Verification Center (`VERIFIED_RELEASE`) and 100-model 3-tier benchmark suite confirms mathematical agreement against analytical and reference-solver benchmarks — **not** independent project certification. Independent review, verification, signature, and dry seal by a licensed Civil/Structural Engineer of Record remain mandatory prior to Office of the Building Official (OBO) permit submittal or construction.

---

## Deterministic Mechanics vs. AI Workflow Assistance

StructFlow enforces a strict boundary between **workflow assistance** and **engineering calculation**:

- **AI & Heuristic Assistance** *(Plan Import & Automation)* — Assists with interpreting architectural PDFs/CAD drawings, detecting candidate grids, columns, openings, and floor elevations. All extracted items require explicit engineer calibration and approval.
- **Deterministic Structural Solver** *(100% Numerical, Zero LLM)* — 6-DOF 3D Direct Stiffness Method (DSM) frame solver (`numpy`/`scipy`), NSCP 2015 static & Dynamic RSA CQC seismic engines, NSCP Eq. 208-18 $A_x$ torsional amplification, and consistent element geometric stiffness `[K_G]` $P-\Delta$ with Cholesky buckling guard.
- **Deterministic Code Checks & Deliverables** — Explicit NSCP 2015 / ACI 318-14 beam, column, slab, footing, and retaining wall design routines, AutoCAD DXF/DWG drawing generation, and Philippine OBO PDF/DOCX calculation reports.
- **Licensed Engineer Sign-Off** — Approval gates block downstream sign-off while errors exist and stamp `approved_at`, `approved_by`, `git_commit`, and `release_gate` onto the project audit trail and exported reports.

---

## System Workflow

```mermaid
flowchart LR
    A["1. Plan & Model Input<br/>PDF · DXF/DWG · STAAD .std"] --> B["2. 3D Analytical Model<br/>Nodes · Members · Slabs · Supports"]
    B --> C["3. Member Sizing & NSCP Loads<br/>Gravity Tributary · Seismic · Wind"]
    C --> D["4. Deterministic 3D DSM Solver<br/>Diaphragm · Ax Torsion · RSA CQC · P-Delta"]
    D --> E["5. RC Design & Verification<br/>Beams · Columns · Footings · V&V Gate"]
    E --> F["6. Permit Deliverables<br/>AutoCAD DXF · OBO PDF/DOCX · PNS 49 BOM"]
```

---

## Live Application Screenshots

*Captured directly from StructFlow running on an isolated 3-storey RC commercial-residential demonstration building (`ASEO-DEMO-3F`).*

### 1. 3D Structural Geometry & 2D Floor Framing (Module 03)
![StructFlow 3D Structural Model and 2D Floor Framing](docs/screenshots/01_3d_structural_model.png)

### 2. 3D DSM Analysis, DCR Heatmap & RC Design Review (Module 06)
![StructFlow Post-Design CAD-BIM Studio and RC Design Review](docs/screenshots/02_analysis_and_design.png)

### 3. Multi-Sheet AutoCAD Structural Permit Drawings Composer (Module 07)
![StructFlow Multi-Sheet AutoCAD Structural Drawings Composer](docs/screenshots/03_rc_detailing_and_drawings.png)

### 4. Engineering Verification & Validation (V&V) Center & Release Gate
![StructFlow Engineering Verification Center and Release Gate](docs/screenshots/04_verification_center.png)

---

## Verification Status: Implemented vs. Tested vs. Externally Validated

To communicate engineering maturity transparently, StructFlow separates what is **implemented**, what is **verified against closed-form analytical solutions**, and what still requires **external solver (STAAD.Pro) reference validation**:

| Engineering Capability | Implemented | Automated Analytical Verification | External Solver (STAAD.Pro V8i SS6) Validation |
|---|:---:|---|---|
| **3D DSM Frame Solver** (Beams, Cantilevers, Continuous Frames, Portal Sway) | Yes | Verified (`VV-01`–`VV-04`: `0.00%`–`0.60%` error vs. Euler-Bernoulli / Clapeyron / $24EI_c/h^3$) | **Verified vs. STAAD.Pro V8i SS6** (`01_portal_1f`, `02_rc_frame_3f`: $\sum R_y -0.7\%$, $M_u^- -3.9\%$, $M_u^+ -0.7\%$, $V_u -1.6\%$) |
| **Diaphragm Coupling & 5% Accidental Torsion + $A_x$ Amplification** | Yes | Verified (`VV-05`, `VV-06`: `0.00%` vertical equilibrium; `0.03%` Eq. 208-18 $A_x$ match) | **Verified vs. STAAD.Pro V8i SS6** (`04_torsional_irregular`: `100%` complete, `8/8 MATCH`, `0 CHECK`) |
| **Element `[K_G]` $P-\Delta$ + Force Recovery + Buckling Guard** | Yes | Verified (`VV-07`, `VV-20`: `0.006%` vs. Timoshenko $B_2 = 1/(1 - 1.2\theta)$; exact shear closure) | Analytical verified vs. Timoshenko $B_2$ |
| **NSCP 2015 Static Seismic & Dynamic RSA (5% CQC, 90%/100% Scaling)** | Yes | Verified (`VV-08`–`VV-10`, `VV-16`, `VV-22`: 5-storey irregular RSA, SDOF period, strict failure guard) | **Verified vs. STAAD.Pro V8i SS6** (`03_irregular_5f` & `05_split_level_mezzanine`: **8/8 MATCH**) |
| **ACI 318 / NSCP RC Beams, Biaxial Columns, Footings & Retaining Walls** | Yes | Verified (`VV-11`–`VV-14`, `VV-24`: `0.000%` $\phi P_{n,\max}$, `0.003%` bearing $q$, `0.09%` Rankine $K_a$) | **Verified vs. STAAD.Pro V8i SS6** member/reaction envelopes (`06_retaining_wall_foundation`: $\max R_y -0.78\%$, $P_u -1.4\%$ to $-4.8\%$) |
| **Non-Destructive STAAD `.anl` Comparator** (Completeness, Tolerances, Member Diff) | Yes | Verified (`VV-15`, `VV-19`: API & completeness/member-variance tests) | **100-Model 3-Tier Benchmark Portfolio** (`30` Analytical + `55` PyNiteFEA + `15` STAAD.Pro V8i SS6 / 2025: **`100 PASS`, `0 CLOSE`, `0 FAIL`** in [benchmarks/benchmark_100_report.md](benchmarks/benchmark_100_report.md); `6/6` V8i / 2025 models also run on every push in CI via `test_staad_reference_buildings.py` — `100%` complete, `48/48 MATCH`, `0 CHECK`) |
| **Release Gate, Commit-Traceable V&V PDF & Full CI** | Yes | Verified (`VV-18`, `VV-21`, `VV-25`, `VV-26`: 15/15 runtime gate, RBAC, SHA-256 audit chain, Playwright E2E) | Active on every push to `main` |

---

## Explicit Scope & Limitations

StructFlow does **not** currently perform nonlinear time-history analysis, meshed shell finite-element slab design (flat/transfer slabs), shear-wall shell modeling, or nonlinear soil-structure interaction springs. See [docs/LIMITATIONS.md](docs/LIMITATIONS.md) and [docs/ENGINEERING_BASIS.md](docs/ENGINEERING_BASIS.md) for the complete list of assumptions and mandatory manual checks.

---

## Quick Start (Windows / Linux)

**Requirements:** Python 3.10+, Node.js 20+, npm.

```bash
# 1. Clone and install backend dependencies
git clone https://github.com/pjevesteps/Structural-1.git
cd Structural-1
python -m venv .venv
# Windows: .venv\Scripts\activate   |   Linux/macOS: source .venv/bin/activate
pip install -r backend/requirements.txt

# 2. Run backend API (http://127.0.0.1:8000)
uvicorn backend.app.main:app --reload --port 8000

# 3. In a second terminal, run frontend workstation (http://127.0.0.1:5173)
cd frontend
npm ci
npm run dev
```

On Windows you can also launch both servers together with `.\start_dev.ps1`.

---

## Documentation Map

- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — System architecture, deterministic vs. AI boundary, and module directory map
- [docs/ENGINEERING_BASIS.md](docs/ENGINEERING_BASIS.md) — Versioned NSCP 2015 / ACI 318 governing equations and design basis
- [docs/VALIDATION_MATRIX.md](docs/VALIDATION_MATRIX.md) — Formal feature-by-feature Validation Traceability Matrix (clauses, targets, errors, tolerances)
- [docs/LIMITATIONS.md](docs/LIMITATIONS.md) — Explicit analytical limitations and mandatory manual-check register
- [docs/TESTING.md](docs/TESTING.md) — Running the 15 runtime V&V benchmarks, 21 V&V pytest tests, 133-test backend suite, and Playwright E2E
- [docs/API.md](docs/API.md) — Complete REST API endpoint reference
- [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) — Production deployment, RBAC, HTTPS, backup/restore & audit monitoring guide
- [benchmarks/README.md](benchmarks/README.md) — Permanent reference benchmark building archive (StructFlow + STAAD.Pro + hand calculations)
- [CHANGELOG.md](CHANGELOG.md) — Chronological record of releases and changes
