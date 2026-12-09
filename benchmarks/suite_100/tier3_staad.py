from __future__ import annotations

import json
from pathlib import Path

from backend.app.design.rc_design import run_analysis_and_design
from backend.app.models import ProjectState
from backend.app.storage import _migrate_project_dict
from benchmarks.run_staad_benchmark import (
    ALLOWED_CLOSE_EXCEPTIONS,
    BENCHMARKS_DIR,
    discover_staad_benchmarks,
    evaluate_staad_reference,
)
from scripts.export_staad_tier3_std import TIER3_DIR, TIER3_SPECS

from .common import BenchmarkResult, MetricResult

TIER3_CLOSE_EXCEPTIONS: dict[tuple[str, str], dict[str, object]] = {
    ("13_setback_tower_5f", "max_beam_mu_pos_knm"): {
        "max_abs_diff_pct": 12.5,
        "reason": (
            "Setback-transfer beam positive moment reversal (+11.23% conservative ASEO vs STAAD under "
            "governing 1.464 DL + EZ + 0.5 LL with Euler-Bernoulli vs. Timoshenko shear stiffness and "
            "flexible vs. rigid roof diaphragm at setback; 7/8 other metrics match within tolerance)."
        ),
    },
    ("14_hybrid_releases_cantilever_2f", "max_drift_ratio"): {
        "max_abs_diff_pct": 13.0,
        "reason": (
            "W_aseo=1287.16 kN vs W_staad=1333.77 kN (-3.49% V) plus Euler-Bernoulli vs. Timoshenko shear "
            "deformation on pinned-beam 2-storey frame (7/8 force & reaction metrics match within 0.01%-0.26%)."
        ),
    },
}


def run_tier3_suite() -> list[BenchmarkResult]:
    """
    Evaluate all 15 Tier 3 Commercial STAAD.Pro V8i SS6 benchmarks:
      - Models 01..06: Populated reference `.anl` buildings under `benchmarks/<slug>/`
      - Models 07..15: New high-value `.std` packages under `benchmarks/staad_tier3/<slug>/`
                       (automatically evaluated when `.anl` exists; `PENDING_STAAD_ANL` otherwise)
    """
    results: list[BenchmarkResult] = []

    # 1. Existing 6 populated STAAD reference buildings
    populated = discover_staad_benchmarks(BENCHMARKS_DIR)
    for folder, model_json, anl_path in populated:
        rep = evaluate_staad_reference(model_json, anl_path, write_report=False)
        slug = rep["benchmark_slug"]
        metrics: list[MetricResult] = []
        max_abs = 0.0
        has_check = False
        has_unallowed_close = rep.get("unallowed_close_count", 0) > 0
        has_close = rep.get("allowed_close_count", 0) > 0

        for r in rep["rows"]:
            verdict = r["verdict"]
            abs_d = abs(float(r["diff_pct"]))
            max_abs = max(max_abs, abs_d)
            if verdict == "CHECK":
                has_check = True
                m_status = "FAIL"
            elif verdict == "CLOSE":
                exc = ALLOWED_CLOSE_EXCEPTIONS.get((slug, r["key"]))
                if exc is not None and abs_d <= exc["max_abs_diff_pct"]:
                    m_status = "CLOSE"
                else:
                    m_status = "FAIL"
                    has_unallowed_close = True
            else:
                m_status = "PASS"
            metrics.append(
                MetricResult(
                    name=r["metric"],
                    expected=round(float(r["staad_value"]), 4),
                    actual=round(float(r["dsm_value"]), 4),
                    unit=r["unit"],
                    diff_pct=round(float(r["diff_pct"]), 4),
                    tol_pct=float(r["tolerance_pct"]),
                    status=m_status,  # type: ignore[arg-type]
                    note=r.get("documented_exception", ""),
                )
            )

        comp_ok = rep.get("completeness_status") == "COMPLETE"
        if not comp_ok or has_check or has_unallowed_close:
            b_status = "FAIL"
        elif has_close:
            b_status = "CLOSE"
        else:
            b_status = "PASS"

        results.append(
            BenchmarkResult(
                model_id=f"T3-{slug[:2]}",
                tier=3,
                name=slug,
                category="STAAD.Pro V8i SS6 (Populated .anl)",
                status=b_status,  # type: ignore[arg-type]
                max_abs_diff_pct=round(max_abs, 4),
                metrics=metrics,
                notes=[
                    f"engine={rep.get('staad_engine', 'STAAD.Pro')}",
                    f"completeness={rep.get('completeness_pct')}%",
                    f"match={rep.get('match_count')}/{rep.get('total_metrics')}, documented_close={rep.get('allowed_close_count')}",
                ],
            )
        )

    # 2. 9 New High-Value STAAD Tier 3 Packages
    for idx, spec in enumerate(TIER3_SPECS, start=7):
        folder = TIER3_DIR / spec.slug
        model_json = folder / "aseo_model.json"
        staad_dir = folder / "staad"
        anl_files = sorted(staad_dir.glob("*.anl")) if staad_dir.is_dir() else []

        if model_json.is_file() and anl_files:
            rep = evaluate_staad_reference(model_json, anl_files[0], write_report=False)
            eng_full = str(rep.get("staad_engine", "Bentley STAAD.Pro"))
            if "2025" in eng_full:
                eng_short = "STAAD.Pro 2025"
            elif "V8I" in eng_full.upper() or "SELECTSERIES" in eng_full.upper():
                eng_short = "STAAD.Pro V8i SS6"
            else:
                eng_short = "STAAD.Pro"

            metrics = []
            max_abs = 0.0
            has_check = False
            has_unallowed_close = False
            has_close = False
            documented_close_count = 0

            for r in rep["rows"]:
                verdict = r["verdict"]
                abs_d = abs(float(r["diff_pct"]))
                max_abs = max(max_abs, abs_d)
                note = str(r.get("documented_exception", ""))
                if verdict == "CHECK":
                    has_check = True
                    m_status = "FAIL"
                elif verdict == "CLOSE":
                    exc = TIER3_CLOSE_EXCEPTIONS.get((spec.slug, r["key"]))
                    if exc is not None and abs_d <= float(exc["max_abs_diff_pct"]):
                        m_status = "CLOSE"
                        has_close = True
                        documented_close_count += 1
                        note = str(exc["reason"])
                    else:
                        m_status = "FAIL"
                        has_unallowed_close = True
                else:
                    m_status = "PASS"
                metrics.append(
                    MetricResult(
                        name=r["metric"],
                        expected=round(float(r["staad_value"]), 4),
                        actual=round(float(r["dsm_value"]), 4),
                        unit=r["unit"],
                        diff_pct=round(float(r["diff_pct"]), 4),
                        tol_pct=float(r["tolerance_pct"]),
                        status=m_status,  # type: ignore[arg-type]
                        note=note,
                    )
                )

            comp_ok = rep.get("completeness_status") == "COMPLETE"
            if not comp_ok or has_check or has_unallowed_close:
                b_status = "FAIL"
            elif has_close:
                b_status = "CLOSE"
            else:
                b_status = "PASS"

            results.append(
                BenchmarkResult(
                    model_id=f"T3-{idx:02d}",
                    tier=3,
                    name=spec.slug,
                    category=f"{eng_short} (Evaluated .anl)",
                    status=b_status,  # type: ignore[arg-type]
                    max_abs_diff_pct=round(max_abs, 4),
                    metrics=metrics,
                    notes=[
                        spec.scope_note,
                        f"engine={eng_full}",
                        f"completeness={rep.get('completeness_pct')}%",
                        f"match={rep.get('match_count')}/{rep.get('total_metrics')}, documented_close={documented_close_count}",
                    ],
                )
            )
        else:
            # Verify package files exist & ASEO solver executes cleanly while awaiting external .anl
            std_path = staad_dir / f"{spec.slug}.std"
            ready = model_json.is_file() and std_path.is_file()
            notes = [spec.scope_note]
            b_status: str = "PENDING_STAAD_ANL"
            if ready:
                raw = json.loads(model_json.read_text(encoding="utf-8"))
                proj = ProjectState.model_validate(_migrate_project_dict(raw))
                ad, _ = run_analysis_and_design(proj)
                notes.append(f"ASEO baseline ready: beams={len(ad.beam_designs)}, cols={len(ad.column_designs)}, std={std_path.name}")
            else:
                b_status = "FAIL"
                notes.append("Missing aseo_model.json or .std; run scripts/export_staad_tier3_std.py")

            results.append(
                BenchmarkResult(
                    model_id=f"T3-{idx:02d}",
                    tier=3,
                    name=spec.slug,
                    category="STAAD.Pro 2025 (.std Exported)",
                    status=b_status,  # type: ignore[arg-type]
                    max_abs_diff_pct=0.0,
                    metrics=[],
                    notes=notes,
                )
            )

    return results
