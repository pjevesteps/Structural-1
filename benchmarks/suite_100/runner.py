from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import subprocess
import sys
import time
from typing import Any

import numpy as np
import scipy

from backend.app.verification.engine import get_git_commit_sha

from .common import BenchmarkResult
from .tier1_analytical import run_tier1_suite
from .tier2_pynite import run_tier2_suite
from .tier3_staad import run_tier3_suite

ASEO_VERSION = "1.2.0"
BENCH_ROOT = Path(__file__).resolve().parents[1]
REPORT_JSON_PATH = BENCH_ROOT / "benchmark_100_report.json"
REPORT_MD_PATH = BENCH_ROOT / "benchmark_100_report.md"


PROVENANCE_SOURCE_DIRS: tuple[str, ...] = ("backend", "benchmarks", "scripts")


def _get_git_provenance(repo_root: Path | None = None) -> tuple[str, bool]:
    """
    Return (short_sha, is_dirty) for benchmark report provenance.

    Ignores untracked runtime/temp files outside source trees (e.g. data/audit_log.jsonl)
    while still flagging modified tracked files anywhere and any untracked non-ignored
    files under PROVENANCE_SOURCE_DIRS.
    """
    root = repo_root if repo_root is not None else BENCH_ROOT.parent
    sha = get_git_commit_sha()
    dirty = False
    try:
        r_sha = subprocess.run(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if r_sha.returncode == 0 and r_sha.stdout.strip():
            sha = r_sha.stdout.strip()
        r_st = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=root,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        if r_st.returncode == 0:
            dirty = bool(r_st.stdout.strip())
        if not dirty:
            r_untracked = subprocess.run(
                [
                    "git",
                    "status",
                    "--porcelain",
                    "--untracked-files=normal",
                    "--",
                    *PROVENANCE_SOURCE_DIRS,
                ],
                cwd=root,
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            if r_untracked.returncode == 0:
                dirty = bool(r_untracked.stdout.strip())
    except Exception:
        pass
    return sha, dirty


def _tier_summary(items: list[BenchmarkResult]) -> dict[str, Any]:
    max_err_by_metric: dict[str, float] = {}
    for b in items:
        for m in b.metrics:
            prev = max_err_by_metric.get(m.name, 0.0)
            max_err_by_metric[m.name] = round(max(prev, abs(m.diff_pct)), 4)

    evaluated_max = max(
        (b.max_abs_diff_pct for b in items if b.status in ("PASS", "CLOSE", "FAIL")),
        default=0.0,
    )
    return {
        "total": len(items),
        "pass": sum(1 for b in items if b.status == "PASS"),
        "close": sum(1 for b in items if b.status == "CLOSE"),
        "fail": sum(1 for b in items if b.status == "FAIL"),
        "pending_staad_anl": sum(1 for b in items if b.status == "PENDING_STAAD_ANL"),
        "max_abs_diff_pct": round(float(evaluated_max), 4),
        "max_error_per_metric": max_err_by_metric,
    }


def _build_discrepancy_register(results: list[BenchmarkResult]) -> list[dict[str, Any]]:
    discrepancies: list[dict[str, Any]] = []
    for b in results:
        if b.status == "FAIL":
            bad = [m.name for m in b.metrics if m.status == "FAIL"]
            discrepancies.append({
                "model_id": b.model_id,
                "tier": b.tier,
                "name": b.name,
                "severity": "FAIL",
                "summary": f"Out-of-tolerance metric(s): {', '.join(bad) if bad else 'package error'}",
            })
        elif b.status == "CLOSE":
            close_m = [f"{m.name} ({m.diff_pct:+.2f}%): {m.note}" for m in b.metrics if m.status == "CLOSE"]
            discrepancies.append({
                "model_id": b.model_id,
                "tier": b.tier,
                "name": b.name,
                "severity": "DOCUMENTED_CLOSE",
                "summary": "; ".join(close_m) or "Documented formulation variance.",
            })
        elif b.status == "PENDING_STAAD_ANL":
            discrepancies.append({
                "model_id": b.model_id,
                "tier": b.tier,
                "name": b.name,
                "severity": "PENDING_STAAD_ANL",
                "summary": f".std ready in benchmarks/staad_tier3/{b.name}/staad/; run in STAAD.Pro 2025 and drop .anl alongside. {b.notes[0] if b.notes else ''}",
            })
    return discrepancies


def run_benchmark_100(write_reports: bool = True) -> dict[str, Any]:
    t0 = time.perf_counter()
    t1 = run_tier1_suite()
    t2 = run_tier2_suite()
    t3 = run_tier3_suite()
    elapsed_sec = round(time.perf_counter() - t0, 2)

    all_results = t1 + t2 + t3
    try:
        import Pynite
        pynite_ver = getattr(Pynite, "__version__", "installed")
    except Exception:
        pynite_ver = "not installed"

    git_sha, git_dirty = _get_git_provenance()
    ts_utc = datetime.now(timezone.utc).isoformat()
    os_plat = platform.platform()

    report: dict[str, Any] = {
        "suite": f"ASEO v{ASEO_VERSION} — 100-Model Structural V&V Benchmark Suite",
        "aseo_version": ASEO_VERSION,
        "git_commit": git_sha,
        "git_dirty": git_dirty,
        "timestamp_utc": ts_utc,
        "duration_sec": elapsed_sec,
        "environment": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "scipy": scipy.__version__,
            "PyNiteFEA": pynite_ver,
            "os_platform": os_plat,
        },
        "provenance": {
            "aseo_version": ASEO_VERSION,
            "git_commit": git_sha,
            "git_dirty": git_dirty,
            "timestamp_utc": ts_utc,
            "os_platform": os_plat,
            "python": platform.python_version(),
            "numpy": np.__version__,
            "scipy": scipy.__version__,
            "Pynite": pynite_ver,
        },
        "summary": {
            "total_models": len(all_results),
            "tier1_analytical": _tier_summary(t1),
            "tier2_pynite": _tier_summary(t2),
            "tier3_staad": _tier_summary(t3),
            "total_fail": sum(1 for r in all_results if r.status == "FAIL"),
        },
        "discrepancy_register": _build_discrepancy_register(all_results),
        "models": [r.to_dict() for r in all_results],
    }

    if write_reports:
        REPORT_JSON_PATH.write_text(json.dumps(report, indent=2), encoding="utf-8")
        REPORT_MD_PATH.write_text(_render_markdown(report), encoding="utf-8")
    return report


def _render_markdown(report: dict[str, Any]) -> str:
    s = report["summary"]
    t1, t2, t3 = s["tier1_analytical"], s["tier2_pynite"], s["tier3_staad"]
    prov = report.get("provenance", {})
    env = report["environment"]
    ver_str = prov.get("aseo_version", report.get("aseo_version", ASEO_VERSION))
    sha_str = prov.get("git_commit", report["git_commit"])
    dirty_str = "dirty" if prov.get("git_dirty", report.get("git_dirty", False)) else "clean"
    os_str = prov.get("os_platform", env.get("os_platform", platform.platform()))
    pynite_str = prov.get("Pynite", env.get("PyNiteFEA", "unknown"))
    lines = [
        f"# ASEO v{ver_str} — 100-Model Structural V&V Benchmark Report",
        "",
        f"- **ASEO Version:** `{ver_str}`",
        f"- **Git Commit:** `{sha_str}` (`{dirty_str}`)",
        f"- **Generated (UTC):** `{prov.get('timestamp_utc', report['timestamp_utc'])}`",
        f"- **OS / Platform:** `{os_str}`",
        f"- **Total Runtime:** `{report['duration_sec']:.2f} s`",
        f"- **Environment:** Python `{env['python']}`, NumPy `{env['numpy']}`, SciPy `{env['scipy']}`, PyNiteFEA `{pynite_str}`",
        "",
        "## Per-Tier Scorecard",
        "",
        "| Tier | Reference | Models | PASS | CLOSE | FAIL | PENDING_STAAD_ANL | Max Error |",
        "|---|---|---:|---:|---:|---:|---:|---:|",
        f"| Tier 1 | Closed-Form Analytical / NSCP 2015 | {t1['total']} | **{t1['pass']}** | {t1['close']} | {t1['fail']} | {t1['pending_staad_anl']} | `{t1['max_abs_diff_pct']:.4f}%` |",
        f"| Tier 2 | PyNiteFEA 3D Frame Solver | {t2['total']} | **{t2['pass']}** | {t2['close']} | {t2['fail']} | {t2['pending_staad_anl']} | `{t2['max_abs_diff_pct']:.4f}%` |",
        f"| Tier 3 | Bentley STAAD.Pro V8i SS6 / 2025 | {t3['total']} | **{t3['pass']}** | {t3['close']} | {t3['fail']} | {t3['pending_staad_anl']} | `{t3['max_abs_diff_pct']:.2f}%` |",
        f"| **Total** | **All 3 Tiers** | **{s['total_models']}** | **{t1['pass'] + t2['pass'] + t3['pass']}** | **{t1['close'] + t2['close'] + t3['close']}** | **{s['total_fail']}** | **{t1['pending_staad_anl'] + t2['pending_staad_anl'] + t3['pending_staad_anl']}** | — |",
        "",
        "## Max Error Per Metric (Tier 2 PyNite & Tier 3 STAAD)",
        "",
        "| Tier | Metric | Max |Diff %| |",
        "|---|---|---:|",
    ]
    for tier_label, t_obj in (("Tier 2 (PyNite)", t2), ("Tier 3 (STAAD.Pro)", t3)):
        for m_name, m_err in sorted(t_obj.get("max_error_per_metric", {}).items()):
            lines.append(f"| {tier_label} | {m_name} | `{m_err:.4f}%` |")
    lines.extend([
        "",
        "## Discrepancy & Pending Tracker Register",
        "",
        "| Model ID | Tier | Name | Severity | Details |",
        "|---|---:|---|---|---|",
    ])
    for d in report["discrepancy_register"]:
        lines.append(f"| `{d['model_id']}` | {d['tier']} | {d['name']} | `{d['severity']}` | {d['summary']} |")

    lines.extend([
        "",
        "## Full 100-Model Benchmark Register",
        "",
        "| ID | Tier | Category | Model | Status | Max Error | Notes |",
        "|---|---:|---|---|---|---:|---|",
    ])
    for m in report["models"]:
        err_str = f"`{m['max_abs_diff_pct']:.4f}%`" if m["status"] != "PENDING_STAAD_ANL" else "—"
        note_str = "; ".join(m.get("notes", []))
        lines.append(
            f"| `{m['model_id']}` | {m['tier']} | {m['category']} | {m['name']} | **{m['status']}** | {err_str} | {note_str} |"
        )
    lines.append("")
    return "\n".join(lines)


if __name__ == "__main__":
    rep = run_benchmark_100(write_reports=True)
    s = rep["summary"]
    print(
        f"100-Model Benchmark Complete ({rep['duration_sec']}s) | "
        f"T1={s['tier1_analytical']['pass']}/30 PASS | "
        f"T2={s['tier2_pynite']['pass']}/55 PASS | "
        f"T3={s['tier3_staad']['pass']}+{s['tier3_staad']['close']} CLOSE+{s['tier3_staad']['pending_staad_anl']} PENDING / 15 | "
        f"FAIL={s['total_fail']}"
    )
    sys.exit(1 if s["total_fail"] > 0 else 0)
