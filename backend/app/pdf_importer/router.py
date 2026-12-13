import importlib
import logging

from fastapi import APIRouter, Body, File, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from starlette.concurrency import run_in_threadpool

from .schemas import (
    ApplyMasterGridRequest,
    ApplyMasterGridResponse,
    AuditEntry,
    BulkReviewRequest,
    CandidateReviewUpdate,
    ChbWallCreateRequest,
    CopyOpeningsRequest,
    CopyOpeningsResponse,
    ExtractLevelsRequest,
    ExtractRequest,
    ExtractionResponse,
    ImportDocumentState,
    ImportDocumentSummary,
    InvalidPdfError,
    LevelCreateRequest,
    LevelExtractionResponse,
    LevelUpdateRequest,
    LockMasterGridRequest,
    ManualBeamRequest,
    ManualColumnRequest,
    ManualGridRequest,
    ManualGridTraceRequest,
    OpeningCreateRequest,
    PageUpdateRequest,
    PdfTooLargeError,
    PreflightDiagnosticsResponse,
    PropagateMasterGridAllRequest,
    PropagateMasterGridAllResponse,
    QuickUnitScaleRequest,
    RegionCreateRequest,
    RegionUpdateRequest,
    ScaleCalibrationRequest,
    SmartScanRequest,
    SmartScanResponse,
    SnapAndCleanRequest,
    StampMasterGridRequest,
    TransferLevelsRequest,
    TransferLevelsResponse,
    TransferRequest,
    TransferResponse,
    UpdateCadLayersRequest,
)
from ..cad.dwg_converter import DwgConverterUnavailableError


class _LazyModule:
    def __init__(self, module_name: str, package: str | None) -> None:
        self._module_name = module_name
        self._package = package
        self._mod = None

    def __getattr__(self, item: str):
        if self._mod is None:
            self._mod = importlib.import_module(self._module_name, self._package)
        return getattr(self._mod, item)


cad_importer = _LazyModule(".cad_importer", __package__)
staad_importer = _LazyModule(".staad_importer", __package__)
service = _LazyModule(".service", __package__)

router = APIRouter(
    prefix="/api/projects/{project_id}/pdf-imports",
    tags=["pdf-importer"],
)


def _handle_error(exc: Exception) -> HTTPException:
    if isinstance(exc, DwgConverterUnavailableError):
        return HTTPException(status_code=503, detail=str(exc))
    if isinstance(exc, FileNotFoundError):
        return HTTPException(status_code=404, detail=str(exc))
    if isinstance(exc, KeyError):
        return HTTPException(status_code=404, detail=str(exc.args[0] if exc.args else exc))
    if isinstance(exc, PdfTooLargeError):
        return HTTPException(status_code=413, detail=str(exc))
    if isinstance(exc, (InvalidPdfError, ValueError)):
        return HTTPException(status_code=400, detail=str(exc))
    logging.getLogger(__name__).exception("Unhandled error in pdf_importer router")
    return HTTPException(status_code=500, detail="Internal server error during plan import operation.")


@router.post("/upload-cad", response_model=ImportDocumentState)
async def upload_cad_plan_plural(project_id: str, file: UploadFile = File(...)):
    from ..security import MAX_CAD_UPLOAD_BYTES, read_upload_limited

    safe_name, content = await read_upload_limited(
        file,
        MAX_CAD_UPLOAD_BYTES,
        (".dxf", ".dwg"),
        fallback_name="plan.dxf",
    )
    try:
        return await run_in_threadpool(cad_importer.upload_cad_plan, project_id, safe_name, content)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/upload-staad", response_model=ImportDocumentState)
async def upload_staad_file(project_id: str, file: UploadFile = File(...)):
    from ..security import MAX_STAAD_UPLOAD_BYTES, read_upload_limited

    safe_name, content = await read_upload_limited(
        file,
        MAX_STAAD_UPLOAD_BYTES,
        (".std", ".txt"),
        fallback_name="model.std",
    )
    try:
        return await run_in_threadpool(staad_importer.upload_staad_model, project_id, safe_name, content)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("", response_model=ImportDocumentState)
async def upload_pdf_plan(
    project_id: str,
    file: UploadFile = File(...),
    append: bool = Query(False),
    doc_id: str | None = Query(None),
):
    from ..security import MAX_PDF_UPLOAD_BYTES, read_upload_limited

    safe_name, content = await read_upload_limited(
        file,
        MAX_PDF_UPLOAD_BYTES,
        (".pdf",),
        fallback_name="appended.pdf" if append else "plan.pdf",
        require_pdf_magic=True,
    )
    try:
        if append:
            return await run_in_threadpool(service.append_pdf, project_id, doc_id, safe_name, content)
        return await run_in_threadpool(service.upload_pdf, project_id, safe_name, content)
    except Exception as exc:
        raise _handle_error(exc)


@router.get("", response_model=list[ImportDocumentSummary])
def list_pdf_imports(project_id: str):
    try:
        return service.list_imports(project_id)
    except Exception as exc:
        raise _handle_error(exc)


@router.get("/capabilities")
def get_import_capabilities(project_id: str):
    from ..cad.dwg_converter import detect_dwg_converter
    from .inspector import get_max_import_pages

    dwg_info = detect_dwg_converter(direction="import")
    return {
        "project_id": project_id,
        "dwg_import_available": bool(dwg_info["available"]),
        "dwg_converter_backend": dwg_info["backend"],
        "dwg_install_hint": dwg_info["install_hint"],
        "max_import_pages": get_max_import_pages(),
        "supported_formats": ["PDF", "DXF_ASCII", "DXF_BINARY", "DWG", "STAAD_STD"],
    }


@router.get("/{doc_id}", response_model=ImportDocumentState)
def get_pdf_import(project_id: str, doc_id: str):
    try:
        return service.get_import(project_id, doc_id)
    except Exception as exc:
        raise _handle_error(exc)


@router.delete("/{doc_id}")
def delete_pdf_import(project_id: str, doc_id: str):
    try:
        return service.delete_import(project_id, doc_id)
    except Exception as exc:
        raise _handle_error(exc)


@router.get("/{doc_id}/audit", response_model=list[AuditEntry])
def get_pdf_import_audit(project_id: str, doc_id: str):
    try:
        return service.read_audit_log(project_id, doc_id)
    except Exception as exc:
        raise _handle_error(exc)


@router.patch("/{doc_id}/pages/{page_number}", response_model=ImportDocumentState)
def update_pdf_page(
    project_id: str,
    doc_id: str,
    page_number: int,
    payload: PageUpdateRequest,
):
    try:
        return service.update_page(project_id, doc_id, page_number, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.get("/{doc_id}/pages/{page_number}/image")
def get_pdf_page_image(project_id: str, doc_id: str, page_number: int):
    try:
        img_path = service.get_page_image_path(project_id, doc_id, page_number)
        return FileResponse(
            path=img_path,
            media_type="image/png",
            headers={"Cache-Control": "private, no-store"},
        )
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/pages/{page_number}/calibrate", response_model=ImportDocumentState)
def calibrate_pdf_page(
    project_id: str,
    doc_id: str,
    page_number: int,
    payload: ScaleCalibrationRequest,
):
    try:
        return service.calibrate_page(project_id, doc_id, page_number, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post(
    "/{doc_id}/pages/{page_number}/confirm-calibration",
    response_model=ImportDocumentState,
)
def confirm_pdf_page_calibration(project_id: str, doc_id: str, page_number: int):
    try:
        return service.confirm_calibration(project_id, doc_id, page_number)
    except Exception as exc:
        raise _handle_error(exc)


@router.post(
    "/{doc_id}/pages/{page_number}/set-unit",
    response_model=ImportDocumentState,
)
def set_pdf_page_unit(
    project_id: str,
    doc_id: str,
    page_number: int,
    payload: QuickUnitScaleRequest,
):
    try:
        return service.set_page_unit(project_id, doc_id, page_number, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post(
    "/{doc_id}/cad-layers",
    response_model=ImportDocumentState,
)
def update_cad_document_layers(
    project_id: str,
    doc_id: str,
    payload: UpdateCadLayersRequest,
):
    try:
        return cad_importer.update_cad_layers(project_id, doc_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/pages/{page_number}/extract", response_model=ExtractionResponse)
def extract_pdf_page(
    project_id: str,
    doc_id: str,
    page_number: int,
    payload: ExtractRequest | None = None,
):
    try:
        req = payload if payload is not None else ExtractRequest()
        return service.extract_page(project_id, doc_id, page_number, req)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/pages/{page_number}/smart-scan", response_model=SmartScanResponse)
def smart_scan_pdf_page(
    project_id: str,
    doc_id: str,
    page_number: int,
    payload: SmartScanRequest | None = Body(default=None),
):
    try:
        req = payload if payload is not None else SmartScanRequest()
        return service.smart_scan_page(project_id, doc_id, page_number, req)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/pages/{page_number}/extract-levels", response_model=LevelExtractionResponse)
def extract_pdf_page_levels(
    project_id: str,
    doc_id: str,
    page_number: int,
    req: ExtractLevelsRequest | None = Body(default=None),
):
    try:
        region_id = req.region_id if req is not None else None
        return service.extract_levels(project_id, doc_id, page_number, region_id=region_id)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/levels", response_model=ImportDocumentState)
def create_manual_detected_level(
    project_id: str,
    doc_id: str,
    payload: LevelCreateRequest,
):
    try:
        return service.create_manual_level(project_id, doc_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.patch("/{doc_id}/levels/{level_id}", response_model=ImportDocumentState)
def update_detected_level(
    project_id: str,
    doc_id: str,
    level_id: str,
    payload: LevelUpdateRequest,
):
    try:
        return service.update_level(project_id, doc_id, level_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.delete("/{doc_id}/levels/{level_id}", response_model=ImportDocumentState)
def delete_detected_level(project_id: str, doc_id: str, level_id: str):
    try:
        return service.delete_level(project_id, doc_id, level_id)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/transfer-levels", response_model=TransferLevelsResponse)
def transfer_approved_levels(
    project_id: str,
    doc_id: str,
    payload: TransferLevelsRequest | None = None,
):
    try:
        req = payload if payload is not None else TransferLevelsRequest()
        return service.transfer_levels(project_id, doc_id, req)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/elements/manual-grid", response_model=ImportDocumentState)
def add_manual_traced_grid_element(
    project_id: str,
    doc_id: str,
    payload: ManualGridTraceRequest,
):
    try:
        return service.add_manual_traced_grid(project_id, doc_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.delete("/{doc_id}/elements/{element_id}", response_model=ImportDocumentState)
def delete_staged_element(project_id: str, doc_id: str, element_id: str):
    try:
        return service.delete_element(project_id, doc_id, element_id)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/master-grid", response_model=ImportDocumentState)
def lock_document_master_grid(
    project_id: str,
    doc_id: str,
    payload: LockMasterGridRequest,
):
    try:
        return service.lock_master_grid(project_id, doc_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/regions", response_model=ImportDocumentState)
def create_plan_region(
    project_id: str,
    doc_id: str,
    payload: RegionCreateRequest,
):
    try:
        return service.create_region(project_id, doc_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.patch("/{doc_id}/regions/{region_id}", response_model=ImportDocumentState)
def update_plan_region(
    project_id: str,
    doc_id: str,
    region_id: str,
    payload: RegionUpdateRequest,
):
    try:
        return service.update_region(project_id, doc_id, region_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.delete("/{doc_id}/regions/{region_id}", response_model=ImportDocumentState)
def delete_plan_region(
    project_id: str,
    doc_id: str,
    region_id: str,
):
    try:
        return service.delete_region(project_id, doc_id, region_id)
    except Exception as exc:
        raise _handle_error(exc)


@router.delete("/{doc_id}/regions/{region_id}/grids", response_model=ImportDocumentState)
def clear_plan_region_grids(
    project_id: str,
    doc_id: str,
    region_id: str,
):
    try:
        return service.clear_region_grids(project_id, doc_id, region_id)
    except Exception as exc:
        raise _handle_error(exc)


@router.post(
    "/{doc_id}/regions/{target_region_id}/stamp-master-grid",
    response_model=ImportDocumentState,
)
def stamp_master_grid_to_region(
    project_id: str,
    doc_id: str,
    target_region_id: str,
    payload: StampMasterGridRequest,
):
    try:
        return service.stamp_master_grid(project_id, doc_id, target_region_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post(
    "/{doc_id}/regions/{target_region_id}/apply-master-grid",
    response_model=ApplyMasterGridResponse,
)
def apply_master_grid_to_region(
    project_id: str,
    doc_id: str,
    target_region_id: str,
    payload: ApplyMasterGridRequest,
):
    try:
        return service.apply_master_grid(project_id, doc_id, target_region_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post(
    "/{doc_id}/propagate-master-grid-all",
    response_model=PropagateMasterGridAllResponse,
)
def propagate_master_grid_to_all_regions(
    project_id: str,
    doc_id: str,
    payload: PropagateMasterGridAllRequest,
):
    try:
        return service.propagate_master_grid_all(project_id, doc_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/openings", response_model=ImportDocumentState)
def create_polygon_opening(
    project_id: str,
    doc_id: str,
    payload: OpeningCreateRequest,
):
    try:
        return service.create_opening(project_id, doc_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.delete("/{doc_id}/openings/{opening_id}", response_model=ImportDocumentState)
def delete_polygon_opening(project_id: str, doc_id: str, opening_id: str):
    try:
        return service.delete_opening(project_id, doc_id, opening_id)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/chb-walls", response_model=ImportDocumentState)
def create_chb_wall_line(
    project_id: str,
    doc_id: str,
    payload: ChbWallCreateRequest,
):
    try:
        return service.create_chb_wall(project_id, doc_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.delete("/{doc_id}/chb-walls/{wall_id}", response_model=ImportDocumentState)
def delete_chb_wall_line(project_id: str, doc_id: str, wall_id: str):
    try:
        return service.delete_chb_wall(project_id, doc_id, wall_id)
    except Exception as exc:
        raise _handle_error(exc)


@router.post(
    "/{doc_id}/regions/{target_region_id}/copy-openings",
    response_model=CopyOpeningsResponse,
)
def copy_region_openings(
    project_id: str,
    doc_id: str,
    target_region_id: str,
    payload: CopyOpeningsRequest,
):
    try:
        return service.copy_openings(project_id, doc_id, target_region_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/candidates/columns", response_model=ImportDocumentState)
def add_manual_column_candidate(
    project_id: str,
    doc_id: str,
    payload: ManualColumnRequest,
):
    try:
        return service.add_manual_column(project_id, doc_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/candidates/grids", response_model=ImportDocumentState)
def add_manual_grid_candidate(
    project_id: str,
    doc_id: str,
    payload: ManualGridRequest,
):
    try:
        return service.add_manual_grid(project_id, doc_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/candidates/beams", response_model=ImportDocumentState)
def add_manual_beam_candidate(
    project_id: str,
    doc_id: str,
    payload: ManualBeamRequest,
):
    try:
        return service.add_manual_beam(project_id, doc_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/snap-and-clean", response_model=ImportDocumentState)
def snap_and_clean_candidates(
    project_id: str,
    doc_id: str,
    payload: SnapAndCleanRequest | None = Body(default=None),
):
    try:
        req = payload if payload is not None else SnapAndCleanRequest()
        return service.snap_and_clean(project_id, doc_id, req)
    except Exception as exc:
        raise _handle_error(exc)


@router.get("/{doc_id}/pages/{page_number}/diagnostics", response_model=PreflightDiagnosticsResponse)
def get_page_preflight_diagnostics(
    project_id: str,
    doc_id: str,
    page_number: int,
    region_id: str | None = Query(default=None),
):
    try:
        return service.get_preflight_diagnostics(project_id, doc_id, page_number, region_id=region_id)
    except Exception as exc:
        raise _handle_error(exc)


@router.patch("/{doc_id}/candidates/{candidate_id}", response_model=ImportDocumentState)
def review_candidate(
    project_id: str,
    doc_id: str,
    candidate_id: str,
    payload: CandidateReviewUpdate,
):
    try:
        return service.update_candidate(project_id, doc_id, candidate_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/candidates/bulk-review", response_model=ImportDocumentState)
def bulk_review(
    project_id: str,
    doc_id: str,
    payload: BulkReviewRequest,
):
    try:
        return service.bulk_review_candidates(project_id, doc_id, payload)
    except Exception as exc:
        raise _handle_error(exc)


@router.post("/{doc_id}/transfer", response_model=TransferResponse)
def transfer_approved_to_project(
    project_id: str,
    doc_id: str,
    payload: TransferRequest | None = None,
):
    try:
        req = payload if payload is not None else TransferRequest()
        return service.transfer_approved(project_id, doc_id, req)
    except Exception as exc:
        raise _handle_error(exc)
