# Engineering Scope, Assumptions & Explicit Limitations

ASEO is a developing structural engineering platform undergoing formal verification. Practicing engineers must understand both what is implemented/verified and what remains outside current software scope.

## Explicit Analytical Limitations (Require External Software or Manual Check)

1. **No Nonlinear Time-History Analysis (NLTHA)** — Seismic analysis is limited to NSCP 2015 Static Lateral Force Procedure (Sec. 208.5.2) and Linear Modal Response Spectrum Analysis with 5% CQC (Sec. 208.5.3).
2. **No Meshed Shell Finite-Element Slab Analysis** — Slabs are modeled via tributary two-way/one-way load distribution to supporting beams and in-plane diagonal membrane struts for diaphragm coupling, not meshed Kirchhoff/Mindlin plate elements. Flat slabs, transfer slabs, and irregular cantilevered plates require external FEA (e.g., SAFE / ETABS / STAAD Plate FE).
3. **No Shear Wall / Core Wall Shell Elements** — Lateral resistance assumes RC Moment-Resisting Frames (SMRF / IMRF / OMRF). Dual systems and bearing-wall structures require external shear-wall modeling.
4. **Idealized Support Restraints** — Base supports are modeled as `FIXED` or `PINNED` elastic nodes rather than nonlinear soil-structure interaction springs (`Winkler` / `p-y` curves). Deep foundations (piles, mat/raft FEA) require dedicated geotechnical/foundation software.
5. **Single-Pass $A_x$ & Linearized `[K_G]` $P-\Delta$** — Accidental torsion amplification ($A_x$, NSCP Eq. 208-18) is applied in a single pass from Pass-1 elastic displacements, and geometric stiffness `[K_G]` is assembled from `1.2 DL + 0.5 LL` column compression without full geometric/material iterative pushover.
6. **100-Model 3-Tier V&V Benchmark Portfolio & External Solver Scope** — ASEO v1.2 is cross-verified across a **100-model 3-tier benchmark portfolio** (`94 PASS`, `6 documented CLOSE`, `0 FAIL`, `0 PENDING_STAAD_ANL` in [benchmarks/benchmark_100_report.md](../benchmarks/benchmark_100_report.md)): `30` Closed-Form Analytical / NSCP 2015 checks, `55` independent `PyNiteFEA` 3D frame cross-checks, and `15` Bentley STAAD.Pro benchmarks (`6` permanent CI V8i SELECTseries 6 models `01_portal_1f`–`06_retaining_wall_foundation` + `9` Tier 3 STAAD.Pro 2025 models covering Dynamic CQC RSA, closely spaced modes, torsional amplification $A_x$, soft storey, transfer girder, L-shaped diaphragm, setback tower, hybrid releases/cantilevers, and combined/retaining-wall framing). Structures outside RC moment-resisting frame scope—such as shear walls, meshed plate/flat slabs, and nonlinear time-history analysis (NLTHA)—remain outside ASEO's validated envelope and require external FEA verification.
7. **Detailing & Constructability Review** — Development lengths, bar splices, congestion at skewed/eccentric joints, openings near supports, and site-specific seismic detailing must be independently verified by a licensed Civil/Structural Engineer of Record.

## Mandatory Professional Responsibility

> Passing ASEO's internal 15-benchmark Verification Center (`VERIFIED_RELEASE`) attests to mathematical agreement with closed-form unit/component references, **not** to independent certification of a specific building project. Independent engineering review, verification, signature, and dry seal remain mandatory prior to Office of the Building Official (OBO) permit submittal or construction.

For detailed governing equations and clause citations, see [ENGINEERING_BASIS.md](ENGINEERING_BASIS.md).
