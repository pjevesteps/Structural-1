"""
ASEO Production Backup, Restore Drill & Verification Script
===========================================================
1. Archives the active ASEO data directory into a timestamped .tar.gz snapshot
2. Verifies the SHA-256 hash chain on audit_log.jsonl
3. Performs an isolated restore drill in a temporary directory and validates
   every restored ProjectState JSON via the versioned schema migration loader
4. Executes the 15-benchmark Verification Engine and asserts VERIFIED_RELEASE

Usage:
  python scripts/backup_and_verify.py --out-dir ./backups_out
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tarfile
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.models import ProjectState
from backend.app.storage import (
    _migrate_project_dict,
    get_active_data_dir,
    verify_audit_log_integrity,
)
from backend.app.verification.engine import run_verification_suite


def run_backup_and_drill(out_dir: Path, skip_vv: bool = False) -> dict:
    data_dir = get_active_data_dir()
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%SZ")
    archive_path = out_dir / f"aseo_backup_{stamp}.tar.gz"

    # 1. Create compressed backup archive
    with tarfile.open(archive_path, "w:gz") as tar:
        if data_dir.exists():
            tar.add(data_dir, arcname="data")

    # 2. Verify SHA-256 audit hash chain
    audit = verify_audit_log_integrity()

    # 3. Restore drill in isolated temp directory
    restored_ok = 0
    restored_failed: list[str] = []
    with tempfile.TemporaryDirectory(prefix="aseo_restore_drill_") as tmp:
        with tarfile.open(archive_path, "r:gz") as tar:
            tar.extractall(path=tmp, filter="data")
        proj_dir = Path(tmp) / "data" / "projects"
        if proj_dir.is_dir():
            for jf in sorted(proj_dir.glob("*.json")):
                try:
                    raw = json.loads(jf.read_text(encoding="utf-8"))
                    ProjectState.model_validate(_migrate_project_dict(raw))
                    restored_ok += 1
                except Exception as exc:
                    restored_failed.append(f"{jf.name}: {exc}")

    # 4. Run live 15-benchmark Release Gate check
    vv_gate = "SKIPPED"
    if not skip_vv:
        vv = run_verification_suite(persist=False)
        vv_gate = vv["release_gate"]

    summary = {
        "archive_path": str(archive_path),
        "archive_bytes": archive_path.stat().st_size,
        "audit_integrity": audit,
        "restored_projects_ok": restored_ok,
        "restored_projects_failed": restored_failed,
        "release_gate": vv_gate,
    }
    return summary


def main() -> None:
    ap = argparse.ArgumentParser(description="ASEO Backup, Restore Drill & V&V Verification")
    ap.add_argument("--out-dir", default=str(ROOT / "backups_out"), help="Output directory for .tar.gz archive")
    ap.add_argument("--skip-vv", action="store_true", help="Skip 15-benchmark V&V check")
    args = ap.parse_args()

    res = run_backup_and_drill(Path(args.out_dir), skip_vv=args.skip_vv)
    print(json.dumps(res, indent=2))
    if not res["audit_integrity"]["valid"] or res["restored_projects_failed"]:
        sys.exit(1)
    if not args.skip_vv and res["release_gate"] != "VERIFIED_RELEASE":
        sys.exit(1)


if __name__ == "__main__":
    main()
