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
    discover_staad_benchmarks,
    evaluate_staad_reference,
)


def test_staad_benchmark_discovery_harness_runs_cleanly():
    """Verify the benchmark discovery & tolerance spec harness loads without error."""
    found = discover_staad_benchmarks()
    assert isinstance(found, list)


@pytest.mark.parametrize(
    "folder,model_json,anl_path",
    discover_staad_benchmarks(),
    ids=lambda x: x.name if isinstance(x, Path) else str(x),
)
def test_staad_reference_building_matches_within_tolerances(folder: Path, model_json: Path, anl_path: Path):
    """Assert populated STAAD.Pro reference buildings meet completeness >= 80% and documented tolerances."""
    report = evaluate_staad_reference(model_json, anl_path, write_report=False)
    assert report["completeness_status"] == "COMPLETE", report
    failed_rows = [r for r in report["rows"] if r["verdict"] == "CHECK"]
    assert not failed_rows, f"Out-of-tolerance metrics in {folder.name}: {failed_rows}"
