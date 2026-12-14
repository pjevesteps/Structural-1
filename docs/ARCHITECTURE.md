# StructFlow System Architecture

## Separation of Concerns: Deterministic Mechanics vs. AI Workflow Assistance

A core design principle of **StructFlow** *(formerly AI Structural Engineering Office / ASEO)* is a strict boundary between **workflow interpretation** and **structural engineering calculations**:

1. **Plan Ingestion & Heuristic Interpretation Layer** *(Module 02 Plan Import & Workflow Guidance)*
   - Ingests three engineering formats—multi-page architectural **PDFs** (vector + scanned raster), **AutoCAD DXF/DWG** (ASCII and Binary DXF), and **STAAD.Pro `.std`** models—into a locked, revisioned staging store (`ImportDocumentState` + append-only `audit.jsonl`).
   - Provides 2-point scale calibration, Smart Auto-Scan (detection + snap-and-clean), Master Grid locking and multi-floor propagation, elevation level extraction, polygon floor openings, and CHB masonry wall lines.
   - Every interpreted item is staged for **explicit engineer review and approval** before crossing the strict `ProjectState` (`extra="forbid"`) transfer gate, which automatically invalidates downstream Module 03–06 approvals whenever geometry or floor levels change.
2. **Deterministic Structural Analysis Engine** *(Modules 03–06)*
   - Pure numerical linear algebra (`numpy` / `scipy`) — **zero LLM involvement** in stiffness assembly, equilibrium, eigenvalue extraction, or force recovery.
   - Implements a 3D Direct Stiffness Method (DSM) 6-DOF frame solver (`backend/app/design/solver.py`), NSCP 2015 static & Dynamic RSA CQC seismic engines (`backend/app/design/response_spectrum.py`), NSCP Eq. 208-18 $A_x$ torsional amplification, and consistent element geometric stiffness `[K_G]` $P-\Delta$ with Cholesky buckling guard.
3. **Deterministic Code-Checking & Detailing Layer** *(Modules 06–08)*
   - Applies explicit NSCP 2015 / ACI 318-14 strength and serviceability equations (`backend/app/design/rc_design.py`, `retaining_wall.py`), multi-layer beam rebar placement (`split_beam_bar_layers`), symmetric column layouts, DXF CAD generation (`backend/app/cad/dxf_builder.py`), and OBO PDF/DOCX reports (`backend/app/reports/`).
4. **Verification, Release Governance & Engineer Sign-Off**
   - Runtime Verification Center (`backend/app/verification/engine.py`) executes 15 closed-form analytical benchmarks, stamps `git_commit` + `suite_version`, enforces `VERIFIED_RELEASE` vs. `UNVERIFIED_BUILD`, and embeds software provenance inside exported reports and approval audit records.
   - **Licensed Structural Engineer review, seal, and signature remain mandatory.**

## End-to-End Pipeline

```mermaid
flowchart LR
    A["1. Project & Plan Input<br/>PDF · DXF/DWG · STAAD .std"] --> B["2. Analytical Model<br/>Nodes · Members · Slabs · Supports"]
    B --> C["3. Member Sizing & NSCP Loads<br/>Gravity Tributary · Seismic · Wind"]
    C --> D["4. 3D DSM Solver<br/>Diaphragm · Ax Torsion · RSA CQC · P-Delta"]
    D --> E["5. RC Design & Verification<br/>Beams · Columns · Footings · Walls · V&V Gate"]
    E --> F["6. Permit Deliverables<br/>AutoCAD DXF · OBO PDF/DOCX · PNS 49 BOM"]
```

## Directory Map

| Path | Responsibility |
|---|---|
| `backend/app/main.py` | FastAPI app bootstrap, CORS, optional session auth, router mounting |
| `backend/app/models.py` | Strict Pydantic v2 `ProjectState` schema (`extra="forbid"`) |
| `backend/app/storage.py` | Atomic `temp + fsync + os.replace` JSON persistence, 3-snapshot rolling backups, corruption recovery, `audit_log.jsonl` |
| `backend/app/pdf_importer/` | Module 02 3-format ingestion (PDF, DXF/DWG, STAAD `.std`), rotation-safe detection, Smart Auto-Scan, calibration, Master Grid, openings/CHB walls, `ImportDocumentState` + `audit.jsonl` staging, and `ProjectState` transfer gate |
| `backend/app/geometry/` | Module 03 3D frame generation & connectivity validation |
| `backend/app/sizing/` | Module 04 preliminary section sizing & cracked modifiers |
| `backend/app/loads/` | Module 05 NSCP 2015 gravity tributary, seismic, wind & load combinations |
| `backend/app/design/` | Module 06 3D DSM solver, RSA CQC, RC design, retaining walls, STAAD `.anl` parser & comparator |
| `backend/app/verification/` | Live 15-benchmark V&V engine, strict release gate, commit provenance & V&V Certificate PDF |
| `backend/app/cad/` | Module 07 multi-sheet AutoCAD DXF drawing generator |
| `backend/app/reports/` | Module 08 OBO PDF/DOCX calculation reports, 3D visuals, charts & PNS 49 BOM |
| `frontend/src/` | React + Vite workstation UI, 2D/3D viewers, Verification Center modal |
| `benchmarks/` | Permanent reference benchmark building archive (StructFlow + STAAD.Pro + hand calculations) |
