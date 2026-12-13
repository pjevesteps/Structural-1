"""
Centralized Upload Validation & Security Guards
===============================================
Enforces strict file extension allowlists, maximum payload size limits,
filename sanitization (anti path-traversal / null-byte injection), and
magic-byte inspection for uploaded engineering files (.pdf, .dxf, .dwg, .std, .anl).
"""
from __future__ import annotations

from pathlib import Path
from fastapi import HTTPException, UploadFile

MAX_PDF_UPLOAD_BYTES = 50 * 1024 * 1024    # 50 MB
MAX_CAD_UPLOAD_BYTES = 50 * 1024 * 1024    # 50 MB
MAX_STAAD_UPLOAD_BYTES = 25 * 1024 * 1024  # 25 MB
UPLOAD_CHUNK_BYTES = 64 * 1024             # 64 KB


_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def sanitize_filename(filename: str | None, fallback: str = "upload.bin") -> str:
    """Strip directory components, null bytes, and unsafe control characters."""
    raw = (filename or "").replace("\x00", "").replace("\\", "/").strip()
    name = Path(raw).name if raw else fallback
    safe = "".join(ch for ch in name if ch.isalnum() or ch in "._- ()").strip(" .")
    if not safe or safe in (".", "..") or Path(safe).stem.upper() in _WIN_RESERVED:
        return fallback
    return safe


def validate_upload_bytes(
    filename: str | None,
    data: bytes,
    allowed_exts: tuple[str, ...],
    max_bytes: int,
    require_pdf_magic: bool = False,
) -> str:
    """
    Validate uploaded bytes and return a sanitized basename.
    Raises HTTP 400 for empty/invalid/spoofed files and HTTP 413 for oversized payloads.
    """
    if not data:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(data) > max_bytes:
        max_mb = max_bytes / (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"Uploaded file exceeds maximum allowed size ({max_mb:.0f} MB).",
        )
    safe_name = sanitize_filename(filename)
    ext = Path(safe_name).suffix.lower()
    allowed_norm = tuple(e.lower() for e in allowed_exts)
    if ext not in allowed_norm:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext or 'none'}'. Allowed: {', '.join(allowed_norm)}.",
        )
    if require_pdf_magic and not data[:8].startswith(b"%PDF-"):
        raise HTTPException(
            status_code=400,
            detail="Uploaded file failed PDF header validation (missing %PDF- signature).",
        )
    return safe_name


async def read_upload_limited(
    upload: UploadFile,
    max_bytes: int,
    allowed_exts: tuple[str, ...],
    *,
    fallback_name: str = "upload.bin",
    require_pdf_magic: bool = False,
    chunk_size: int = UPLOAD_CHUNK_BYTES,
) -> tuple[str, bytes]:
    """
    Validate filename/extension first, then read an UploadFile in 64 KB chunks,
    raising HTTP 413 immediately if payload exceeds max_bytes before buffering all bytes.
    """
    safe_name = sanitize_filename(upload.filename, fallback=fallback_name)
    ext = Path(safe_name).suffix.lower()
    allowed_norm = tuple(e.lower() for e in allowed_exts)
    if ext not in allowed_norm:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file type '{ext or 'none'}'. Allowed: {', '.join(allowed_norm)}.",
        )

    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload.read(chunk_size)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            max_mb = max_bytes / (1024 * 1024)
            raise HTTPException(
                status_code=413,
                detail=f"Uploaded file exceeds maximum allowed size ({max_mb:.0f} MB).",
            )
        chunks.append(chunk)

    data = b"".join(chunks)
    if not data:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if require_pdf_magic and not data[:8].startswith(b"%PDF-"):
        raise HTTPException(
            status_code=400,
            detail="Uploaded file failed PDF header validation (missing %PDF- signature).",
        )
    if ext == ".dwg" and not data[:4].startswith(b"AC10"):
        raise HTTPException(
            status_code=400,
            detail="Uploaded .dwg file failed header validation (missing AutoCAD AC10 signature).",
        )
    if ext == ".std" and b"\x00" in data[:4096]:
        raise HTTPException(
            status_code=400,
            detail="Uploaded .std file appears to be binary (contains NUL bytes); expected ASCII STAAD.Pro text.",
        )
    return safe_name, data
