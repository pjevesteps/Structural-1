from __future__ import annotations

from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import json
import subprocess
from types import SimpleNamespace

from backend.app.models import ProjectState
from backend.app.storage import _migrate_project_dict
from benchmarks.suite_100.runner import (
    REPORT_JSON_PATH,
    REPORT_MD_PATH,
    _get_git_provenance,
    run_benchmark_100,
)
from benchmarks.suite_100.tier1_analytical import (
    _t1_09,
    _t1_13,
    _t1_21,
    run_tier1_suite,
)
from benchmarks.suite_100.tier3_staad import run_tier3_suite
from scripts.export_staad_tier3_std import (
    TIER3_DIR,
    TIER3_SPECS,
    _derive_ubc_accidental_torsion,
    _should_strip_non_slab_diaphragms,
)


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


def test_tier3_diaphragm_strip_generalized_and_torsion_threshold():
    """NEW-ENG-05: Diaphragm stripping uses structural geometry (not slugs) and Ax<=1.001 skips ACC override."""
    stripped_slugs: list[str] = []
    sample_proj: ProjectState | None = None
    for spec in TIER3_SPECS:
        raw = json.loads((TIER3_DIR / spec.slug / "aseo_model.json").read_text(encoding="utf-8"))
        proj = ProjectState.model_validate(_migrate_project_dict(raw))
        if _should_strip_non_slab_diaphragms(proj):
            stripped_slugs.append(spec.slug)
        if spec.slug == "09_torsional_ax_irregular_3f":
            sample_proj = proj

    assert stripped_slugs == ["13_setback_tower_5f", "14_hybrid_releases_cantilever_2f"]
    assert sample_proj is not None

    # Ax <= 1.001 -> None (preserves plain UBC LOAD X/Z ±1.0 for STAAD reference parity)
    res_no_amp = SimpleNamespace(
        torsional_ax_by_floor={"2F": {"ax_x": 1.0, "ax_z": 1.001}},
        case_displacements_mm={},
    )
    assert _derive_ubc_accidental_torsion(sample_proj, analysis_results=res_no_amp) is None

    # Ax > 1.001 -> explicit (0.05 * ax_x, 0.05 * ax_z, flip_z_sign)
    res_amp = SimpleNamespace(
        torsional_ax_by_floor={"2F": {"ax_x": 1.0, "ax_z": 1.216}},
        case_displacements_mm={},
    )
    derived = _derive_ubc_accidental_torsion(sample_proj, analysis_results=res_amp)
    assert derived == (0.05, 0.0608, False)


def test_git_provenance_ignores_temp_files_but_flags_untracked_source(tmp_path: Path):
    """NEW-ENG-06: _get_git_provenance ignores untracked runtime files (data/) but flags untracked source trees."""
    def _git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=tmp_path, check=True, capture_output=True, text=True)

    _git("init")
    _git("config", "user.email", "test@example.com")
    _git("config", "user.name", "Test")
    tracked = tmp_path / "backend" / "app.py"
    tracked.parent.mkdir(parents=True, exist_ok=True)
    tracked.write_text("x = 1\n", encoding="utf-8")
    _git("add", "backend/app.py")
    _git("commit", "-m", "init")

    sha, dirty = _get_git_provenance(repo_root=tmp_path)
    assert sha and not dirty

    # Untracked runtime file under data/ must NOT mark provenance dirty (preserves 6403e87)
    audit_log = tmp_path / "data" / "audit_log.jsonl"
    audit_log.parent.mkdir(parents=True, exist_ok=True)
    audit_log.write_text("{}\n", encoding="utf-8")
    _, dirty = _get_git_provenance(repo_root=tmp_path)
    assert dirty is False

    # Untracked source file under backend/ MUST mark provenance dirty
    untracked_src = tmp_path / "backend" / "new_module.py"
    untracked_src.write_text("y = 2\n", encoding="utf-8")
    _, dirty = _get_git_provenance(repo_root=tmp_path)
    assert dirty is True

    # Removing untracked source restores clean; modifying tracked file flags dirty
    untracked_src.unlink()
    _, dirty = _get_git_provenance(repo_root=tmp_path)
    assert dirty is False
    tracked.write_text("x = 2\n", encoding="utf-8")
    _, dirty = _get_git_provenance(repo_root=tmp_path)
    assert dirty is True
