from __future__ import annotations

from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from benchmarks.suite_100.runner import REPORT_JSON_PATH, REPORT_MD_PATH, run_benchmark_100
from benchmarks.suite_100.tier1_analytical import (
    _t1_09,
    _t1_13,
    _t1_21,
    run_tier1_suite,
)
from benchmarks.suite_100.tier3_staad import run_tier3_suite
from scripts.export_staad_tier3_std import TIER3_DIR, TIER3_SPECS


# ---------------------------------------------------------------------------
# Fast Default-CI Smoke Tests (Always Run in Default `pytest`)
# ---------------------------------------------------------------------------

def test_benchmark_100_smoke_tier1_and_tier3_packages():
    """Fast default-CI smoke check: representative Tier 1 mechanics + all 9 Tier 3 .std packages."""
    for builder in (_t1_09, _t1_13, _t1_21):
        r = builder()
        assert r.status == "PASS", f"{r.model_id} failed: {r.metrics}"

    for spec in TIER3_SPECS:
        pkg_dir = TIER3_DIR / spec.slug
        assert (pkg_dir / "aseo_model.json").is_file(), f"Missing aseo_model.json in {spec.slug}"
        std_file = pkg_dir / "staad" / f"{spec.slug}.std"
        assert std_file.is_file(), f"Missing {std_file}"
        txt = std_file.read_text(encoding="utf-8")
        assert "PERFORM ANALYSIS" in txt
        if spec.slug in ("07_dynamic_rsa_3f", "08_closely_spaced_modes_4f"):
            assert "SPECTRUM CQC" in txt
            assert "DAMP 0.05" in txt


def test_benchmark_100_smoke_pynite_rotated_column_and_frame():
    """Fast default-CI smoke check for PyNite parity (skips gracefully when PyNiteFEA is absent)."""
    pytest.importorskip("Pynite")
    from benchmarks.suite_100.tier2_pynite import (
        build_tier2_specs,
        evaluate_tier2_model,
        verify_rotated_column_axis_parity,
    )

    rot_metrics = verify_rotated_column_axis_parity(angles=(0.0, 30.0, 90.0))
    assert all(m.status == "PASS" for m in rot_metrics), rot_metrics
    assert max(abs(m.diff_pct) for m in rot_metrics) <= 0.01

    spec0 = build_tier2_specs()[2]  # 2F 2x2 Regular
    r0 = evaluate_tier2_model(spec0)
    assert r0.status == "PASS", r0.metrics
    assert r0.max_abs_diff_pct <= 0.5


# ---------------------------------------------------------------------------
# Full 100-Model Structural V&V Suite (`pytest -m benchmark100 -v`)
# ---------------------------------------------------------------------------

@pytest.mark.benchmark100
def test_tier1_all_30_analytical_benchmarks():
    results = run_tier1_suite()
    assert len(results) == 30
    fails = [r for r in results if r.status != "PASS"]
    assert not fails, [(r.model_id, r.metrics) for r in fails]


@pytest.mark.benchmark100
def test_tier2_all_55_pynite_benchmarks():
    pytest.importorskip("Pynite")
    from benchmarks.suite_100.tier2_pynite import run_tier2_suite, verify_rotated_column_axis_parity

    rot = verify_rotated_column_axis_parity()
    assert all(m.status == "PASS" for m in rot), rot

    results = run_tier2_suite()
    assert len(results) == 55
    fails = [r for r in results if r.status != "PASS"]
    assert not fails, [(r.model_id, r.metrics) for r in fails]


@pytest.mark.benchmark100
def test_tier3_all_15_staad_benchmarks():
    results = run_tier3_suite()
    assert len(results) == 15
    fails = [r for r in results if r.status == "FAIL"]
    assert not fails, [(r.model_id, r.notes, r.metrics) for r in fails]
    assert sum(1 for r in results if r.status == "PASS") == 15
    existing_pass_or_close = [r for r in results[:6] if r.status in ("PASS", "CLOSE")]
    assert len(existing_pass_or_close) == 6


@pytest.mark.benchmark100
def test_run_full_100_model_suite_and_generate_reports():
    pytest.importorskip("Pynite")
    report = run_benchmark_100(write_reports=True)
    summary = report["summary"]
    assert summary["total_models"] == 100
    assert summary["tier1_analytical"]["pass"] == 30
    assert summary["tier2_pynite"]["pass"] == 55
    assert summary["tier3_staad"]["total"] == 15
    assert summary["tier3_staad"]["pass"] == 15
    total_pass = (
        summary["tier1_analytical"]["pass"]
        + summary["tier2_pynite"]["pass"]
        + summary["tier3_staad"]["pass"]
    )
    assert total_pass == 100
    assert summary["total_fail"] == 0
    assert REPORT_JSON_PATH.is_file()
    assert REPORT_MD_PATH.is_file()
    md = REPORT_MD_PATH.read_text(encoding="utf-8")
    assert "ASEO v1.2.0 — 100-Model Structural V&V Benchmark Report" in md
    assert "Discrepancy & Pending Tracker Register" in md
