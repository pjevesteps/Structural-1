from fastapi import APIRouter, HTTPException
from fastapi.responses import Response

from .engine import (
    build_verification_pdf,
    get_verification_status,
    run_verification_suite,
)

router = APIRouter(prefix="/api/verification", tags=["verification"])


from ..storage import verify_audit_log_integrity


@router.get("/audit-integrity")
def api_audit_integrity():
    """Verify SHA-256 tamper-evident hash chain across audit_log.jsonl."""
    return verify_audit_log_integrity()


@router.get("/status")
def api_verification_status():
    """Return latest verification run, release gate status, and persisted run history."""
    return get_verification_status()


@router.post("/run")
def api_verification_run():
    """Execute the full independent V&V benchmark suite live and persist the result."""
    latest = run_verification_suite(persist=True)
    status = get_verification_status()
    status["latest_run"] = latest
    return status


@router.get("/report/pdf")
def api_verification_report_pdf():
    """
    Download the A4 Software Verification & Validation Certificate PDF.
    Returns HTTP 409 if no verification run has been recorded yet (call POST /api/verification/run first).
    UNVERIFIED_BUILD runs are watermarked accordingly and never presented as verified.
    """
    status = get_verification_status()
    latest = status.get("latest_run")
    if latest is None:
        raise HTTPException(
            status_code=409,
            detail="No verification run recorded yet. Execute POST /api/verification/run first.",
        )
    else:
        latest = {
            **latest,
            "release_gate": status.get("release_gate", latest.get("release_gate")),
            "gate_reason": status.get("gate_reason", latest.get("gate_reason")),
        }
    pdf_bytes = build_verification_pdf(latest)
    gate_tag = "VERIFIED" if latest.get("release_gate") == "VERIFIED_RELEASE" else "UNVERIFIED"
    filename = f"ASEO_VV_Certificate_{latest.get('run_id', 'RUN')}_{gate_tag}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
