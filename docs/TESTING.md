# StructFlow Verification & Testing Guide

StructFlow enforces multi-layer automated testing across independent analytical benchmarks, full backend integration suites, frontend builds, and end-to-end browser workflows.

## 1. Independent Engineering V&V Benchmark Suite (Pytest — 21 Tests)

Tests closed-form analytical solutions, NSCP 2015 equations, $A_x$ amplification, `[K_G]` $P-\Delta$ equilibrium & buckling guard, Dynamic RSA CQC & SDOF period, strict RSA failure handling, ACI 318 beam/column/footing design, Rankine/Mononobe-Okabe retaining walls, atomic backup recovery, STAAD comparison completeness, and stale-commit release gate enforcement:

```bash
pytest backend/tests/test_engineering_benchmarks.py -v
```

## 2. Live Runtime Engineering Verification Center (15 Benchmarks + Release Gate)

Verify the exact same runtime engine surfaced in StructFlow's **V&V Center** UI and **Software V&V Certificate PDF**:

```bash
python -c "from backend.app.verification.engine import run_verification_suite; r = run_verification_suite(persist=False); print(r['release_gate'], f\"{r['passed_count']}/{r['total_count']}\", 'commit:', r['git_commit'])"
```

- `VERIFIED_RELEASE` is issued **only** when `failed_count == 0` and `passed_count == total_count >= 15` on the **current git commit**.
- Any failed, incomplete, or stale-commit run is flagged `UNVERIFIED_BUILD` across the API, UI header pill, Verification Center banner, and PDF certificate.

## 3. Full Backend Test Collection (38 Files, 273 Default Tests / 277 Total)

Runs all unit, integration, geometry, sizing, load generation, analysis/design, CAD DXF, OBO PDF/DOCX report, BOM, auth, and end-to-end pipeline tests:

```bash
pytest backend/tests/ -v
```

## 4. Frontend Production Build & Playwright Browser E2E

```bash
cd frontend
npm ci
npm run build
npx playwright install --with-deps chromium
npm run test:e2e
```

## 5. Continuous Integration (`.github/workflows/ci.yml`)

Every push and pull request to `main` automatically runs three jobs:
1. **`Backend V&V Gate & Full Pytest Suite`**: V&V benchmark suite, runtime `VERIFIED_RELEASE` check, and full `pytest backend/tests/ -v`.
2. **`Frontend Vite Production Build`**: `npm ci && npm run build`.
3. **`Playwright Browser E2E Suite`**: Starts backend + frontend on Ubuntu and executes `npm run test:e2e` in Chromium.
