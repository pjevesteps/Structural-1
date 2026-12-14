from datetime import datetime, timezone
import gc
import hashlib
import json
import logging
import os
from pathlib import Path
import shutil
import stat
import sys
import time
import tempfile
import threading
from .auth import current_user, is_valid_username
from .models import (
    ProjectState,
    clear_design_approval,
    compute_engineering_input_fingerprint,
)

logger = logging.getLogger(__name__)
_AUDIT_LOG_LOCK = threading.RLock()
_STORAGE_WRITE_LOCK = threading.RLock()

_DEFAULT_DATA_ROOT = Path(__file__).resolve().parents[2] / "data"
_DEFAULT_PROJECTS_DIR = _DEFAULT_DATA_ROOT / "projects"

# Kept as module attribute for backward compatibility with tests that monkeypatch storage.DATA_DIR
DATA_DIR = _DEFAULT_PROJECTS_DIR


def get_data_dir() -> Path:
    """
    Resolve the persistent data root dynamically at runtime:
      1. Honor monkeypatched storage.DATA_DIR (legacy test isolation).
      2. Otherwise read DATA_DIR (Railway volume) or STRUCTURAL_AI_DATA_DIR env var.
      3. Default to <repo>/data.
    """
    if DATA_DIR != _DEFAULT_PROJECTS_DIR:
        return Path(DATA_DIR).resolve().parent
    env_val = (os.getenv("DATA_DIR") or os.getenv("STRUCTURAL_AI_DATA_DIR") or "").strip()
    if env_val:
        return Path(env_val).resolve()
    return _DEFAULT_DATA_ROOT.resolve()


def get_active_data_dir() -> Path:
    """
    Resolve the active data root for the current request:
      - If a beta user is authenticated via current_user ContextVar, isolate storage under
        <DATA_DIR>/users/<username>/ and ensure subdirectories exist.
      - Otherwise return get_data_dir() (100% backward compatible when AUTH_ENABLED=false).
    """
    base_root = get_data_dir()
    user = current_user.get()
    if user and is_valid_username(user):
        user_root = (base_root / "users" / user).resolve()
        if not user_root.is_relative_to(base_root.resolve()):
            raise ValueError("User storage path escapes data root.")
        for sub in ("projects", "imports", "exports", "revisions"):
            (user_root / sub).mkdir(parents=True, exist_ok=True)
        return user_root
    return base_root


def get_projects_dir() -> Path:
    if DATA_DIR != _DEFAULT_PROJECTS_DIR and not current_user.get():
        p = Path(DATA_DIR).resolve()
    else:
        p = get_active_data_dir() / "projects"
    p.mkdir(parents=True, exist_ok=True)
    return p


def ensure_data_dirs() -> Path:
    """Create persistent volume root and required subdirectories on startup or before writes."""
    root = get_active_data_dir()
    root.mkdir(parents=True, exist_ok=True)
    get_projects_dir().mkdir(parents=True, exist_ok=True)
    (root / "imports").mkdir(parents=True, exist_ok=True)
    (root / "exports").mkdir(parents=True, exist_ok=True)
    (root / "revisions").mkdir(parents=True, exist_ok=True)
    return root


def get_exports_dir() -> Path:
    exports_dir = get_active_data_dir() / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)
    return exports_dir


def validate_project_id(project_id: str) -> str:
    """
    Strictly validate project_id as a single safe path segment:
    rejects empty strings, '..', '/', '\\', whitespace, or any character outside [A-Za-z0-9_-].
    """
    if not isinstance(project_id, str) or not project_id:
        raise ValueError("Project ID must be a non-empty string.")
    if ".." in project_id or "/" in project_id or "\\" in project_id or any(ch.isspace() for ch in project_id):
        raise ValueError("Project ID contains invalid path characters or whitespace.")
    if len(project_id) > 80:
        raise ValueError("Project ID must be 80 characters or fewer.")
    safe = "".join(ch for ch in project_id if ch.isalnum() or ch in "-_")
    if not safe or safe != project_id:
        raise ValueError("Project ID may contain only letters, numbers, hyphens and underscores.")
    if safe.upper() in {
        "CON", "PRN", "AUX", "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }:
        raise ValueError("Project ID uses a reserved OS device name.")
    return safe


def project_path(project_id: str) -> Path:
    safe = validate_project_id(project_id)
    base = get_projects_dir().resolve()
    target = (base / f"{safe}.json").resolve()
    if not target.is_relative_to(base):
        raise ValueError("Project path escapes storage directory.")
    return target


def _backups_dir(project_id: str) -> Path:
    safe = validate_project_id(project_id)
    bdir = get_active_data_dir() / "backups" / safe
    bdir.mkdir(parents=True, exist_ok=True)
    return bdir


def _compute_audit_hash(entry_without_hash: dict, prev_hash: str) -> str:
    canonical = json.dumps(entry_without_hash, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(f"{prev_hash}|{canonical}".encode("utf-8")).hexdigest()


def _last_audit_hash(log_path: Path) -> str:
    if not log_path.exists():
        return "GENESIS"
    try:
        size = log_path.stat().st_size
        if size == 0:
            return "GENESIS"
        read_bytes = min(size, 16384)
        with log_path.open("rb") as fh:
            fh.seek(size - read_bytes)
            chunk = fh.read(read_bytes).decode("utf-8", errors="ignore")
        lines = [ln.strip() for ln in chunk.splitlines() if ln.strip()]
        if not lines:
            return "GENESIS"
        last = json.loads(lines[-1])
        return str(last.get("entry_hash") or "GENESIS")
    except Exception:
        return "GENESIS"


def _append_audit_event(action: str, project_id: str, details: dict | None = None) -> None:
    """Append a tamper-evident SHA-256 hash-chained JSONL event to <active_data_dir>/audit_log.jsonl."""
    try:
        with _AUDIT_LOG_LOCK:
            log_path = get_active_data_dir() / "audit_log.jsonl"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            prev_hash = _last_audit_hash(log_path)
            body = {
                "ts": datetime.now(timezone.utc).isoformat(),
                "user": current_user.get() or "local",
                "action": action,
                "project_id": project_id,
                "details": details or {},
                "prev_hash": prev_hash,
            }
            entry_hash = _compute_audit_hash(body, prev_hash)
            entry = {**body, "entry_hash": entry_hash}
            with log_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, separators=(",", ":")) + "\n")
                fh.flush()
    except Exception as exc:
        logger.debug("Audit log write skipped for %s: %s", project_id, exc)


def verify_audit_log_integrity() -> dict:
    """Verify the SHA-256 hash chain across all hash-chained entries in audit_log.jsonl."""
    log_path = get_active_data_dir() / "audit_log.jsonl"
    if not log_path.exists():
        return {"valid": True, "entries_checked": 0, "broken_at_line": None, "reason": "No audit log yet."}
    lines = [ln.strip() for ln in log_path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    expected_prev = "GENESIS"
    checked = 0
    for idx, line in enumerate(lines, start=1):
        try:
            obj = json.loads(line)
        except Exception:
            return {"valid": False, "entries_checked": checked, "broken_at_line": idx, "reason": "Malformed JSON line."}
        if "entry_hash" not in obj:
            continue
        checked += 1
        rec_prev = obj.get("prev_hash")
        rec_hash = obj.get("entry_hash")
        body = {k: v for k, v in obj.items() if k != "entry_hash"}
        if rec_prev != expected_prev:
            return {
                "valid": False,
                "entries_checked": checked,
                "broken_at_line": idx,
                "reason": f"Chain link mismatch at line {idx}.",
            }
        recomputed = _compute_audit_hash(body, expected_prev)
        if recomputed != rec_hash:
            return {
                "valid": False,
                "entries_checked": checked,
                "broken_at_line": idx,
                "reason": f"Hash mismatch (tampered entry) at line {idx}.",
            }
        expected_prev = rec_hash
    return {"valid": True, "entries_checked": checked, "broken_at_line": None, "reason": "Hash chain intact."}


def _rotate_backup(target: Path, project_id: str, keep: int = 3) -> None:
    """Copy existing valid project JSON to rolling timestamped backup before overwriting."""
    if not target.is_file():
        return
    try:
        bdir = _backups_dir(project_id)
        ts_tag = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S_%f")
        shutil.copy2(str(target), str(bdir / f"{ts_tag}.json"))
        snaps = sorted(bdir.glob("*.json"), key=lambda p: p.name, reverse=True)
        for old in snaps[keep:]:
            try:
                old.unlink()
            except OSError:
                pass
    except Exception as exc:
        logger.debug("Backup rotation skipped for %s: %s", project_id, exc)


def replace_with_retry(src: Path | str, dst: Path | str, attempts: int = 6) -> None:
    """Atomically replace `dst` with `src`, retrying briefly on transient Windows file locks."""
    last_exc: OSError | None = None
    for attempt in range(max(1, attempts)):
        try:
            os.replace(str(src), str(dst))
            return
        except PermissionError as exc:
            last_exc = exc
            if attempt + 1 >= attempts:
                raise
            time.sleep(0.05 * (attempt + 1))
        except OSError as exc:
            if getattr(exc, "winerror", None) in {5, 32} and attempt + 1 < attempts:
                last_exc = exc
                time.sleep(0.05 * (attempt + 1))
            else:
                raise
    if last_exc is not None:
        raise last_exc


def atomic_write_bytes(target: Path, data: bytes, prefix: str | None = None) -> None:
    """
    Atomically write raw bytes to `target` using _STORAGE_WRITE_LOCK, temp file,
    flush + fsync, and os.replace() to prevent torn writes or partial reads.
    """
    target.parent.mkdir(parents=True, exist_ok=True)
    file_prefix = prefix or f".{target.stem}_"
    with _STORAGE_WRITE_LOCK:
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=str(target.parent),
                prefix=file_prefix,
                suffix=".tmp",
                delete=False,
            ) as fh:
                tmp_path = Path(fh.name)
                fh.write(data)
                fh.flush()
                try:
                    os.fsync(fh.fileno())
                except OSError:
                    pass
            replace_with_retry(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass


def atomic_write_text(
    target: Path,
    content: str,
    encoding: str = "utf-8",
    prefix: str | None = None,
) -> None:
    """Atomically write UTF-8 (or specified encoding) text to `target`."""
    atomic_write_bytes(target, content.encode(encoding), prefix=prefix)


def save_project(project: ProjectState):
    """
    Atomically persist ProjectState JSON (temp file + fsync + os.replace) with rolling
    backup rotation and structured JSONL audit logging.
    Automatically invalidates design approval if engineering inputs diverged from the
    approved fingerprint.
    """
    ad = project.analysis_design
    if ad.engineer_approved and ad.approved_input_fingerprint is not None:
        if compute_engineering_input_fingerprint(project) != ad.approved_input_fingerprint:
            clear_design_approval(ad)

    pid = project.project_info.project_id
    target = project_path(pid)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload_bytes = project.model_dump_json(indent=2).encode("utf-8")

    with _STORAGE_WRITE_LOCK:
        _rotate_backup(target, pid, keep=3)
        atomic_write_bytes(target, payload_bytes, prefix=f".{pid}_")

    _append_audit_event(
        "save_project",
        pid,
        {
            "nodes": len(project.structural_model.nodes),
            "members": len(project.structural_model.members),
            "design_approved": bool(project.analysis_design.engineer_approved),
        },
    )


CURRENT_SCHEMA_VERSION = 2


def _migrate_v0_to_v1(data: dict) -> dict:
    """v0 -> v1: Normalize legacy pre-versioned seismic flags & missing top-level containers."""
    lg = data.get("load_generation")
    if isinstance(lg, dict):
        seis = lg.get("seismic")
        if isinstance(seis, dict) and "pdelta" in seis and "use_pdelta" not in seis:
            seis["use_pdelta"] = bool(seis.pop("pdelta"))
    data.setdefault("revisions", [])
    data["schema_version"] = 1
    return data


def _migrate_v1_to_v2(data: dict) -> dict:
    """v1 -> v2: Ensure analysis_design approval audit fields exist with safe defaults."""
    ad = data.get("analysis_design")
    if isinstance(ad, dict):
        ad.setdefault("approved_at", None)
        ad.setdefault("approved_by", None)
        ad.setdefault("approved_git_commit", None)
        ad.setdefault("approved_verification_run_id", None)
        ad.setdefault("approved_release_gate", None)
        ad.setdefault("approved_unverified_override", False)
        ad.setdefault("approved_override_reason", None)
    data["schema_version"] = 2
    return data


SCHEMA_MIGRATIONS = {
    0: _migrate_v0_to_v1,
    1: _migrate_v1_to_v2,
}


def _migrate_project_dict(raw: dict) -> dict:
    """
    Run sequential, idempotent project schema migrations from persisted schema_version
    up to CURRENT_SCHEMA_VERSION before strict Pydantic validation.
    """
    if not isinstance(raw, dict):
        return raw
    data = dict(raw)
    try:
        ver = int(data.get("schema_version", 0) or 0)
    except (TypeError, ValueError):
        ver = 0
    while ver < CURRENT_SCHEMA_VERSION:
        fn = SCHEMA_MIGRATIONS.get(ver)
        if fn is None:
            break
        data = fn(data)
        ver = int(data.get("schema_version", ver + 1))
    data["schema_version"] = max(ver, CURRENT_SCHEMA_VERSION)
    return data


def load_project(project_id: str):
    path = project_path(project_id)
    if not path.exists():
        raise FileNotFoundError(project_id)
    try:
        return ProjectState.model_validate(_migrate_project_dict(json.loads(path.read_text(encoding="utf-8"))))
    except Exception as primary_exc:
        # Attempt automatic recovery from most recent valid rolling backup
        try:
            bdir = _backups_dir(project_id)
            for snap in sorted(bdir.glob("*.json"), key=lambda p: p.name, reverse=True):
                try:
                    recovered = ProjectState.model_validate(_migrate_project_dict(json.loads(snap.read_text(encoding="utf-8"))))
                    logger.warning("Recovered project %s from backup %s after primary load error: %s", project_id, snap.name, primary_exc)
                    return recovered
                except Exception:
                    continue
        except Exception as rec_exc:
            logger.warning("Backup directory recovery scan failed for %s: %s", project_id, rec_exc)
        raise primary_exc


def _derive_stage(phases_done: dict[str, bool]) -> tuple[str, str]:
    stage_labels = [
        ("08", "Module 08 · Reports & BOM", "reports"),
        ("07", "Module 07 · CAD Drawings", "drawings"),
        ("06", "Module 06 · RC Design", "designed"),
        ("05", "Module 05 · NSCP Loads", "loaded"),
        ("04", "Module 04 · Member Sizing", "sized"),
        ("03", "Module 03 · 3D Geometry", "modeled"),
        ("02", "Module 02 · Plan Import", "imported"),
        ("01", "Module 01 · Setup", "setup"),
    ]
    for key, label, status in stage_labels:
        if phases_done.get(key):
            return label, status
    return "Module 01 · Setup", "setup"


def list_projects():
    items = []
    projects_dir = get_projects_dir()
    if not projects_dir.exists():
        return items
    for path in projects_dir.glob("*.json"):
        try:
            mtime = path.stat().st_mtime
            updated_at = datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()
        except OSError:
            updated_at = datetime.now(timezone.utc).isoformat()

        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            raw = _migrate_project_dict(raw)
            # Validate full schema so corrupted/broken JSONs are surfaced cleanly instead of crashing later
            ProjectState.model_validate(raw)
            info = dict(raw["project_info"])
            info["revision_count"] = len(raw.get("revisions") or [])
            lg = raw.get("load_generation") or {}
            info["seismic_zone"] = (lg.get("seismic") or {}).get("zone", 4)
            sm = raw.get("structural_model") or {}
            ms = raw.get("member_sizing") or {}
            ad = raw.get("analysis_design") or {}
            cd = raw.get("cad_drawings") or {}
            rp = raw.get("reporting") or {}
            phases_done = {
                "01": True,
                "02": bool((raw.get("columns") or []) or len(raw.get("levels") or []) > 1),
                "03": bool(sm.get("nodes")),
                "04": bool(ms.get("member_assignments")),
                "05": bool(lg.get("generated_at")),
                "06": bool(ad.get("generated_at")),
                "07": bool(cd.get("generated_at")),
                "08": bool(rp.get("generated_at")),
            }
            stage_label, status_key = _derive_stage(phases_done)
            info["phases_done"] = phases_done
            info["updated_at"] = updated_at
            info["stage"] = stage_label
            info["status"] = status_key
            info["corrupted"] = False
            info["error"] = None
            items.append(info)
        except Exception as exc:
            err_msg = str(exc).splitlines()[0][:180] if str(exc) else "Invalid project JSON"
            items.append(
                {
                    "project_id": path.stem,
                    "project_name": f"{path.stem} (Corrupted)",
                    "location": "",
                    "design_code": "",
                    "revision_count": 0,
                    "seismic_zone": 4,
                    "phases_done": {},
                    "updated_at": updated_at,
                    "stage": "Corrupted",
                    "status": "corrupted",
                    "corrupted": True,
                    "error": err_msg,
                }
            )

    items.sort(key=lambda item: item.get("updated_at") or "", reverse=True)
    return items


def _handle_remove_readonly(func, path_str, _exc):
    try:
        os.chmod(path_str, stat.S_IWRITE)
    except OSError:
        pass
    func(path_str)


def _rmtree_safe(path: Path) -> None:
    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_handle_remove_readonly)
    else:
        shutil.rmtree(path, onerror=_handle_remove_readonly)


def delete_project(project_id: str) -> dict:
    """
    Safely delete a project's primary .json and all project-scoped artifact directories
    (imports, revisions, exports) after strict single-segment ID validation and
    Path.resolve().is_relative_to(...) confinement checks.
    """
    safe = validate_project_id(project_id)
    projects_base = get_projects_dir().resolve()
    data_root = get_active_data_dir().resolve()

    proj_file = (projects_base / f"{safe}.json").resolve()
    if not proj_file.is_relative_to(projects_base):
        raise ValueError("Project file path escapes projects directory.")

    scoped_dirs = [
        (data_root / "imports" / safe).resolve(),
        (data_root / "revisions" / safe).resolve(),
        (data_root / "exports" / safe).resolve(),
        (data_root / "exports" / "reports" / safe).resolve(),
        (data_root / "backups" / safe).resolve(),
    ]
    for d in scoped_dirs:
        if not d.is_relative_to(data_root):
            raise ValueError("Project artifact directory escapes data root.")

    exports_root = (data_root / "exports").resolve()
    export_files: list[Path] = []
    other_project_ids = {
        p.stem for p in projects_base.glob("*.json") if p.stem != safe
    } if projects_base.exists() else set()
    if exports_root.exists() and exports_root.is_relative_to(data_root):
        for candidate in exports_root.glob(f"{safe}_*"):
            # Guard against prefix collision (e.g. deleting 'tower' must not delete 'tower_v2_*')
            if any(
                oid.startswith(f"{safe}_") and (candidate.name.startswith(f"{oid}_") or candidate.stem == oid)
                for oid in other_project_ids
            ):
                continue
            resolved = candidate.resolve()
            if resolved.is_relative_to(exports_root):
                export_files.append(resolved)

    # Release any uncollected PyMuPDF / file handles on Windows before unlinking
    gc.collect()

    removed_exports = 0
    with _STORAGE_WRITE_LOCK:
        exists_any = (
            proj_file.exists()
            or any(d.exists() for d in scoped_dirs)
            or bool(export_files)
        )
        if not exists_any:
            raise FileNotFoundError(safe)

        if proj_file.exists():
            proj_file.unlink()

        for d in scoped_dirs:
            if d.exists():
                _rmtree_safe(d)

        cleanup_warnings: list[str] = []
        for ef in export_files:
            if ef.is_file():
                try:
                    ef.unlink()
                    removed_exports += 1
                except OSError as exc:
                    logger.warning("Failed to remove export file %s: %s", ef.name, exc)
                    cleanup_warnings.append(f"Failed to remove export {ef.name}: {exc}")
            elif ef.is_dir():
                _rmtree_safe(ef)
                removed_exports += 1

    _append_audit_event("delete_project", safe, {"removed_exports": removed_exports, "warnings": len(cleanup_warnings)})
    result: dict = {"deleted": True, "project_id": safe}
    if cleanup_warnings:
        result["warnings"] = cleanup_warnings
    return result
