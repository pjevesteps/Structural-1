# ASEO Permanent Structural Benchmark Library

This directory maintains a permanent, version-controlled collection of **independently verified structural benchmark buildings** used to validate the AI Structural Engineering Office (ASEO) against **closed-form hand calculations** and **STAAD.Pro reference models**.

## Reference Benchmark Portfolio

| Folder | Building Archetype | Primary Validation Focus | Status |
|---|---|---|---|
| `01_portal_1f/` | Simple 1-storey RC portal frame | Exact lateral sway ($24EI_c/h^3$), $P-\Delta$ $[K_G]$ equilibrium, support reactions | Analytical verified (`VV-04`, `VV-07`); awaiting real STAAD `.std`/`.anl` export |
| `02_rc_frame_3f/` | Regular 3-storey RC SMRF building | Gravity equilibrium, NSCP Sec. 208.5.2 static shear, beam/column envelopes, drift | Analytical verified (`VV-05`, `VV-08`, `VV-10`); awaiting real STAAD `.std`/`.anl` export |
| `03_irregular_5f/` | 5-storey irregular RC building | NSCP Sec. 208.5.3 Dynamic RSA CQC, `100%` irregular base-shear scaling, modal mass $\ge 90\%$ | Template ready |
| `04_torsional_irregular/` | Plan-asymmetric RC building | Torsional irregularity ($\Delta_{\max}/\Delta_{\text{avg}} > 1.20$), NSCP Eq. 208-18 $A_x$ amplification | Analytical verified (`VV-06`); awaiting real STAAD `.std`/`.anl` export |
| `05_split_level_mezzanine/` | Split-level / mezzanine building | Soft-story diagnostics, irregular `100%` RSA scaling, extreme corner drift | Template ready |
| `06_retaining_wall_foundation/` | Cantilever retaining wall & spread footings | Rankine $K_a$, Mononobe-Okabe $K_{ae}$, soil bearing $q \le q_a$, two-way punching shear | Analytical verified (`VV-13`, `VV-14`); awaiting external check file |

## Required Artifact Structure Per Benchmark Project

Every completed reference project folder under `benchmarks/<project_slug>/` must preserve:

1. `input/` — Architectural & structural basis summary (grids, levels, materials, loads, soil parameters)
2. `aseo_model.json` — Exported ASEO `ProjectState` JSON (anonymized, no client PII)
3. `staad/model.std` — Matching STAAD.Pro input file
4. `staad/model.anl` — Unmodified STAAD.Pro analysis output file (including `SUPPORT REACTIONS`, `JOINT DISPLACEMENT`, and `BEAM END FORCES`)
5. `hand_calcs.md` — Independent closed-form hand calculations & code clause references
6. `comparison_report.json` — Output of `POST /api/projects/{id}/design/benchmark-staad`
7. `verification_record.md` — Licensed engineer review notes, sign-off date, and software build commit SHA

## Documented External Solver Acceptance Tolerances

| Metric | Max Variance vs. STAAD.Pro | Notes |
|---|---|---|
| Global Vertical Equilibrium $\sum R_y$ | `±2.0%` | Must match total applied gravity loads |
| Peak Support Reactions & Column Axial $P_u$ | `±5.0%` | Matched node-by-node and column-by-column |
| Beam Moments ($M_u^-, M_u^+$), Shear ($V_u$), Column $M_u$, Story Drift | `±10.0%` | Accounts for end-offset / rigid-zone / cracked-modifier conventions |
| Result Completeness (Matched Supports / Beams / Columns) | `>= 80.0%` | Below `80%` is flagged `INCOMPLETE` |
