import logging
import math
import re
from urllib.parse import urlsplit
from fastapi.exceptions import RequestValidationError
from contextlib import asynccontextmanager
import os
from pathlib import Path
from fastapi import FastAPI, File, HTTPException, Query, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field
from .auth import (
    SESSION_COOKIE_NAME,
    authenticate_request,
    authenticate_request_with_method,
    check_login_rate_limit,
    clear_login_failures,
    clear_session_cookie,
    create_session_token,
    current_user,
    get_client_ip,
    get_role_for_user,
    is_auth_enabled,
    is_secure_request,
    record_login_failure,
    require_roles,
    revoke_session_token,
    set_session_cookie,
    validate_csrf_origin,
    validate_production_auth_config,
    verify_credentials,
)
from .models import (
    ProjectRevisionSnapshot,
    ProjectState,
    clear_design_approval,
    compute_engineering_input_fingerprint,
)
from .profile import EngineerProfile, load_engineer_profile, save_engineer_profile
from .storage import (
    delete_project,
    ensure_data_dirs,
    get_data_dir,
    get_exports_dir,
    list_projects,
    load_project,
    save_project,
)
from .staad import write_staad_preview, simulate_placeholder
from .pdf_importer import router as pdf_importer_router
from .pdf_importer.router import _handle_error as _handle_pdf_error
from .pdf_importer.schemas import ImportDocumentState
from .geometry import router as geometry_router
from .sizing import router as sizing_router
from .loads import router as loads_router
from .design import router as design_router
from .reports import router as reports_router
from .reports.bom_engine import (
    compare_against_revision,
    create_revision_snapshot,
    get_regional_cost_presets,
    restore_revision_snapshot,
)
from .cad import router as cad_router
from .verification import router as verification_router

logger = logging.getLogger(__name__)

@asynccontextmanager
async def _lifespan(_app: FastAPI):
    validate_production_auth_config()
    ensure_data_dirs()
    yield


def _build_cors_config() -> tuple[list[str], bool]:
    raw = os.getenv(
        "CORS_ORIGINS",
        "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8000,http://127.0.0.1:8000",
    ).strip()
    if raw == "*":
        return ["*"], False
    origins = [o.strip().rstrip("/") for o in raw.split(",") if o.strip().rstrip("/")]
    if not origins:
        return ["*"], False
    return origins, True


_cors_origins, _cors_credentials = _build_cors_config()

app = FastAPI(title="AI Structural Engineering Office", version="1.2.0", lifespan=_lifespan)


@app.middleware("http")
async def _beta_auth_middleware(request: Request, call_next):
    if not is_auth_enabled():
        return await call_next(request)
    if request.method == "OPTIONS":
        return await call_next(request)
    path = request.url.path
    if not (path == "/api" or path.startswith("/api/")):
        return await call_next(request)
    if path == "/api/health" or path == "/api/auth" or path.startswith("/api/auth/"):
        return await call_next(request)

    username, auth_method = authenticate_request_with_method(request)
    if not username:
        return JSONResponse(status_code=401, content={"detail": "Authentication required"})

    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        if auth_method == "cookie":
            csrf_ok, csrf_reason = validate_csrf_origin(request)
            if not csrf_ok:
                return JSONResponse(status_code=403, content={"detail": csrf_reason})
        role = get_role_for_user(username)
        if role not in ("engineer", "admin"):
            return JSONResponse(
                status_code=403,
                content={
                    "detail": (
                        f"Insufficient permissions: role '{role}' cannot perform mutating actions. "
                        "Required role: engineer, admin."
                    )
                },
            )

    token = current_user.set(username)
    try:
        return await call_next(request)
    finally:
        current_user.reset(token)


_DEFAULT_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "frame-src 'self' blob:; "
    "worker-src 'self'; "
    "object-src 'none'; "
    "base-uri 'self'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)
_DEFAULT_PERMISSIONS_POLICY = "camera=(), microphone=(), geolocation=(), payment=(), usb=()"
_SAFE_ORIGIN_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(?::[0-9]{1,5})?$")


def _parse_analytics_origin() -> str:
    raw = os.getenv("ANALYTICS_ORIGIN", "").strip().rstrip("/")
    if not raw or not _SAFE_ORIGIN_RE.match(raw):
        return ""
    parsed = urlsplit(raw)
    if (
        parsed.scheme not in ("http", "https")
        or not parsed.netloc
        or not parsed.hostname
        or parsed.hostname.startswith(".")
        or parsed.hostname.endswith(".")
        or ".." in parsed.hostname
        or parsed.path
        or parsed.query
        or parsed.fragment
    ):
        return ""
    try:
        port = parsed.port
    except ValueError:
        return ""
    if port is not None and not (1 <= port <= 65535):
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def _build_csp_header() -> str:
    origin = _parse_analytics_origin()
    if not origin:
        return _DEFAULT_CSP
    return (
        "default-src 'self'; "
        f"script-src 'self' {origin}; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; "
        "font-src 'self' data:; "
        f"connect-src 'self' {origin}; "
        "frame-src 'self' blob:; "
        "worker-src 'self'; "
        "object-src 'none'; "
        "base-uri 'self'; "
        "form-action 'self'; "
        "frame-ancestors 'none'"
    )


def _is_force_https_enabled() -> bool:
    return os.getenv("FORCE_HTTPS", "false").strip().lower() in ("1", "true", "yes", "on")


@app.middleware("http")
async def _security_headers_middleware(request: Request, call_next):
    secure_req = is_secure_request(request)
    if (
        _is_force_https_enabled()
        and not secure_req
        and request.url.path != "/api/health"
    ):
        https_url = str(request.url.replace(scheme="https"))
        return RedirectResponse(url=https_url, status_code=308)

    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", _DEFAULT_PERMISSIONS_POLICY)
    response.headers.setdefault("Content-Security-Policy", _build_csp_header())
    if secure_req:
        response.headers.setdefault(
            "Strict-Transport-Security",
            "max-age=31536000; includeSubDomains",
        )
    return response


# Register CORSMiddleware AFTER auth middleware so CORSMiddleware is outermost
# and 401 responses still include valid CORS headers.
app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins,
    allow_credentials=_cors_credentials,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-API-Key", "X-Requested-With"],
    expose_headers=["Content-Disposition", "X-Deliverable-Status"],
)
app.include_router(pdf_importer_router)
app.include_router(geometry_router)
app.include_router(sizing_router)
app.include_router(loads_router)
app.include_router(design_router)
app.include_router(reports_router)
app.include_router(cad_router)
app.include_router(verification_router)



def _sanitize_for_json(obj):
    if isinstance(obj, float) and not math.isfinite(obj):
        return str(obj)
    if isinstance(obj, BaseException):
        return str(obj)
    if isinstance(obj, dict):
        return {k: _sanitize_for_json(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_sanitize_for_json(v) for v in obj]
    return obj


@app.exception_handler(RequestValidationError)
async def _validation_exception_handler(_request: Request, exc: RequestValidationError):
    return JSONResponse(status_code=422, content={"detail": _sanitize_for_json(exc.errors())})

@app.exception_handler(Exception)
async def _global_exception_handler(_request: Request, exc: Exception):
    import logging
    logging.getLogger(__name__).exception("Unhandled application error: %s", exc)
    return JSONResponse(status_code=500, content={"detail": "Internal server error."})


class LoginRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=256)


@app.get("/api/health")
def health():
    return {"status": "ok", "version": "1.2.0"}


@app.get("/api/auth/me")
def auth_me(request: Request):
    enabled = is_auth_enabled()
    user = authenticate_request(request) if enabled else None
    return JSONResponse(
        content={
            "auth_enabled": enabled,
            "authenticated": bool(user) if enabled else False,
            "username": user if enabled else None,
            "role": get_role_for_user(user) if (enabled and user) else ("engineer" if not enabled else None),
        },
        headers={"Cache-Control": "no-store"},
    )


@app.post("/api/auth/login")
def auth_login(payload: LoginRequest, request: Request):
    if not is_auth_enabled():
        return {"status": "ok", "username": None, "auth_enabled": False}
    client_ip = get_client_ip(request)
    allowed, retry_after = check_login_rate_limit(client_ip, username=payload.username)
    if not allowed:
        return JSONResponse(
            status_code=429,
            content={"detail": f"Too many failed login attempts. Try again in {retry_after}s."},
            headers={"Retry-After": str(retry_after)},
        )
    username = verify_credentials(payload.username, payload.password)
    if not username:
        record_login_failure(client_ip, username=payload.username)
        return JSONResponse(status_code=401, content={"detail": "Invalid username or password."})
    clear_login_failures(client_ip)
    token = create_session_token(username)
    resp = JSONResponse(content={"status": "ok", "username": username})
    set_session_cookie(resp, request, token)
    return resp


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME)
    if is_auth_enabled() and cookie_token:
        csrf_ok, csrf_reason = validate_csrf_origin(request)
        if not csrf_ok:
            return JSONResponse(status_code=403, content={"detail": csrf_reason})
        try:
            revoke_session_token(cookie_token)
        except OSError as exc:
            logger.error("Failed to persist session token revocation during logout: %s", exc)
    resp = JSONResponse(content={"status": "ok"})
    clear_session_cookie(resp, request)
    return resp


@app.get("/api/profile")
def get_profile():
    profile = load_engineer_profile()
    return JSONResponse(
        content=profile.model_dump(),
        headers={"Cache-Control": "no-store"},
    )


@app.put("/api/profile", response_model=EngineerProfile)
def put_profile(payload: EngineerProfile):
    require_roles("engineer", "admin")
    return save_engineer_profile(payload)

@app.get("/api/projects")
def projects():
    return list_projects()

@app.post("/api/projects")
def create_project(project: ProjectState):
    existing = None
    try:
        existing = load_project(project.project_info.project_id)
    except (FileNotFoundError, ValueError):
        existing = None

    incoming_fp = compute_engineering_input_fingerprint(project)
    inputs_match = (
        existing is not None
        and compute_engineering_input_fingerprint(existing) == incoming_fp
        and (
            existing.analysis_design.approved_input_fingerprint is None
            or existing.analysis_design.approved_input_fingerprint == incoming_fp
        )
    )
    if inputs_match:
        project.structural_model.engineer_approved = existing.structural_model.engineer_approved
        project.member_sizing.engineer_approved = existing.member_sizing.engineer_approved
        project.load_generation.engineer_approved = existing.load_generation.engineer_approved
        if existing.analysis_design.engineer_approved:
            # Preserve server-verified analysis_design outputs & approval metadata verbatim
            project.analysis_design = existing.analysis_design.model_copy(deep=True)
        project.analysis_design.engineer_approved = existing.analysis_design.engineer_approved
        project.analysis_design.approved_at = existing.analysis_design.approved_at
        project.analysis_design.approved_by = existing.analysis_design.approved_by
        project.analysis_design.approved_git_commit = existing.analysis_design.approved_git_commit
        project.analysis_design.approved_verification_run_id = existing.analysis_design.approved_verification_run_id
        project.analysis_design.approved_release_gate = existing.analysis_design.approved_release_gate
        project.analysis_design.approved_unverified_override = existing.analysis_design.approved_unverified_override
        project.analysis_design.approved_override_reason = existing.analysis_design.approved_override_reason
        project.analysis_design.approved_input_fingerprint = (
            existing.analysis_design.approved_input_fingerprint
            or (incoming_fp if existing.analysis_design.engineer_approved else None)
        )
    else:
        project.structural_model.engineer_approved = False
        project.member_sizing.engineer_approved = False
        project.load_generation.engineer_approved = False
        clear_design_approval(project.analysis_design)

    try:
        save_project(project)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"saved": True, "project_id": project.project_info.project_id}

@app.get("/api/projects/{project_id}")
def get_project(project_id: str):
    try:
        return load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@app.delete("/api/projects/{project_id}")
def remove_project(project_id: str):
    require_roles("engineer", "admin")
    try:
        return delete_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

@app.post("/api/projects/{project_id}/validate")
def validate_project(project_id: str):
    try:
        p = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    warnings = []
    if len(p.levels) < 2: warnings.append("At least two levels are needed for vertical members.")
    if not p.columns: warnings.append("No columns are defined.")
    if not p.beams: warnings.append("No beams are defined.")
    return {"valid_schema": True, "warnings": warnings, "engineering_review_required": True}

@app.post("/api/projects/{project_id}/staad-preview")
def staad_preview(project_id: str):
    try:
        p = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    path = get_exports_dir() / f"{p.project_info.project_id}_geometry_preview.std"
    try:
        return write_staad_preview(p, path)
    except KeyError as exc:
        raise HTTPException(status_code=422, detail=f"Invalid geometry reference: {exc}")

@app.post("/api/projects/{project_id}/simulate")
def simulate(project_id: str):
    try:
        p = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return simulate_placeholder(p)


class CreateRevisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    label: str = Field(default="Revision Snapshot", max_length=200)
    notes: str = Field(default="", max_length=1000)


@app.post("/api/projects/{project_id}/pdf-import/upload-cad", response_model=ImportDocumentState)
async def upload_cad_plan_alias(project_id: str, file: UploadFile = File(...)):
    from .pdf_importer import cad_importer as pdf_cad_importer
    from .security import MAX_CAD_UPLOAD_BYTES, read_upload_limited

    try:
        load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    safe_name, content = await read_upload_limited(
        file,
        MAX_CAD_UPLOAD_BYTES,
        (".dxf", ".dwg"),
        fallback_name="plan.dxf",
    )
    try:
        from starlette.concurrency import run_in_threadpool
        return await run_in_threadpool(pdf_cad_importer.upload_cad_plan, project_id, safe_name, content)
    except Exception as exc:
        raise _handle_pdf_error(exc)


@app.get("/api/reports/cost-presets")
def list_regional_cost_presets():
    return {"presets": get_regional_cost_presets()}


@app.post("/api/projects/{project_id}/revisions", response_model=ProjectRevisionSnapshot)
def create_project_revision(project_id: str, payload: CreateRevisionRequest):
    try:
        p = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    snap = create_revision_snapshot(p, label=payload.label, notes=payload.notes)
    p.revisions.append(snap)
    try:
        save_project(p)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return snap


@app.post("/api/projects/{project_id}/revisions/{revision_id}/restore", response_model=ProjectState)
def restore_project_revision(project_id: str, revision_id: str):
    require_roles("engineer", "admin")
    try:
        p = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        restored = restore_revision_snapshot(p, revision_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    # Restored snapshots require fresh engineer verification/sign-off
    clear_design_approval(restored.analysis_design)
    try:
        save_project(restored)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return restored


@app.get("/api/projects/{project_id}/revisions/compare")
def compare_project_revision(
    project_id: str,
    base_rev: str = Query(..., min_length=1),
):
    try:
        p = load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    try:
        return compare_against_revision(p, base_rev)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


def _static_file_response(candidate: Path) -> FileResponse:
    if candidate.name == "manifest.webmanifest":
        return FileResponse(candidate, media_type="application/manifest+json")
    if candidate.name == "sw.js":
        return FileResponse(
            candidate,
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )
    return FileResponse(candidate)


# Single-container static frontend serving (mounted AFTER all /api routers)
FRONTEND_DIST = (Path(__file__).resolve().parents[2] / "frontend" / "dist").resolve()
if FRONTEND_DIST.is_dir():
    assets_dir = FRONTEND_DIST / "assets"
    if assets_dir.is_dir():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="frontend-assets")

    @app.api_route("/{full_path:path}", methods=["GET", "HEAD"], include_in_schema=False)
    def serve_frontend_spa(full_path: str):
        if full_path == "api" or full_path.startswith("api/"):
            raise HTTPException(status_code=404, detail="API endpoint not found.")
        if full_path:
            try:
                candidate = (FRONTEND_DIST / full_path).resolve()
                if candidate.is_relative_to(FRONTEND_DIST) and candidate.is_file():
                    return _static_file_response(candidate)
            except (OSError, ValueError):
                pass
        if full_path == ".well-known" or full_path.startswith(".well-known/"):
            return JSONResponse({"detail": "Not Found"}, status_code=404)
        index_html = FRONTEND_DIST / "index.html"
        if index_html.is_file():
            return FileResponse(index_html)
        raise HTTPException(status_code=404, detail="Frontend bundle not found.")
