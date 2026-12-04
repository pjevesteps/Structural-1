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
    ALLOWED_MEMBER_PARITY_EXCEPTIONS,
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
    for slug, _group, _metric in ALLOWED_MEMBER_PARITY_EXCEPTIONS:
        assert slug in discovered_slugs, f"Stale ALLOWED_MEMBER_PARITY_EXCEPTIONS slug: {slug}"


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

    parity = report.get("member_parity")
    assert isinstance(parity, dict), f"Missing member_parity in {folder.name}"
    assert parity["supports"]["total_matched"] > 0
    assert parity["beams"]["total_matched"] > 0
    assert parity["columns"]["total_matched"] > 0

    sup_ry = parity["supports"]["metrics"]["ry_asd_kn"]
    bm_mn = parity["beams"]["metrics"]["mu_neg"]
    bm_mp = parity["beams"]["metrics"]["mu_pos_mid_knm"]
    bm_vu = parity["beams"]["metrics"]["vu_max_kn"]
    col_pu = parity["columns"]["metrics"]["pu_max_kn"]
    col_mu = parity["columns"]["metrics"]["mu_biaxial"]

    for name, stats in [
        ("supports.ry_asd_kn", sup_ry),
        ("beams.mu_neg", bm_mn),
        ("beams.mu_pos_mid_knm", bm_mp),
        ("beams.vu_max_kn", bm_vu),
        ("columns.pu_max_kn", col_pu),
        ("columns.mu_biaxial", col_mu),
    ]:
        assert stats["evaluated_count"] > 0, f"Zero evaluated {name} in {folder.name}"
        assert stats["median_abs_diff_pct"] is not None, f"Missing median for {name} in {folder.name}"

    assert isinstance(parity["top_outliers"], list) and len(parity["top_outliers"]) <= 5

    assert sup_ry["median_abs_diff_pct"] <= 5.0, f"{folder.name} support Ry median exceeded 5%: {sup_ry}"
    assert bm_vu["median_abs_diff_pct"] <= 5.0, f"{folder.name} beam Vu median exceeded 5%: {bm_vu}"
    col_pu_limit = ALLOWED_MEMBER_PARITY_EXCEPTIONS.get(
        (folder.name, "columns", "pu_max_kn"), {}
    ).get("max_median_abs_diff_pct", 5.0)
    assert col_pu["median_abs_diff_pct"] <= col_pu_limit, (
        f"{folder.name} column Pu median exceeded {col_pu_limit}%: {col_pu}"
    )
