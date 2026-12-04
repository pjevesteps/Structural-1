# ASEO Permanent Structural Benchmark Library

This directory maintains a permanent, version-controlled collection of **independently verified structural benchmark buildings** used to validate the AI Structural Engineering Office (ASEO) against **closed-form hand calculations** and **STAAD.Pro reference models**.

## Reference Benchmark Portfolio

| Folder | Building Archetype | Primary Validation Focus | Status |
|---|---|---|---|
| `01_portal_1f/` | Simple 1-storey RC portal frame | Exact lateral sway ($24EI_c/h^3$), support reactions (`-0.73%`), $M_u^- / M_u^+ / V_u / P_u / M_u$ | **Verified vs. STAAD.Pro V8i SS6** (`100%` complete, `7/8 MATCH`, `0 CHECK`) |
| `02_rc_frame_3f/` | Regular 3-storey RC SMRF building | Multi-storey gravity (`-0.70%`), reactions (`-0.07%`), $M_u^- / M_u^+ / V_u / P_u / M_u$ | **Verified vs. STAAD.Pro V8i SS6** (`100%` complete, `7/8 MATCH`, `0 CHECK`) |
| `03_irregular_5f/` | 5-storey irregular RC building | Vertical equilibrium (`-0.67%`), drift (`-6.74%`), NSCP Sec. 208.5.3 RSA, $M_u^- / M_u^+ / V_u / P_u$ | **Verified vs. STAAD.Pro V8i SS6** (`100%` complete, **8/8 MATCH**, `0 CHECK`) |
| `04_torsional_irregular/` | Plan-asymmetric RC building | Torsion $A_x$, vertical equilibrium (`-0.58%`), $M_u^+ / M_u^- / V_u / P_u$ | **Verified vs. STAAD.Pro V8i SS6** (`100%` complete, `7/8 MATCH`, `0 CHECK`) |
| `05_split_level_mezzanine/` | Split-level / mezzanine building | Split-level drift (`-7.10%`), equilibrium (`-0.24%`), $M_u^+ (-0.43\%)$, $M_u^- / V_u / P_u$ | **Verified vs. STAAD.Pro V8i SS6** (`100%` complete, **8/8 MATCH**, `0 CHECK`) |
| `06_retaining_wall_foundation/` | Cantilever retaining wall & spread footings | Footing reactions (`-0.78%`), Rankine $K_a$ / $K_{ae}$, punching shear, $M_u^- / M_u^+ / V_u / P_u$ | **Verified vs. STAAD.Pro V8i SS6** (`100%` complete, `7/8 MATCH`, `0 CHECK`) |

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
