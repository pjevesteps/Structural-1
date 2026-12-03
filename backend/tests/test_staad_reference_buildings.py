"""
Automated STAAD.Pro Reference Building Regression Suite
=======================================================
Auto-discovers every populated benchmark folder under benchmarks/<slug>/
containing both aseo_model.json and staad/*.anl and asserts completeness
and engineering tolerances on every CI run.
"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.run_staad_benchmark import (
    ALLOWED_CLOSE_EXCEPTIONS,
    discover_staad_benchmarks,
    evaluate_staad_reference,
)


def test_staad_benchmark_discovery_harness_runs_cleanly():
    """Verify the benchmark discovery & tolerance spec harness loads without error."""
    found = discover_staad_benchmarks()
    assert isinstance(found, list)
    discovered_slugs = {folder.name for folder, _, _ in found}
    for slug, metric_key in ALLOWED_CLOSE_EXCEPTIONS:
        assert slug in discovered_slugs, f"Stale ALLOWED_CLOSE_EXCEPTIONS slug: {slug}"
        assert metric_key != "max_beam_mu_pos_knm", (
            "Beam positive sagging moment must strictly MATCH; exceptions are not allowed."
        )


@pytest.mark.parametrize(
    "folder,model_json,anl_path",
    discover_staad_benchmarks(),
    ids=lambda x: x.name if isinstance(x, Path) else str(x),
)
def test_staad_reference_building_matches_within_tolerances(folder: Path, model_json: Path, anl_path: Path):
    """Assert populated STAAD.Pro reference buildings meet completeness >= 80%, zero CHECK, and strict MATCH except documented formulation differences."""
    report = evaluate_staad_reference(model_json, anl_path, write_report=False)
    assert report["completeness_status"] == "COMPLETE", report
    failed_rows = [r for r in report["rows"] if r["verdict"] == "CHECK"]
    assert not failed_rows, f"Out-of-tolerance CHECK metrics in {folder.name}: {failed_rows}"
    unallowed_close = []
    for r in report["rows"]:
        if r["verdict"] == "MATCH":
            continue
        exc = ALLOWED_CLOSE_EXCEPTIONS.get((folder.name, r["key"]))
        if exc is None or abs(r["diff_pct"]) > exc["max_abs_diff_pct"]:
            unallowed_close.append(r)
    assert not unallowed_close, (
        f"Undocumented or exceeded CLOSE metrics in {folder.name}: {unallowed_close}"
    )
    assert report["unallowed_close_count"] == 0, report
