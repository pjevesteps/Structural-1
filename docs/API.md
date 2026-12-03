# ASEO REST API Reference

Base URL (local development): `http://127.0.0.1:8000` (proxied from Vite at `http://127.0.0.1:5173/api`).

## Health, Auth & Profile
- `GET /api/health` — Backend liveness & active data directory
- `GET /api/auth/me` — Session status (`auth_enabled`, `authenticated`, `username`)
- `POST /api/auth/login` / `POST /api/auth/logout` — Optional beta session authentication
- `GET /api/profile` / `PUT /api/profile` — Engineer Profile (Firm, PRC/PTR, Logo, E-Signature)

## Engineering Verification Center & Release Gate (`/api/verification`)
- `GET /api/verification/status` — Latest V&V run, release gate status (`VERIFIED_RELEASE` vs `UNVERIFIED_BUILD`), commit provenance, stale-commit flag, and run history
- `POST /api/verification/run` — Execute all 15 live analytical benchmarks and persist run history
- `GET /api/verification/report/pdf` — Download A4 Software V&V Certificate PDF (watermarked `UNVERIFIED` if gate fails)

## Phase 1 — Project Management & Revisions
- `GET /api/projects` — List projects with live module stage summary
- `POST /api/projects` — Create or update a `ProjectState`
- `GET /api/projects/{project_id}` — Load full `ProjectState` (with automatic rolling backup recovery)
- `DELETE /api/projects/{project_id}` — Delete project
- `POST /api/projects/{project_id}/revisions` — Capture a versioned revision snapshot
- `POST /api/projects/{project_id}/revisions/{revision_id}/restore` — Restore a saved snapshot
- `GET /api/projects/{project_id}/revisions/compare` — Compare BOM/cost deltas between revisions

## Phase 2 — Plan Import (`/api/projects/{project_id}/pdf-imports`)
- `POST /api/projects/{project_id}/pdf-imports` — Upload multi-page architectural PDF plan
- `GET /api/projects/{project_id}/pdf-imports` — List imports for project
- `GET /api/projects/{project_id}/pdf-imports/{doc_id}` — Get staged import state
- `GET /api/projects/{project_id}/pdf-imports/{doc_id}/audit` — Read import audit trail (`audit.jsonl`)
- `GET /api/projects/{project_id}/pdf-imports/{doc_id}/pages/{page_number}/image` — Rendered page PNG
- `PATCH /api/projects/{project_id}/pdf-imports/{doc_id}/pages/{page_number}` — Override sheet metadata
- `POST /api/projects/{project_id}/pdf-imports/{doc_id}/regions` / `DELETE .../regions/{region_id}` — Manage plan regions
- `POST /api/projects/{project_id}/pdf-imports/{doc_id}/pages/{page_number}/calibrate` & `.../confirm-calibration` — 2-point scale calibration
- `POST /api/projects/{project_id}/pdf-imports/{doc_id}/pages/{page_number}/extract` — Run vector/raster/auto detection
- `POST /api/projects/{project_id}/pdf-imports/{doc_id}/pages/{page_number}/extract-levels` — Extract floor levels & story heights
- `PATCH /api/projects/{project_id}/pdf-imports/{doc_id}/levels/{level_id}` / `DELETE .../levels/{level_id}` — Review detected levels
- `POST /api/projects/{project_id}/pdf-imports/{doc_id}/transfer-levels` — Transfer approved levels into `ProjectState.levels`
- `POST /api/projects/{project_id}/pdf-imports/{doc_id}/master-grid` — Lock approved Master Grid
- `POST /api/projects/{project_id}/pdf-imports/{doc_id}/regions/{target_region_id}/stamp-master-grid` — Stamp Master Grid onto another floor
- `POST /api/projects/{project_id}/pdf-imports/{doc_id}/openings` / `DELETE .../openings/{opening_id}` — Manage floor openings
- `POST /api/projects/{project_id}/pdf-imports/{doc_id}/transfer` — Transfer approved elements into `ProjectState`

## Phase 3 — Structural Geometry (`/api/projects/{project_id}/geometry`)
- `POST /api/projects/{project_id}/geometry/generate` — Generate 3D analytical nodes, members, and slab panels
- `POST /api/projects/{project_id}/geometry/validate` — Run structural connectivity & geometry integrity checks
- `POST /api/projects/{project_id}/geometry/members` / `DELETE .../members/{member_id}` — Add/split/delete analytical members
- `PATCH /api/projects/{project_id}/geometry/nodes/{node_id}/support` — Assign `NONE`, `FIXED`, or `PINNED` support
- `POST /api/projects/{project_id}/geometry/approve` — Approve geometry (blocked if errors remain)

## Phase 4 — Member Sizing & Properties (`/api/projects/{project_id}/sizing`)
- `POST /api/projects/{project_id}/sizing/auto-size` — Preliminary NSCP 2015 member sizing & slab thicknesses
- `PATCH /api/projects/{project_id}/sizing/material` — Update concrete/rebar materials (`f'c`, `fy`, `Ec`)
- `POST /api/projects/{project_id}/sizing/sections` / `DELETE .../sections/{section_id}` — Manage section definitions
- `POST /api/projects/{project_id}/sizing/assign` — Bulk assign sections, beta angles, and end releases
- `PATCH /api/projects/{project_id}/sizing/slabs/{panel_id}` — Update slab panel thickness/tag
- `POST /api/projects/{project_id}/sizing/approve` — Approve preliminary properties

## Phase 5 — NSCP 2015 Load Generation & STAAD Export
- `POST /api/projects/{project_id}/loads/generate` — Compute gravity tributary beam loads, seismic, wind, and LRFD/ASD combos
- `PATCH /api/projects/{project_id}/loads/config` — Update load parameters & regenerate
- `POST /api/projects/{project_id}/loads/approve` — Approve generated loads
- `GET /api/projects/{project_id}/staad/download` — Download STAAD.Pro `.std` input file

## Phase 6 — 3D DSM Analysis, RC Design & STAAD Comparison (`/api/projects/{project_id}/design`)
- `POST /api/projects/{project_id}/design/run` — Run internal 3D DSM solver (`[K_G]` P-Delta, $A_x$ torsion, Dynamic RSA CQC), drift checks, and RC design
- `POST /api/projects/{project_id}/design/auto-resolve` — Iteratively upsize failing members/drifts/SCWB with size caps
- `POST /api/projects/{project_id}/design/upload-anl` — Parse STAAD.Pro `.anl` output and run NSCP 2015 RC design
- `POST /api/projects/{project_id}/design/benchmark-staad` — Non-destructively compare STAAD.Pro `.anl` vs. built-in 3D DSM (completeness, documented tolerances, individual member variance)
- `POST /api/projects/{project_id}/design/merge-footings` — Combine clashing isolated footings
- `POST /api/projects/{project_id}/design/approve` — Record engineer approval with audit metadata (`approved_at`, `approved_by`, `approved_git_commit`, `approved_release_gate`)
- `GET /api/projects/{project_id}/design/export-csv` — Download Beam, Column, and Footing reinforcement schedules

## Phases 7 & 8 — CAD Drawings & OBO Reports
- `GET /api/projects/{project_id}/cad/download/dxf` — Download multi-sheet AutoCAD DXF structural permit drawings
- `POST /api/projects/{project_id}/reports/structural-report/generate` — Generate Philippine OBO Executive PDF + DOCX reports
- `GET /api/projects/{project_id}/reports/structural-report/download/pdf` & `.../docx` — Download calculation reports
- `POST /api/projects/{project_id}/reports/bom/generate` — Generate PNS 49:2020 Bill of Materials & PHP Cost Estimate
