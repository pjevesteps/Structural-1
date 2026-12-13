from datetime import datetime, timezone
from typing import Literal
import uuid

from fastapi import APIRouter, File, HTTPException, UploadFile
from starlette.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field

from .. import storage
from ..models import (
    AnalysisDesignState,
    DesignCheckIssue,
    DesignParameters,
    MemberOverrideRequest,
    PinDesignSnapshotRequest,
    RetainingWallInput,
    RoofTrussInput,
    SoilInvestigationParams,
    StairDesignInput,
    compute_engineering_input_fingerprint,
)
from .auto_resolve import AutoResolveRequest, AutoResolveResponse, run_auto_resolve
from .calc_trace import MemberCalculationTrace, build_member_calculation_trace
from .foundation_suite import cluster_connected_clashes
from .rc_design import (
    export_schedules_csv,
    override_member_design,
    recompute_foundations_in_place,
    run_analysis_and_design,
    run_design_from_anl,
)
from .retaining_wall import design_retaining_wall, resolve_wall_allowable_bearing_kpa
from .secondary_elements import design_roof_truss, design_stair, design_strap_footing

router = APIRouter(
    prefix="/api/projects/{project_id}/design",
    tags=["analysis-design"],
)


class RunDesignRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    params: DesignParameters | None = None


def _load_or_404(project_id: str):
    try:
        return storage.load_project(project_id)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="Project not found.")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


def _sync_retaining_wall_qa(project, new_qa: float) -> None:
    """Propagate project soil qa updates to retaining walls configured to inherit project qa."""
    for rw in project.analysis_design.retaining_wall_inputs:
        if rw.inherit_project_soil_qa:
            rw.allowable_bearing_kpa = new_qa


def _refresh_secondary_design_issues(project) -> tuple[list, list]:
    """Rebuild SLAB_FAIL and RETAINING_WALL_FAIL issues and return (fail_slabs, fail_rws)."""
    ad = project.analysis_design
    ad.validation_issues = [
        iss
        for iss in ad.validation_issues
        if iss.code not in ("SLAB_FAIL", "RETAINING_WALL_FAIL")
    ]
    fail_slabs = [s for s in ad.slab_designs if s.status != "PASS"]
    if fail_slabs:
        ad.validation_issues.append(
            DesignCheckIssue(
                severity="error",
                code="SLAB_FAIL",
                message=(
                    f"{len(fail_slabs)} slab panel(s) failed NSCP 2015 thickness/flexure checks "
                    f"({', '.join(s.panel_id for s in fail_slabs[:5])}). "
                    "Increase slab thickness in Module 04 or run Auto-Resolve."
                ),
            )
        )
    fail_rws = [rw for rw in ad.retaining_wall_designs if rw.status != "PASS"]
    if fail_rws:
        ad.validation_issues.append(
            DesignCheckIssue(
                severity="error",
                code="RETAINING_WALL_FAIL",
                message=(
                    f"{len(fail_rws)} retaining wall(s) failed stability/strength checks "
                    f"({', '.join(rw.wall_id for rw in fail_rws[:5])}). "
                    "Increase base width/stem thickness or run Auto-Resolve."
                ),
            )
        )
    return fail_slabs, fail_rws


@router.post("/run", response_model=AnalysisDesignState)
def run_internal_design(project_id: str, payload: RunDesignRequest | None = None):
    project = _load_or_404(project_id)
    req = payload if payload is not None else RunDesignRequest()
    if req.params is not None:
        new_qa = float(req.params.soil_bearing_qa_kpa)
        _sync_retaining_wall_qa(project, new_qa)
    try:
        state, _ = run_analysis_and_design(project, params=req.params)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    project.analysis_design = state
    # Keep project.soil_investigation synchronized with Module 06 governing soil params
    if state.params is not None:
        project.soil_investigation.allowable_bearing_kpa = state.params.soil_bearing_qa_kpa
        project.soil_investigation.embedment_depth_m = state.params.footing_embedment_m
        project.soil_investigation.soil_unit_weight_kn_m3 = state.params.soil_unit_weight_kn_m3
    storage.save_project(project)
    return state


@router.post("/auto-resolve", response_model=AutoResolveResponse)
def auto_resolve_design(project_id: str, payload: AutoResolveRequest | None = None):
    project = _load_or_404(project_id)
    req = payload if payload is not None else AutoResolveRequest()
    try:
        result = run_auto_resolve(project, req)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    storage.save_project(project)
    return result


@router.post("/upload-anl", response_model=AnalysisDesignState)
async def upload_staad_anl(project_id: str, file: UploadFile = File(...)):
    project = _load_or_404(project_id)
    from ..security import MAX_STAAD_UPLOAD_BYTES, read_upload_limited

    safe_name, raw_bytes = await read_upload_limited(
        file,
        MAX_STAAD_UPLOAD_BYTES,
        (".anl", ".txt"),
        fallback_name="uploaded.anl",
    )
    anl_text = raw_bytes.decode("utf-8", errors="replace")

    try:
        state, _ = await run_in_threadpool(
            run_design_from_anl,
            project,
            anl_text=anl_text,
            filename=safe_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    project.analysis_design = state
    # Keep project.soil_investigation synchronized with Module 06 governing soil params
    if state.params is not None:
        project.soil_investigation.allowable_bearing_kpa = state.params.soil_bearing_qa_kpa
        project.soil_investigation.embedment_depth_m = state.params.footing_embedment_m
        project.soil_investigation.soil_unit_weight_kn_m3 = state.params.soil_unit_weight_kn_m3
    storage.save_project(project)
    return state


class DesignApproveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    allow_unverified_override: bool = False
    override_reason: str = ""


@router.post("/approve", response_model=AnalysisDesignState)
def approve_design(project_id: str, body: DesignApproveRequest | None = None):
    from ..auth import require_roles

    require_roles("engineer", "admin")
    project = _load_or_404(project_id)
    ad = project.analysis_design
    if ad.generated_at is None:
        raise HTTPException(
            status_code=400,
            detail="Analysis & RC design have not been run yet. Run Module 06 first.",
        )

    # Refresh blocking error diagnostics for slabs and retaining walls
    fail_slabs, fail_rws = _refresh_secondary_design_issues(project)

    errors = [iss for iss in ad.validation_issues if iss.severity == "error"]
    failing_members = (
        sum(1 for b in ad.beam_designs if b.status == "FAIL")
        + sum(1 for c in ad.column_designs if c.status == "FAIL")
        + sum(1 for f in ad.footing_designs if f.status == "FAIL")
        + sum(1 for cf in ad.combined_footing_designs if cf.status == "FAIL")
        + (1 if (ad.mat_foundation_design is not None and ad.mat_foundation_design.status == "FAIL") else 0)
        + sum(1 for d in ad.story_drifts if d.status == "FAIL")
        + len(fail_slabs)
        + len(fail_rws)
    )
    if errors or failing_members > 0:
        detail = (
            errors[0].message
            if errors
            else f"{failing_members} failing structural strength/stability check(s) remain."
        )
        raise HTTPException(
            status_code=400,
            detail=f"Cannot approve design while failing checks remain: {detail}",
        )

    from datetime import datetime, timezone
    from ..auth import current_user
    from ..verification.engine import get_git_commit_sha, get_verification_status

    vv_status = get_verification_status()
    gate = vv_status.get("release_gate", "UNVERIFIED_BUILD")
    req = body or DesignApproveRequest()
    override_used = False
    override_reason: str | None = None

    if gate != "VERIFIED_RELEASE":
        if not req.allow_unverified_override or len(req.override_reason.strip()) < 10:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Software Release Gate is {gate}. Run the Engineering Verification Center "
                    "(V&V Center) to certify this build, or provide allow_unverified_override=true "
                    "with a documented override_reason (min 10 chars) for controlled evaluation."
                ),
            )
        override_used = True
        override_reason = req.override_reason.strip()

    latest_vv = vv_status.get("latest_run") or {}
    ad.engineer_approved = True
    ad.approved_at = datetime.now(timezone.utc).isoformat()
    ad.approved_by = current_user.get() or "local_engineer"
    ad.approved_git_commit = get_git_commit_sha()
    ad.approved_verification_run_id = latest_vv.get("run_id")
    ad.approved_release_gate = gate
    ad.approved_unverified_override = override_used
    ad.approved_override_reason = override_reason
    ad.approved_input_fingerprint = compute_engineering_input_fingerprint(project)
    storage.save_project(project)
    return ad


@router.get("/export-csv")
def export_design_csv(project_id: str):
    project = _load_or_404(project_id)
    if project.analysis_design.generated_at is None:
        raise HTTPException(
            status_code=400,
            detail="Run Analysis & RC Design before exporting reinforcement schedules.",
        )
    csv_text = export_schedules_csv(project)
    return PlainTextResponse(
        content=csv_text,
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="{project_id}_rc_schedules.csv"',
        },
    )


class StrapFootingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    strap_id: str = "SF-1"
    exterior_node_id: int
    interior_node_id: int


@router.post("/retaining-walls", response_model=AnalysisDesignState)
def upsert_retaining_wall(project_id: str, payload: RetainingWallInput):
    project = _load_or_404(project_id)
    ad = project.analysis_design
    normalized = payload.model_copy(deep=True)
    if normalized.start_xyz_m is not None and normalized.end_xyz_m is not None:
        from math import hypot as _hypot
        spatial_len = _hypot(
            normalized.end_xyz_m[0] - normalized.start_xyz_m[0],
            normalized.end_xyz_m[2] - normalized.start_xyz_m[2],
        )
        if spatial_len >= 0.5:
            normalized.total_length_m = round(spatial_len, 2)
    if normalized.inherit_project_soil_qa:
        normalized.allowable_bearing_kpa = resolve_wall_allowable_bearing_kpa(project, normalized)
    ad.retaining_wall_inputs = [
        x for x in ad.retaining_wall_inputs if x.wall_id != normalized.wall_id
    ] + [normalized]
    ad.retaining_wall_designs = [design_retaining_wall(project, rw) for rw in ad.retaining_wall_inputs]
    _refresh_secondary_design_issues(project)
    storage.save_project(project)
    return ad


@router.delete("/retaining-walls/{wall_id}", response_model=AnalysisDesignState)
def delete_retaining_wall(project_id: str, wall_id: str):
    project = _load_or_404(project_id)
    ad = project.analysis_design
    ad.retaining_wall_inputs = [x for x in ad.retaining_wall_inputs if x.wall_id != wall_id]
    ad.retaining_wall_designs = [x for x in ad.retaining_wall_designs if x.wall_id != wall_id]
    _refresh_secondary_design_issues(project)
    storage.save_project(project)
    return ad


@router.post("/stairs", response_model=AnalysisDesignState)
def upsert_stair(project_id: str, payload: StairDesignInput):
    project = _load_or_404(project_id)
    ad = project.analysis_design
    ad.stair_inputs = [x for x in ad.stair_inputs if x.stair_id != payload.stair_id] + [payload]
    ad.stair_designs = [design_stair(project, st) for st in ad.stair_inputs]
    storage.save_project(project)
    return ad


@router.delete("/stairs/{stair_id}", response_model=AnalysisDesignState)
def delete_stair(project_id: str, stair_id: str):
    project = _load_or_404(project_id)
    ad = project.analysis_design
    ad.stair_inputs = [x for x in ad.stair_inputs if x.stair_id != stair_id]
    ad.stair_designs = [x for x in ad.stair_designs if x.stair_id != stair_id]
    storage.save_project(project)
    return ad


@router.post("/roof-trusses", response_model=AnalysisDesignState)
def upsert_roof_truss(project_id: str, payload: RoofTrussInput):
    project = _load_or_404(project_id)
    ad = project.analysis_design
    ad.roof_truss_inputs = [x for x in ad.roof_truss_inputs if x.truss_id != payload.truss_id] + [payload]
    ad.roof_truss_designs = [design_roof_truss(project, tr) for tr in ad.roof_truss_inputs]
    storage.save_project(project)
    return ad


@router.delete("/roof-trusses/{truss_id}", response_model=AnalysisDesignState)
def delete_roof_truss(project_id: str, truss_id: str):
    project = _load_or_404(project_id)
    ad = project.analysis_design
    ad.roof_truss_inputs = [x for x in ad.roof_truss_inputs if x.truss_id != truss_id]
    ad.roof_truss_designs = [x for x in ad.roof_truss_designs if x.truss_id != truss_id]
    storage.save_project(project)
    return ad


@router.post("/strap-footings", response_model=AnalysisDesignState)
def upsert_strap_footing(project_id: str, payload: StrapFootingRequest):
    project = _load_or_404(project_id)
    try:
        res = design_strap_footing(
            project,
            exterior_node_id=payload.exterior_node_id,
            interior_node_id=payload.interior_node_id,
            strap_id=payload.strap_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    ad = project.analysis_design
    ad.strap_footing_designs = [
        x for x in ad.strap_footing_designs if x.strap_id != payload.strap_id
    ] + [res]
    storage.save_project(project)
    return ad


@router.delete("/strap-footings/{strap_id}", response_model=AnalysisDesignState)
def delete_strap_footing(project_id: str, strap_id: str):
    project = _load_or_404(project_id)
    ad = project.analysis_design
    ad.strap_footing_designs = [x for x in ad.strap_footing_designs if x.strap_id != strap_id]
    storage.save_project(project)
    return ad


@router.patch("/override-member", response_model=AnalysisDesignState)
def patch_override_member(project_id: str, payload: MemberOverrideRequest):
    project = _load_or_404(project_id)
    try:
        ad = override_member_design(project, payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    storage.save_project(project)
    return ad


@router.post("/pin-snapshot", response_model=AnalysisDesignState)
def post_pin_snapshot(project_id: str, payload: PinDesignSnapshotRequest):
    project = _load_or_404(project_id)
    ad = project.analysis_design
    ad.pinned_design_views.append(
        {
            "id": f"snap-{uuid.uuid4().hex[:8]}",
            "title": payload.title.strip(),
            "caption": payload.caption.strip(),
            "image_data_url": payload.image_data_url,
            "captured_at": datetime.now(timezone.utc).isoformat(),
        }
    )
    storage.save_project(project)
    return ad


class ReorderPinnedSnapshotsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    ordered_ids: list[str] = Field(default_factory=list)


@router.put("/pin-snapshot/reorder", response_model=AnalysisDesignState)
def reorder_pinned_snapshots(project_id: str, payload: ReorderPinnedSnapshotsRequest):
    project = _load_or_404(project_id)
    ad = project.analysis_design
    by_id = {s.get("id"): s for s in ad.pinned_design_views if s.get("id")}
    seen: set[str] = set()
    reordered: list[dict[str, str]] = []
    for sid in payload.ordered_ids:
        if sid in seen:
            continue
        if sid not in by_id:
            raise HTTPException(status_code=400, detail=f"Pinned snapshot '{sid}' not found.")
        reordered.append(by_id[sid])
        seen.add(sid)
    # Append any remaining or legacy un-ID'd entries in original relative order
    for s in ad.pinned_design_views:
        sid = s.get("id")
        if not sid or sid not in seen:
            reordered.append(s)
    ad.pinned_design_views = reordered
    storage.save_project(project)
    return ad


@router.delete("/pin-snapshot/{snap_id}", response_model=AnalysisDesignState)
def delete_pin_snapshot(project_id: str, snap_id: str):
    project = _load_or_404(project_id)
    ad = project.analysis_design
    before = len(ad.pinned_design_views)
    ad.pinned_design_views = [s for s in ad.pinned_design_views if s.get("id") != snap_id]
    if len(ad.pinned_design_views) == before:
        raise HTTPException(status_code=404, detail=f"Pinned snapshot '{snap_id}' not found.")
    storage.save_project(project)
    return ad


class SoilParametersRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    soil_investigation: SoilInvestigationParams | None = None
    foundation_system: Literal["isolated_combined", "mat_raft"] | None = None
    recalculate: bool = True


class MergeFootingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    node_ids: list[int] = Field(default_factory=list)
    merge_all_clashes: bool = False


@router.put("/soil-parameters", response_model=AnalysisDesignState)
def put_soil_parameters(project_id: str, payload: SoilParametersRequest):
    project = _load_or_404(project_id)
    if payload.soil_investigation is not None:
        new_qa = float(payload.soil_investigation.allowable_bearing_kpa)
        project.soil_investigation = payload.soil_investigation
        project.analysis_design.params.soil_bearing_qa_kpa = new_qa
        project.analysis_design.params.footing_embedment_m = payload.soil_investigation.embedment_depth_m
        project.analysis_design.params.soil_unit_weight_kn_m3 = payload.soil_investigation.soil_unit_weight_kn_m3
        _sync_retaining_wall_qa(project, new_qa)
    if payload.foundation_system is not None:
        project.foundation_system = payload.foundation_system

    if payload.recalculate and project.analysis_design.generated_at is not None:
        recompute_foundations_in_place(project)
        if project.analysis_design.retaining_wall_inputs:
            project.analysis_design.retaining_wall_designs = [
                design_retaining_wall(project, rw) for rw in project.analysis_design.retaining_wall_inputs
            ]
        _refresh_secondary_design_issues(project)

    storage.save_project(project)
    return project.analysis_design


@router.post("/merge-footings", response_model=AnalysisDesignState)
def post_merge_footings(project_id: str, payload: MergeFootingsRequest):
    project = _load_or_404(project_id)
    if project.foundation_system != "isolated_combined":
        raise HTTPException(
            status_code=400,
            detail="Switch foundation_system to 'isolated_combined' before merging footings.",
        )

    new_groups: list[list[int]] = []
    if payload.merge_all_clashes:
        new_groups = cluster_connected_clashes(project.analysis_design.footing_clashes)
    elif len(payload.node_ids) >= 2:
        new_groups = [sorted({int(n) for n in payload.node_ids})]
    else:
        raise HTTPException(
            status_code=400,
            detail="Provide at least 2 node_ids or set merge_all_clashes=True.",
        )

    # Merge overlapping groups cleanly so no node belongs to two groups
    existing = [set(g) for g in project.merged_footing_groups]
    for grp in new_groups:
        gset = set(grp)
        merged_list: list[set[int]] = []
        for ex in existing:
            if ex & gset:
                gset |= ex
            else:
                merged_list.append(ex)
        merged_list.append(gset)
        existing = merged_list

    project.merged_footing_groups = [sorted(g) for g in existing if len(g) >= 2]
    recompute_foundations_in_place(project)
    storage.save_project(project)
    return project.analysis_design


@router.delete("/merge-footings/{combined_id}", response_model=AnalysisDesignState)
def delete_merged_footing(project_id: str, combined_id: str):
    project = _load_or_404(project_id)
    target = next(
        (c for c in project.analysis_design.combined_footing_designs if c.combined_id == combined_id),
        None,
    )
    if target is None:
        raise HTTPException(status_code=404, detail=f"Combined footing '{combined_id}' not found.")

    target_set = set(target.merged_node_ids)
    project.merged_footing_groups = [
        g for g in project.merged_footing_groups if set(g) != target_set
    ]
    recompute_foundations_in_place(project)
    storage.save_project(project)
    return project.analysis_design


def _extract_benchmark_metrics(ad: AnalysisDesignState) -> dict[str, float]:
    sum_ry = sum(r.max_asd_fy_kn for r in ad.support_reactions)
    max_ry = max((r.max_asd_fy_kn for r in ad.support_reactions), default=0.0)
    max_dr = max(
        (max(d.drift_ratio_x, d.drift_ratio_z) for d in ad.story_drifts),
        default=0.0,
    )
    max_b_neg = max(
        (max(b.mu_neg_start_knm, b.mu_neg_end_knm) for b in ad.beam_designs),
        default=0.0,
    )
    max_b_pos = max((b.mu_pos_mid_knm for b in ad.beam_designs), default=0.0)
    max_b_v = max((b.vu_max_kn for b in ad.beam_designs), default=0.0)
    max_c_pu = max((c.pu_max_kn for c in ad.column_designs), default=0.0)
    max_c_mu = max(
        (max(c.mux_max_knm, c.muy_max_knm) for c in ad.column_designs),
        default=0.0,
    )
    beam_pass_pct = (
        100.0 * sum(1 for b in ad.beam_designs if b.status == "PASS") / len(ad.beam_designs)
        if ad.beam_designs
        else 100.0
    )
    col_pass_pct = (
        100.0 * sum(1 for c in ad.column_designs if c.status == "PASS") / len(ad.column_designs)
        if ad.column_designs
        else 100.0
    )
    return {
        "sum_ry_asd_kn": round(sum_ry, 2),
        "max_ry_asd_kn": round(max_ry, 2),
        "max_drift_ratio": round(max_dr, 3),
        "max_beam_mu_neg_knm": round(max_b_neg, 2),
        "max_beam_mu_pos_knm": round(max_b_pos, 2),
        "max_beam_vu_kn": round(max_b_v, 2),
        "max_col_pu_kn": round(max_c_pu, 2),
        "max_col_mu_knm": round(max_c_mu, 2),
        "beam_pass_pct": round(beam_pass_pct, 1),
        "col_pass_pct": round(col_pass_pct, 1),
    }


@router.post("/benchmark-staad")
async def benchmark_staad_vs_dsm(project_id: str, file: UploadFile = File(...)):
    """
    Non-destructively compare an uploaded STAAD.Pro .anl output against our built-in
    3D DSM solver on the exact same project model, returning metric-by-metric % variance.
    """
    project = _load_or_404(project_id)
    from ..security import MAX_STAAD_UPLOAD_BYTES, read_upload_limited

    safe_name, raw_bytes = await read_upload_limited(
        file,
        MAX_STAAD_UPLOAD_BYTES,
        (".anl", ".txt"),
        fallback_name="benchmark.anl",
    )
    anl_text = raw_bytes.decode("utf-8", errors="replace")

    try:
        staad_proj = project.model_copy(deep=True)
        staad_state, _ = await run_in_threadpool(
            run_design_from_anl,
            staad_proj,
            anl_text=anl_text,
            filename=safe_name,
        )
        if project.analysis_design.generated_at is not None and project.analysis_design.source == "internal_dsm":
            dsm_state = project.analysis_design
        else:
            dsm_proj = project.model_copy(deep=True)
            dsm_state, _ = await run_in_threadpool(run_analysis_and_design, dsm_proj)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    m_staad = _extract_benchmark_metrics(staad_state)
    m_dsm = _extract_benchmark_metrics(dsm_state)

    metric_defs = [
        ("sum_ry_asd_kn", "Total Support Reaction Sum(Ry, ASD)", "kN", 2.0),
        ("max_ry_asd_kn", "Peak Support Reaction (Max Ry, ASD)", "kN", 5.0),
        ("max_drift_ratio", "Peak Inelastic Story Drift Ratio", "ratio", 10.0),
        ("max_beam_mu_neg_knm", "Governing Beam Negative Moment (Mu-)", "kN·m", 10.0),
        ("max_beam_mu_pos_knm", "Governing Beam Positive Moment (Mu+)", "kN·m", 10.0),
        ("max_beam_vu_kn", "Governing Beam Factored Shear (Vu)", "kN", 10.0),
        ("max_col_pu_kn", "Governing Column Factored Axial (Pu)", "kN", 5.0),
        ("max_col_mu_knm", "Governing Column Biaxial Moment (Mu)", "kN·m", 10.0),
        ("beam_pass_pct", "RC Beam Pass Rate", "%", 5.0),
        ("col_pass_pct", "RC Column Pass Rate", "%", 5.0),
    ]
    rows = []
    for key, label, unit, tol_pct in metric_defs:
        v_s = m_staad[key]
        v_d = m_dsm[key]
        denom = max(abs(v_s), 1e-6)
        diff_pct = ((v_d - v_s) / denom) * 100.0 if abs(v_s) > 1e-6 else (0.0 if abs(v_d) <= 1e-6 else 100.0)
        abs_p = abs(diff_pct)
        verdict = "MATCH" if abs_p <= tol_pct else ("CLOSE" if abs_p <= tol_pct * 2.0 else "CHECK")
        rows.append(
            {
                "key": key,
                "metric": label,
                "unit": unit,
                "staad_value": v_s,
                "dsm_value": v_d,
                "diff_pct": round(diff_pct, 1),
                "tolerance_pct": tol_pct,
                "verdict": verdict,
            }
        )

    # Result completeness validation (matched supports, beams, columns vs DSM model)
    s_sup_ids = {r.node_id for r in staad_state.support_reactions}
    d_sup_ids = {r.node_id for r in dsm_state.support_reactions}
    s_beam_map = {b.member_id: b for b in staad_state.beam_designs}
    d_beam_map = {b.member_id: b for b in dsm_state.beam_designs}
    s_col_map = {c.member_id: c for c in staad_state.column_designs}
    d_col_map = {c.member_id: c for c in dsm_state.column_designs}

    matched_sup = len(s_sup_ids & d_sup_ids)
    matched_beams = len(set(s_beam_map) & set(d_beam_map))
    matched_cols = len(set(s_col_map) & set(d_col_map))
    expected_total = len(d_sup_ids) + len(d_beam_map) + len(d_col_map)
    matched_total = matched_sup + matched_beams + matched_cols
    completeness_pct = round(100.0 * matched_total / max(expected_total, 1), 1)
    completeness_status = "COMPLETE" if completeness_pct >= 80.0 else "INCOMPLETE"

    # Individual member-by-member comparison (top 15 highest-variance beams & columns)
    member_comparisons = []
    for mid in sorted(set(s_beam_map) & set(d_beam_map)):
        sb, db = s_beam_map[mid], d_beam_map[mid]
        s_mu = max(sb.mu_neg_start_knm, sb.mu_neg_end_knm, sb.mu_pos_mid_knm)
        d_mu = max(db.mu_neg_start_knm, db.mu_neg_end_knm, db.mu_pos_mid_knm)
        if s_mu > 1.0 or d_mu > 1.0:
            dp = ((d_mu - s_mu) / max(abs(s_mu), 1e-6)) * 100.0 if abs(s_mu) > 1e-6 else 100.0
            verdict = "MATCH" if abs(dp) <= 10.0 else ("CLOSE" if abs(dp) <= 20.0 else "CHECK")
            member_comparisons.append({
                "member_id": mid,
                "member_type": "Beam",
                "section_id": db.section_id,
                "floor_level": db.floor_level,
                "metric": "Peak Mu (kN·m)",
                "staad_value": round(s_mu, 2),
                "dsm_value": round(d_mu, 2),
                "diff_pct": round(dp, 1),
                "tolerance_pct": 10.0,
                "verdict": verdict,
            })

    for mid in sorted(set(s_col_map) & set(d_col_map)):
        sc, dc = s_col_map[mid], d_col_map[mid]
        if sc.pu_max_kn > 1.0 or dc.pu_max_kn > 1.0:
            dp = ((dc.pu_max_kn - sc.pu_max_kn) / max(abs(sc.pu_max_kn), 1e-6)) * 100.0 if abs(sc.pu_max_kn) > 1e-6 else 100.0
            verdict = "MATCH" if abs(dp) <= 5.0 else ("CLOSE" if abs(dp) <= 10.0 else "CHECK")
            member_comparisons.append({
                "member_id": mid,
                "member_type": "Column",
                "section_id": dc.section_id,
                "floor_level": dc.floor_level,
                "metric": "Max Pu (kN)",
                "staad_value": round(sc.pu_max_kn, 2),
                "dsm_value": round(dc.pu_max_kn, 2),
                "diff_pct": round(dp, 1),
                "tolerance_pct": 5.0,
                "verdict": verdict,
            })

    member_comparisons.sort(key=lambda x: abs(x["diff_pct"]), reverse=True)

    return {
        "filename": file.filename or "benchmark.anl",
        "rows": rows,
        "match_count": sum(1 for r in rows if r["verdict"] == "MATCH"),
        "total_metrics": len(rows),
        "completeness": {
            "status": completeness_status,
            "completeness_pct": completeness_pct,
            "supports_matched": matched_sup,
            "supports_expected": len(d_sup_ids),
            "beams_matched": matched_beams,
            "beams_expected": len(d_beam_map),
            "columns_matched": matched_cols,
            "columns_expected": len(d_col_map),
        },
        "member_comparisons": member_comparisons[:15],
        "member_match_count": sum(1 for m in member_comparisons if m["verdict"] == "MATCH"),
        "member_total_compared": len(member_comparisons),
    }


@router.get(
    "/calculation-trace/{element_type}/{element_id:path}",
    response_model=MemberCalculationTrace,
)
def get_member_calculation_trace(
    project_id: str,
    element_type: str,
    element_id: str,
):
    project = _load_or_404(project_id)
    try:
        return build_member_calculation_trace(project, element_type, element_id)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
