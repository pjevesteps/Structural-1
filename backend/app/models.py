import hashlib
import json
import math
from typing import Any, Literal
from pydantic import BaseModel, Field, ConfigDict, field_validator, model_validator


class ProjectMaterialProperties(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    fc_mpa: float = Field(gt=0)
    fy_mpa: float = Field(gt=0)
    concrete_density_kn_m3: float = Field(gt=0)


def validate_project_id_value(project_id: str) -> str:
    """
    Strictly validate project_id as a single safe path segment:
    rejects empty strings, '..', '/', '\\', whitespace, characters outside [A-Za-z0-9_-],
    and Windows reserved OS device names.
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


class ProjectInfo(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    project_id: str = Field(min_length=1, max_length=80)
    project_name: str = Field(min_length=1, max_length=200)
    location: str = ""
    design_code: str = "To be confirmed by engineer"
    materials: ProjectMaterialProperties

    @field_validator("project_id")
    @classmethod
    def _validate_project_id(cls, value: str) -> str:
        return validate_project_id_value(value)


class Level(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str = Field(min_length=1)
    elevation_m: float


class GridLine(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    label: str
    coord_m: float


class Grids(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    x_grids: list[GridLine] = Field(default_factory=list)
    y_grids: list[GridLine] = Field(default_factory=list)


class Column(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str
    grid: str = ""
    floor_level: str = ""
    x_m: float
    y_m: float
    width_mm: float = Field(gt=0)
    depth_mm: float = Field(gt=0)


class Beam(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str
    start_col: str
    end_col: str
    level: str
    width_mm: float = Field(gt=0)
    depth_mm: float = Field(gt=0)
    span_m: float | None = Field(default=None, gt=0)


class FloorOpening(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    id: str
    label: str
    category: Literal["stairwell", "airwell", "shaft_other"]
    floor_level: str = ""
    polygon_m: list[list[float]] = Field(min_length=3)
    area_sqm: float = Field(gt=0)


class AnalyticalNode(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    node_id: int = Field(ge=1)
    x_m: float
    y_m: float  # STAAD Y-up elevation
    z_m: float  # plan Y
    floor_level: str
    grid_ref: str = ""
    is_support: bool = False
    support_type: Literal["NONE", "FIXED", "PINNED"] = "NONE"


class AnalyticalMember(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    member_id: int = Field(ge=1)
    start_node: int = Field(ge=1)
    end_node: int = Field(ge=1)
    member_type: Literal[
        "column",
        "primary_beam",
        "secondary_beam",
        "tie_beam",
        "trimmer_beam",
        "cantilever_beam",
        "edge_beam",
    ]
    floor_level: str
    grid_ref: str = ""
    length_m: float = Field(ge=0.0)
    manual_override: bool = False
    auto_generated: bool = False
    is_pedestal: bool = False


class SlabPanel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    panel_id: str
    floor_level: str
    polygon_m: list[list[float]] = Field(min_length=3)
    lx_m: float = Field(gt=0)
    ly_m: float = Field(gt=0)
    gross_area_sqm: float = Field(ge=0)
    opening_deduction_sqm: float = Field(ge=0)
    net_area_sqm: float = Field(ge=0)
    slab_action: Literal["one_way", "two_way", "void"]


class GeometryCheckIssue(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    severity: Literal["error", "warning", "info"]
    code: str
    message: str
    floor_level: str = ""
    entity_ids: list[str] = Field(default_factory=list)
    primary_node_id: int | None = None
    duplicate_node_id: int | None = None
    primary_member_id: int | None = None
    duplicate_member_id: int | None = None
    node_ids: list[int] = Field(default_factory=list)
    member_ids: list[int] = Field(default_factory=list)
    substructures: list[dict[str, list[int]]] = Field(default_factory=list)


class GeometryGenerationOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    snap_tolerance_m: float = Field(default=0.05, gt=0.0, le=0.5)
    default_support_type: Literal["FIXED", "PINNED"] = "FIXED"
    include_base_tie_beams: bool = False
    max_beam_span_m: float = Field(default=20.0, gt=0, le=100.0)
    skip_beams_through_openings: bool = True
    auto_detect_slab_panels: bool = True
    include_roof_slab: bool = False
    footing_depth_m: float = Field(default=0.0, ge=0.0, le=6.0)
    roof_framing_style: Literal["full_grid", "perimeter_only"] = "full_grid"
    auto_detect_cantilevers: bool = False
    auto_connect_edge_beams: bool = False
    auto_insert_secondary_beams: bool = False
    max_slab_panel_span_m: float = Field(default=4.0, gt=1.0, le=12.0)
    end_release_mode: Literal["hybrid", "all_rigid"] = "hybrid"


class ManualBeamOverride(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    override_id: str
    floor_level: str
    start_xyz_m: list[float] = Field(min_length=3, max_length=3)
    end_xyz_m: list[float] = Field(min_length=3, max_length=3)
    member_type: Literal[
        "primary_beam",
        "secondary_beam",
        "tie_beam",
        "trimmer_beam",
        "cantilever_beam",
        "edge_beam",
    ] = "primary_beam"
    grid_ref: str = "MANUAL"


class OmittedBeamOverride(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    floor_level: str
    start_xyz_m: list[float] = Field(min_length=3, max_length=3)
    end_xyz_m: list[float] = Field(min_length=3, max_length=3)


class StructuralModelState(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    generated_at: str | None = None
    options: GeometryGenerationOptions = Field(default_factory=GeometryGenerationOptions)
    nodes: list[AnalyticalNode] = Field(default_factory=list)
    members: list[AnalyticalMember] = Field(default_factory=list)
    manual_beams: list[ManualBeamOverride] = Field(default_factory=list)
    omitted_beams: list[OmittedBeamOverride] = Field(default_factory=list)
    slab_panels: list[SlabPanel] = Field(default_factory=list)
    validation_issues: list[GeometryCheckIssue] = Field(default_factory=list)
    engineer_approved: bool = False


class MaterialProperties(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    name: str = "CONCRETE"
    fc_mpa: float = Field(default=28.0, gt=0)
    fy_main_mpa: float = Field(default=415.0, gt=0)
    fy_tie_mpa: float = Field(default=275.0, gt=0)
    ec_kn_m2: float = Field(default=24870062.0, gt=0)
    poisson: float = Field(default=0.17, gt=0, lt=0.5)
    density_kn_m3: float = Field(default=23.54, gt=0)
    alpha: float = Field(default=1e-5, gt=0)
    damp: float = Field(default=0.05, ge=0, le=1.0)

    @model_validator(mode="before")
    @classmethod
    def auto_compute_ec(cls, data: Any):
        if isinstance(data, dict) and "fc_mpa" in data and "ec_kn_m2" not in data:
            try:
                fc = float(data["fc_mpa"])
                if fc > 0:
                    updated = dict(data)
                    updated["ec_kn_m2"] = round(4700.0 * math.sqrt(fc) * 1000.0, 2)
                    return updated
            except (TypeError, ValueError):
                pass
        return data


class SectionDefinition(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    section_id: str = Field(min_length=1)
    label: str = Field(min_length=1)
    category: Literal["column", "primary_beam", "secondary_beam", "tie_beam", "trimmer_beam"]
    shape: Literal["rectangular", "circular"] = "rectangular"
    width_mm: float = Field(gt=0.0, le=5000.0)
    depth_mm: float = Field(gt=0.0, le=5000.0)
    material_name: str = "CONCRETE"
    color_hex: str = "#38bdf8"
    cracked_ix: float = Field(default=0.70, gt=0, le=1.0)
    cracked_iy: float = Field(default=0.70, gt=0, le=1.0)
    cracked_iz: float = Field(default=0.70, gt=0, le=1.0)


class MemberPropertyAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    member_id: int = Field(ge=1)
    section_id: str = Field(min_length=1)
    beta_angle_deg: float = 0.0
    release_start_moment: bool = False
    release_end_moment: bool = False
    manual_override: bool = False


class SlabPropertyAssignment(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    panel_id: str = Field(min_length=1)
    floor_level: str
    slab_tag: str = "S1"
    thickness_mm: float = Field(default=125.0, ge=0.0)
    min_code_thickness_mm: float = Field(default=100.0, ge=0.0)
    manual_override: bool = False


class SizingOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    seismic_smrf_zone4: bool = True
    include_cracked_modifiers: bool = True
    pin_secondary_beams: bool = True
    scwb_aware_column_sizing: bool = True
    beam_span_depth_ratio: float = Field(default=12.0, gt=2.0, le=30.0)
    round_increment_mm: int = Field(default=50, ge=10, le=200)


class PropertyCheckIssue(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    severity: Literal["error", "warning", "info"]
    code: str
    message: str
    entity_ids: list[str] = Field(default_factory=list)


class MemberSizingState(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    generated_at: str | None = None
    material: MaterialProperties = Field(default_factory=MaterialProperties)
    options: SizingOptions = Field(default_factory=SizingOptions)
    sections: list[SectionDefinition] = Field(default_factory=list)
    member_assignments: list[MemberPropertyAssignment] = Field(default_factory=list)
    slab_assignments: list[SlabPropertyAssignment] = Field(default_factory=list)
    validation_issues: list[PropertyCheckIssue] = Field(default_factory=list)
    engineer_approved: bool = False


class FloorGravityLoad(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    floor_level: str = Field(min_length=1)
    occupancy_preset: str = "residential"
    sdl_finish_kpa: float = Field(default=1.20, ge=0.0)
    sdl_ceiling_mep_kpa: float = Field(default=0.50, ge=0.0)
    sdl_partitions_kpa: float = Field(default=1.00, ge=0.0)
    live_load_kpa: float = Field(default=1.90, ge=0.0)
    is_roof: bool = False
    exterior_wall_line_kn_m: float = Field(default=7.50, ge=0.0)
    interior_wall_line_kn_m: float = Field(default=4.50, ge=0.0)
    apply_exterior_wall_perimeter: bool = True
    apply_interior_wall_beams: bool = False


class SeismicParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    zone: Literal[2, 4] = 4
    soil_profile: Literal["SA", "SB", "SC", "SD", "SE"] = "SD"
    occupancy_category: Literal[
        "I_ESSENTIAL", "II_HAZARDOUS", "III_SPECIAL", "IV_STANDARD", "V_MISC"
    ] = "IV_STANDARD"
    importance_factor_i: float = Field(default=1.0, gt=0.0)
    seismic_source_type: Literal["A", "B", "C"] = "A"
    fault_distance_km: float = Field(default=5.0, ge=0.0)
    r_factor_x: float = Field(default=8.5, gt=0.0)
    r_factor_z: float = Field(default=8.5, gt=0.0)
    ct_coeff: float = Field(default=0.0731, gt=0.0)
    redundancy_rho: float = Field(default=1.0, ge=1.0, le=1.5)
    include_vertical_ev: bool = True
    live_load_seismic_fraction: float = Field(default=0.0, ge=0.0, le=1.0)
    staad_seismic_method: Literal["ubc_auto", "explicit_story_forces"] = "ubc_auto"
    use_method_b_period: bool = False
    computed_rayleigh_tx_sec: float | None = None
    computed_rayleigh_tz_sec: float | None = None
    use_pdelta: bool = False
    pdelta_iterations: int = Field(default=3, ge=1, le=20)
    use_response_spectrum: bool = False


class WindParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    basic_wind_speed_kph: float = Field(default=250.0, gt=0.0)
    exposure_category: Literal["B", "C", "D"] = "B"
    topographic_kzt: float = Field(default=1.0, ge=1.0)
    directionality_kd: float = Field(default=0.85, gt=0.0, le=1.0)
    gust_factor_g: float = Field(default=0.85, gt=0.0)
    cp_windward: float = Field(default=0.80, gt=0.0)
    cp_leeward_x: float = Field(default=-0.50)
    cp_leeward_z: float = Field(default=-0.50)


class BeamDistributedLoad(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    member_id: int = Field(ge=1)
    load_case: Literal["DL", "LL", "LR", "WX+", "WX-", "WZ+", "WZ-"]
    load_shape: Literal["UNI", "TRAP"]
    w1_kn_m: float
    w2_kn_m: float = 0.0
    d1_m: float = 0.0
    d2_m: float = 0.0
    source: str


class StorySeismicResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    floor_level: str
    elevation_m: float
    weight_kn: float
    fx_kn: float
    fz_kn: float
    cumulative_shear_x_kn: float
    cumulative_shear_z_kn: float


class StoryWindResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    floor_level: str
    elevation_m: float
    kz: float
    qz_kpa: float
    fx_kn: float
    fz_kn: float


class SeismicSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    z_factor: float = 0.40
    na: float = 1.0
    nv: float = 1.0
    ca: float = 0.44
    cv: float = 0.64
    building_height_m: float = 0.0
    period_t_sec: float = 0.0
    total_seismic_weight_kn: float = 0.0
    v_design_x_kn: float = 0.0
    v_design_z_kn: float = 0.0
    v_max_kn: float = 0.0
    v_min_kn: float = 0.0
    v_min_z4_kn: float = 0.0
    ft_x_kn: float = 0.0
    ft_z_kn: float = 0.0
    base_shear_ratio_x: float = 0.0
    base_shear_ratio_z: float = 0.0
    stories: list[StorySeismicResult] = Field(default_factory=list)


class WindSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    base_shear_x_kn: float = 0.0
    base_shear_z_kn: float = 0.0
    stories: list[StoryWindResult] = Field(default_factory=list)


class LoadCombinationDef(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    combo_id: int = Field(ge=1)
    name: str = Field(min_length=1)
    design_basis: Literal["LRFD", "ASD"]
    factors: dict[str, float] = Field(default_factory=dict)


class LoadGenerationOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    include_rigid_diaphragm: bool = True
    use_repeat_load_combos: bool = False
    include_lrfd_combos: bool = True
    include_asd_combos: bool = True
    include_orthogonal_seismic: bool = True
    f1_live_load_factor: float = Field(default=0.5, ge=0.0, le=1.0)


class LoadCheckIssue(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    severity: Literal["error", "warning", "info"]
    code: str
    message: str
    floor_level: str = ""


class LoadGenerationState(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    generated_at: str | None = None
    floor_loads: list[FloorGravityLoad] = Field(default_factory=list)
    seismic: SeismicParameters = Field(default_factory=SeismicParameters)
    wind: WindParameters = Field(default_factory=WindParameters)
    options: LoadGenerationOptions = Field(default_factory=LoadGenerationOptions)
    beam_loads: list[BeamDistributedLoad] = Field(default_factory=list)
    seismic_summary: SeismicSummary | None = None
    wind_summary: WindSummary | None = None
    combinations: list[LoadCombinationDef] = Field(default_factory=list)
    validation_issues: list[LoadCheckIssue] = Field(default_factory=list)
    engineer_approved: bool = False


class DesignParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    clear_cover_beam_mm: float = Field(default=40.0, gt=0.0)
    clear_cover_column_mm: float = Field(default=40.0, gt=0.0)
    clear_cover_footing_mm: float = Field(default=75.0, gt=0.0)
    main_bar_dia_beam_mm: int = Field(default=16, ge=10, le=36)
    main_bar_dia_col_mm: int = Field(default=20, ge=12, le=36)
    stirrup_tie_dia_mm: int = Field(default=10, ge=8, le=16)
    soil_bearing_qa_kpa: float = Field(default=150.0, gt=0.0)
    footing_embedment_m: float = Field(default=1.50, ge=0.0)
    soil_unit_weight_kn_m3: float = Field(default=18.0, gt=0.0)
    include_staad_concrete_design: bool = True


class StoryDriftResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    floor_level: str
    elevation_m: float
    story_height_m: float
    elastic_disp_x_mm: float
    elastic_disp_z_mm: float
    delta_s_x_mm: float
    delta_s_z_mm: float
    delta_m_x_mm: float
    delta_m_z_mm: float
    allowable_drift_mm: float
    drift_ratio_x: float
    drift_ratio_z: float
    stiffness_x_kn_m: float = 0.0
    stiffness_z_kn_m: float = 0.0
    soft_story_flag: bool = False
    status: Literal["PASS", "FAIL"]


class SupportReactionEnvelope(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    node_id: int = Field(ge=1)
    grid_ref: str = ""
    floor_level: str
    max_asd_fy_kn: float
    min_asd_fy_kn: float
    max_lrfd_pu_kn: float
    max_lrfd_mux_knm: float
    max_lrfd_muz_knm: float
    max_lrfd_v_kn: float
    governing_asd_combo: str = ""
    governing_lrfd_combo: str = ""


class BarGroupSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    count: int = Field(ge=1)
    diameter_mm: int = Field(ge=8, le=40)
    role: Literal["main", "corner", "side", "outer", "inner"] = "main"


class BarCalloutSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    callout: str
    groups: list[BarGroupSpec] = Field(default_factory=list)
    total_bars: int = Field(ge=0, default=0)
    total_area_mm2: float = Field(ge=0.0, default=0.0)
    min_dia_mm: int = Field(ge=8, le=40, default=16)
    max_dia_mm: int = Field(ge=8, le=40, default=16)
    is_mixed: bool = False
    clear_spacing_mm: float = Field(ge=0.0, default=0.0)
    min_clear_spacing_mm: float = Field(ge=0.0, default=0.0)
    layers: list[int] = Field(default_factory=list)


class BeamDesignResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    member_id: int = Field(ge=1)
    section_id: str
    floor_level: str
    width_mm: float
    depth_mm: float
    length_m: float
    mu_neg_start_knm: float
    mu_pos_mid_knm: float
    mu_neg_end_knm: float
    vu_max_kn: float
    governing_combo: str
    as_req_top_start_mm2: float
    as_req_bot_mid_mm2: float
    as_req_top_end_mm2: float
    bars_top_start: str
    bars_bot_mid: str
    bars_top_end: str
    bars_top_start_spec: BarCalloutSpec | None = None
    bars_bot_mid_spec: BarCalloutSpec | None = None
    bars_top_end_spec: BarCalloutSpec | None = None
    stirrups_support: str
    stirrups_midspan: str
    flexure_dcr: float
    shear_dcr: float
    governing_dcr: float
    status: Literal["PASS", "FAIL"]
    notes: list[str] = Field(default_factory=list)


class ColumnDesignResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    member_id: int = Field(ge=1)
    section_id: str
    floor_level: str
    width_mm: float
    depth_mm: float
    length_m: float
    pu_max_kn: float
    pu_min_kn: float
    mux_max_knm: float
    muy_max_knm: float
    vu_max_kn: float
    governing_combo: str
    rho_provided: float
    main_bars: str
    main_bars_spec: BarCalloutSpec | None = None
    ties_confined: str
    ties_mid: str
    pm_dcr: float
    shear_dcr: float
    governing_dcr: float
    status: Literal["PASS", "FAIL"]
    notes: list[str] = Field(default_factory=list)


class FootingDesignResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    footing_tag: str
    node_id: int = Field(ge=1)
    grid_ref: str = ""
    base_elevation_m: float
    p_service_kn: float
    pu_kn: float
    b_m: float
    l_m: float
    thickness_mm: float
    q_actual_kpa: float
    q_allow_kpa: float
    bearing_dcr: float
    one_way_shear_dcr: float
    punching_shear_dcr: float
    governing_dcr: float
    bottom_bars_x: str
    bottom_bars_z: str
    status: Literal["PASS", "FAIL"]


class DesignCheckIssue(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    severity: Literal["error", "warning", "info"]
    code: str
    message: str
    entity_ids: list[str] = Field(default_factory=list)


class SmrfJointCheckResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    joint_node_id: int = Field(ge=1)
    floor_level: str
    grid_ref: str = ""
    sum_mnc_knm: float = Field(ge=0.0)
    sum_mnb_knm: float = Field(ge=0.0)
    scwb_ratio: float = Field(ge=0.0)
    scwb_status: Literal["PASS", "FAIL"]
    joint_shear_vu_kn: float = Field(ge=0.0)
    joint_shear_phi_vn_kn: float = Field(gt=0.0)
    joint_shear_dcr: float = Field(ge=0.0)
    joint_shear_status: Literal["PASS", "FAIL"]


class RetainingWallInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    wall_id: str = "RW-1"
    label: str = "Perimeter Basement Retaining Wall"
    retained_height_m: float = Field(default=2.8, gt=0.3, le=12.0)
    total_length_m: float = Field(default=12.0, gt=0.5, le=500.0)
    stem_thickness_mm: float = Field(default=250.0, ge=150.0, le=1200.0)
    base_width_m: float = Field(default=1.8, gt=0.5, le=10.0)
    toe_width_m: float = Field(default=0.45, ge=0.0, le=5.0)
    base_thickness_mm: float = Field(default=300.0, ge=200.0, le=1200.0)
    soil_unit_weight_kn_m3: float = Field(default=18.0, gt=10.0, le=26.0)
    friction_angle_deg: float = Field(default=30.0, ge=15.0, le=45.0)
    surcharge_kpa: float = Field(default=10.0, ge=0.0, le=100.0)
    water_table_height_m: float = Field(default=0.0, ge=0.0, le=12.0)
    allowable_bearing_kpa: float = Field(default=150.0, gt=20.0, le=1000.0)
    inherit_project_soil_qa: bool = True
    is_restrained_top: bool = True
    floor_level: str = ""
    start_xyz_m: list[float] | None = Field(default=None, min_length=3, max_length=3)
    end_xyz_m: list[float] | None = Field(default=None, min_length=3, max_length=3)
    backfill_side: Literal["left", "right", "exterior"] = "exterior"

    @model_validator(mode="before")
    @classmethod
    def _infer_legacy_inherit_soil_qa(cls, data: Any) -> Any:
        if isinstance(data, dict) and "inherit_project_soil_qa" not in data and "allowable_bearing_kpa" in data:
            raw_qa = data.get("allowable_bearing_kpa")
            if raw_qa is not None:
                try:
                    qa_val = float(raw_qa)
                except (TypeError, ValueError):
                    return data
                if math.isfinite(qa_val) and abs(qa_val - 150.0) > 1e-6:
                    copied = dict(data)
                    copied["inherit_project_soil_qa"] = False
                    return copied
        return data


class RetainingWallDesign(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    wall_id: str
    label: str = ""
    retained_height_m: float
    total_length_m: float
    floor_level: str = ""
    start_xyz_m: list[float] | None = Field(default=None, min_length=3, max_length=3)
    end_xyz_m: list[float] | None = Field(default=None, min_length=3, max_length=3)
    backfill_side: Literal["left", "right", "exterior"] = "exterior"
    ka: float
    k0: float
    k_ae_seismic: float
    max_lateral_pressure_kpa: float
    stem_mu_knm_per_m: float
    stem_vu_kn_per_m: float
    fs_overturning: float
    fs_sliding: float
    max_toe_bearing_kpa: float
    stem_vertical_bars: str
    stem_horizontal_bars: str
    base_heel_toe_bars: str
    status: Literal["PASS", "FAIL"]


class SlabDesignSchedule(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    panel_id: str
    floor_level: str
    lx_m: float
    ly_m: float
    thickness_mm: float
    short_span_cont_neg: str
    short_span_disc_neg: str
    short_span_pos: str
    long_span_neg: str
    long_span_pos: str
    status: Literal["PASS", "FAIL"]


class StairDesignInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    stair_id: str = "ST-1"
    flight_span_m: float = Field(default=3.6, gt=1.0, le=10.0)
    riser_mm: float = Field(default=175.0, ge=100.0, le=220.0)
    tread_mm: float = Field(default=275.0, ge=200.0, le=400.0)
    width_m: float = Field(default=1.2, gt=0.6, le=5.0)
    waist_thickness_mm: float = Field(default=150.0, ge=100.0, le=350.0)
    live_load_kpa: float = Field(default=4.8, ge=1.5, le=12.0)


class StairDesignResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    stair_id: str
    flight_span_m: float
    riser_mm: float
    tread_mm: float
    width_m: float
    waist_thickness_mm: float
    live_load_kpa: float
    mu_knm_per_m: float
    main_bars: str
    dist_bars: str
    deflection_status: Literal["PASS", "FAIL"]


class StrapFootingDesign(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    strap_id: str
    exterior_node_id: int = Field(ge=1)
    interior_node_id: int = Field(ge=1)
    eccentricity_m: float
    ext_pad_b_m: float
    ext_pad_l_m: float
    int_pad_b_m: float
    int_pad_l_m: float
    strap_b_mm: float
    strap_h_mm: float
    strap_top_bars: str
    strap_bot_bars: str
    strap_stirrups: str
    status: Literal["PASS", "FAIL"]


class RoofTrussInput(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    truss_id: str = "TR-1"
    span_m: float = Field(default=8.0, gt=2.0, le=40.0)
    truss_spacing_m: float = Field(default=3.0, gt=0.5, le=10.0)
    pitch_deg: float = Field(default=18.0, ge=5.0, le=45.0)
    truss_type: Literal["Pratt", "Howe", "Fink"] = "Pratt"
    steel_fy_mpa: float = Field(default=248.0, ge=200.0, le=500.0)
    target_floor_level: str = "ROOF"
    transfer_to_roof_beams: bool = True


class RoofTrussDesign(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    truss_id: str
    span_m: float
    truss_spacing_m: float
    pitch_deg: float
    truss_type: Literal["Pratt", "Howe", "Fink"]
    steel_fy_mpa: float
    top_chord_section: str
    bottom_chord_section: str
    web_section: str
    max_chord_dcr: float
    max_web_dcr: float
    estimated_steel_kg: float
    r_dl_kn: float = 0.0
    r_lr_kn: float = 0.0
    r_wl_down_kn: float = 0.0
    r_wl_uplift_kn: float = 0.0
    w_dl_kn_m: float = 0.0
    w_lr_kn_m: float = 0.0
    w_wl_uplift_kn_m: float = 0.0
    target_floor_level: str = "ROOF"
    transferred_to_roof_beams: bool = False
    status: Literal["PASS", "FAIL"]


class MemberOverrideRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    target_type: Literal["beam", "column", "footing"]
    target_id: str
    updates: dict[str, Any] = Field(default_factory=dict)


class PinDesignSnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    title: str = Field(min_length=1, max_length=200)
    caption: str = ""
    image_data_url: str = Field(min_length=10, max_length=2_500_000)

    @field_validator("image_data_url")
    @classmethod
    def _validate_image_data_url(cls, value: str) -> str:
        import base64

        raw = str(value or "").strip()
        lower = raw.lower()
        if not (
            lower.startswith("data:image/png;base64,")
            or lower.startswith("data:image/jpeg;base64,")
            or lower.startswith("data:image/jpg;base64,")
        ):
            raise ValueError("image_data_url must be a base64 PNG or JPEG data URL.")
        b64_part = raw.split(",", 1)[1].strip()
        try:
            decoded = base64.b64decode(b64_part, validate=True)
        except Exception as exc:
            raise ValueError("image_data_url contains invalid base64 data.") from exc
        if len(decoded) < 16:
            raise ValueError("image_data_url decoded payload is too small.")
        if lower.startswith("data:image/png;base64,"):
            if not decoded.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("image_data_url header claims PNG but magic bytes do not match.")
        elif not decoded.startswith(b"\xff\xd8\xff"):
            raise ValueError("image_data_url header claims JPEG but magic bytes do not match.")
        return raw


class SoilInvestigationParams(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    report_ref: str = ""
    allowable_bearing_kpa: float = Field(default=150.0, gt=10.0, le=2000.0)
    soil_unit_weight_kn_m3: float = Field(default=18.0, gt=10.0, le=26.0)
    embedment_depth_m: float = Field(default=1.5, ge=0.0, le=12.0)
    water_table_depth_m: float | None = Field(default=None, ge=0.0, le=50.0)
    friction_angle_deg: float = Field(default=30.0, ge=15.0, le=45.0)
    cohesion_kpa: float = Field(default=0.0, ge=0.0, le=300.0)
    subgrade_modulus_ks_kn_m3: float = Field(default=18000.0, gt=500.0, le=200000.0)


class CombinedFootingDesign(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    combined_id: str
    merged_node_ids: list[int] = Field(default_factory=list)
    merged_footing_marks: list[str] = Field(default_factory=list)
    center_x_m: float
    center_z_m: float
    y_m: float
    orientation_deg: float = 0.0
    length_l_m: float
    width_b_m: float
    thickness_mm: float
    total_pu_kn: float
    total_ps_kn: float
    q_max_kpa: float
    q_net_allow_kpa: float
    bearing_dcr: float
    one_way_shear_dcr: float
    punching_shear_dcr: float
    top_long_bars: str
    bot_long_bars: str
    bot_trans_bars: str
    status: Literal["PASS", "FAIL"]


class MatFoundationDesign(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    mat_id: str = "MAT-1"
    y_m: float
    min_x_m: float
    max_x_m: float
    min_z_m: float
    max_z_m: float
    width_bx_m: float
    length_lz_m: float
    overhang_m: float = 0.75
    thickness_mm: float
    total_pu_kn: float
    total_ps_kn: float
    eccentricity_ex_m: float
    eccentricity_ez_m: float
    q_max_kpa: float
    q_min_kpa: float
    q_net_allow_kpa: float
    uplift_detected: bool = False
    bearing_dcr: float
    governing_punching_node_id: int | None = None
    max_punching_dcr: float
    top_bars_x: str
    top_bars_z: str
    bot_bars_x: str
    bot_bars_z: str
    status: Literal["PASS", "FAIL"]


class ModalModeResult(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    mode_no: int = Field(ge=1)
    direction: Literal["X", "Z"]
    period_sec: float = Field(ge=0.0)
    frequency_hz: float = Field(ge=0.0)
    sa_g: float = Field(ge=0.0)
    mass_participation_pct: float = Field(ge=0.0, le=100.5)
    cumulative_mass_pct: float = Field(ge=0.0, le=100.5)
    modal_base_shear_kn: float = Field(ge=0.0)


class ResponseSpectrumSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    active: bool = False
    combination_method: Literal["CQC", "SRSS"] = "CQC"
    damping_ratio: float = 0.05
    t0_sec: float = 0.0
    ts_sec: float = 0.0
    ca: float = 0.0
    cv: float = 0.0
    v_static_x_kn: float = 0.0
    v_static_z_kn: float = 0.0
    v_rsa_unscaled_x_kn: float = 0.0
    v_rsa_unscaled_z_kn: float = 0.0
    scale_factor_x: float = 1.0
    scale_factor_z: float = 1.0
    v_rsa_scaled_x_kn: float = 0.0
    v_rsa_scaled_z_kn: float = 0.0
    min_scale_ratio_req: float = 0.90  # 0.90 regular, 1.00 irregular (NSCP Sec. 208.5.3.5)
    total_mass_participation_x_pct: float = 0.0
    total_mass_participation_z_pct: float = 0.0
    modes_x: list[ModalModeResult] = Field(default_factory=list)
    modes_z: list[ModalModeResult] = Field(default_factory=list)
    story_shears_x_kn: dict[str, float] = Field(default_factory=dict)
    story_shears_z_kn: dict[str, float] = Field(default_factory=dict)


class AnalysisDesignState(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    generated_at: str | None = None
    source: Literal["internal_dsm", "staad_anl"] = "internal_dsm"
    source_filename: str = ""
    params: DesignParameters = Field(default_factory=DesignParameters)
    story_drifts: list[StoryDriftResult] = Field(default_factory=list)
    response_spectrum_summary: ResponseSpectrumSummary | None = None
    nodal_displacements_mm: dict[str, dict[str, list[float]]] = Field(default_factory=dict)
    support_reactions: list[SupportReactionEnvelope] = Field(default_factory=list)
    beam_designs: list[BeamDesignResult] = Field(default_factory=list)
    column_designs: list[ColumnDesignResult] = Field(default_factory=list)
    footing_designs: list[FootingDesignResult] = Field(default_factory=list)
    combined_footing_designs: list[CombinedFootingDesign] = Field(default_factory=list)
    mat_foundation_design: MatFoundationDesign | None = None
    footing_coverage_ratio: float = 0.0
    footing_clashes: list[dict[str, Any]] = Field(default_factory=list)
    pinned_design_views: list[dict[str, str]] = Field(default_factory=list, max_length=50)
    smrf_joint_checks: list[SmrfJointCheckResult] = Field(default_factory=list)
    retaining_wall_inputs: list[RetainingWallInput] = Field(default_factory=list)
    retaining_wall_designs: list[RetainingWallDesign] = Field(default_factory=list)
    slab_designs: list[SlabDesignSchedule] = Field(default_factory=list)
    stair_inputs: list[StairDesignInput] = Field(default_factory=list)
    stair_designs: list[StairDesignResult] = Field(default_factory=list)
    strap_footing_designs: list[StrapFootingDesign] = Field(default_factory=list)
    roof_truss_inputs: list[RoofTrussInput] = Field(default_factory=list)
    roof_truss_designs: list[RoofTrussDesign] = Field(default_factory=list)
    validation_issues: list[DesignCheckIssue] = Field(default_factory=list)
    engineer_approved: bool = False
    approved_at: str | None = None
    approved_by: str | None = None
    approved_git_commit: str | None = None
    approved_verification_run_id: str | None = None
    approved_release_gate: str | None = None
    approved_unverified_override: bool = False
    approved_override_reason: str | None = None
    approved_input_fingerprint: str | None = None
    solver_stability_status: Literal[
        "STABLE",
        "STABILIZED_ROTATIONAL_DOF",
        "ILL_CONDITIONED",
        "MECHANISM_DETECTED",
        "UNSTABLE",
    ] | None = None
    solver_diagnostics: dict[str, Any] = Field(default_factory=dict)


class EngineerSignatory(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    engineer_name: str = ""
    title: str = "Civil / Structural Engineer"
    prc_license_no: str = ""
    prc_validity: str = ""
    ptr_no: str = ""
    ptr_date: str = ""
    ptr_place: str = ""
    tin: str = ""
    project_owner: str = ""
    project_address: str = ""
    geotech_report_ref: str = (
        "Pending geotechnical / soil boring report (required for >= 3 storeys per NBCP Sec. 302-5)"
    )


class BomCostParameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    region_preset: Literal["custom", "car_baguio", "ncr_manila", "cebu_visayas", "davao_mindanao"] = "car_baguio"
    concrete_waste_pct: float = Field(default=5.0, ge=0.0, le=50.0)
    rebar_waste_splice_pct: float = Field(default=12.0, ge=0.0, le=50.0)
    commercial_bar_length_m: Literal[6.0, 7.5, 9.0, 10.5, 12.0] = 6.0
    tie_wire_pct_of_rebar: float = Field(default=1.5, ge=0.0, le=10.0)
    rate_concrete_php_m3: float = Field(default=6500.0, ge=0.0, le=1e9)
    rate_rebar_php_kg: float = Field(default=52.0, ge=0.0, le=1e9)
    rate_tie_wire_php_kg: float = Field(default=95.0, ge=0.0, le=1e9)
    rate_formwork_php_m2: float = Field(default=650.0, ge=0.0, le=1e9)
    rate_chb_wall_php_m2: float = Field(default=950.0, ge=0.0, le=1e9)
    rate_structural_steel_php_kg: float = Field(default=95.0, ge=0.0, le=1e9)
    labor_pct_of_materials: float = Field(default=35.0, ge=0.0, le=200.0)
    labor_concrete_pct: float | None = Field(default=None, ge=0.0, le=200.0)
    labor_rebar_pct: float | None = Field(default=None, ge=0.0, le=200.0)
    labor_formwork_pct: float | None = Field(default=None, ge=0.0, le=200.0)
    include_chb_masonry: bool = True

    @field_validator("commercial_bar_length_m", mode="before")
    @classmethod
    def coerce_bar_length_float(cls, v: Any):
        if isinstance(v, (int, str)):
            try:
                return float(v)
            except (TypeError, ValueError):
                return v
        return v


class ConcreteQuantityRow(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    element_group: str
    member_count: int = Field(ge=0)
    net_volume_m3: float = Field(ge=0.0)
    gross_volume_m3: float = Field(ge=0.0)
    formwork_area_m2: float = Field(ge=0.0)


class RebarQuantityRow(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    diameter_mm: int = Field(gt=0)
    grade_label: str
    unit_mass_kg_m: float = Field(gt=0.0)
    net_length_m: float = Field(ge=0.0)
    gross_length_m: float = Field(ge=0.0)
    total_weight_kg: float = Field(ge=0.0)
    commercial_pieces: int = Field(ge=0)


class BomCostLine(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    item_no: str
    description: str
    quantity: float = Field(ge=0.0)
    unit: str
    unit_cost_php: float = Field(ge=0.0)
    material_cost_php: float = Field(ge=0.0)
    labor_cost_php: float = Field(ge=0.0)
    total_cost_php: float = Field(ge=0.0)


class BomSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    total_concrete_net_m3: float = 0.0
    total_concrete_gross_m3: float = 0.0
    total_rebar_kg: float = 0.0
    rebar_ratio_kg_per_m3: float = 0.0
    total_tie_wire_kg: float = 0.0
    total_formwork_m2: float = 0.0
    total_chb_area_m2: float = 0.0
    total_structural_steel_kg: float = 0.0
    total_material_cost_php: float = 0.0
    total_labor_cost_php: float = 0.0
    grand_total_cost_php: float = 0.0
    concrete_rows: list[ConcreteQuantityRow] = Field(default_factory=list)
    rebar_rows: list[RebarQuantityRow] = Field(default_factory=list)
    cost_lines: list[BomCostLine] = Field(default_factory=list)


class ReportGenerationOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    template_preset: Literal["obo_executive", "standard_technical"] = "obo_executive"
    appendix_depth: Literal["compact", "full_obo"] = "compact"
    include_toc: bool = True
    include_compliance_scorecard: bool = True
    include_engineering_charts: bool = True
    include_prc_ptr_attachments: bool = True
    include_load_combinations: bool = True
    include_full_member_schedules: bool = True
    include_bom_cost_estimate: bool = True
    include_staad_snippet: bool = False
    include_detailing_plates: bool = True
    include_highlighted_3d_views: bool = True
    include_owner_conforme: bool = True
    custom_disclaimer: str = ""
    revision_history: list[dict[str, str]] = Field(default_factory=list)
    report_revision: str = "Rev. 0 — For Building Permit Submission"


class ReportState(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    generated_at: str | None = None
    signatory: EngineerSignatory = Field(default_factory=EngineerSignatory)
    bom_params: BomCostParameters = Field(default_factory=BomCostParameters)
    options: ReportGenerationOptions = Field(default_factory=ReportGenerationOptions)
    bom: BomSummary | None = None
    readiness_warnings: list[str] = Field(default_factory=list)


class CadSheetConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    sheet_no: str = Field(min_length=1, max_length=20)
    title: str = Field(min_length=1, max_length=160)
    plan_scale: int | None = Field(default=None, ge=20, le=500)
    items: list[str] = Field(default_factory=list)


class CadDrawingOptions(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    sheet_size: Literal["A1", "A2", "A3"] = "A1"
    plan_scale: int = Field(default=100, ge=20, le=500)
    detail_scale: int = Field(default=25, ge=5, le=100)
    sheet_prefix: str = Field(default="S", min_length=1, max_length=10)
    include_general_notes: bool = True
    include_foundation_plan: bool = True
    include_framing_plans: bool = True
    include_schedules: bool = True
    include_typical_details: bool = True
    preset: Literal["custom", "a1_permit_set", "a3_individual_floors"] = "a1_permit_set"
    dwg_version: Literal["ACAD2010", "ACAD2013", "ACAD2018"] = "ACAD2013"
    sheets: list[CadSheetConfig] = Field(default_factory=list)


class CadSheetSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    sheet_no: str
    title: str
    contents: list[str] = Field(default_factory=list)
    entity_count: int = Field(default=0, ge=0)
    overflow: bool = False


class CadDrawingState(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    generated_at: str | None = None
    options: CadDrawingOptions = Field(default_factory=CadDrawingOptions)
    sheets: list[CadSheetSummary] = Field(default_factory=list)
    total_entities: int = Field(default=0, ge=0)
    layers: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    available_items: list[dict[str, str]] = Field(default_factory=list)


class ProjectRevisionSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    revision_id: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=200)
    created_at: str
    notes: str = ""
    node_count: int = Field(default=0, ge=0)
    member_count: int = Field(default=0, ge=0)
    total_concrete_m3: float = Field(default=0.0, ge=0.0)
    total_rebar_kg: float = Field(default=0.0, ge=0.0)
    grand_total_cost_php: float = Field(default=0.0, ge=0.0)
    frozen_state: dict[str, Any] = Field(default_factory=dict)


class ChbWallLine(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    wall_id: str = Field(min_length=1)
    floor_level: str = ""
    start_m: list[float] = Field(min_length=2, max_length=2)
    end_m: list[float] = Field(min_length=2, max_length=2)
    thickness_mm: Literal[100, 150, 200] = 150
    height_m: float = Field(default=2.8, gt=0.2, le=12.0)
    plastered: bool = True
    opening_deduction_ratio: float = Field(default=0.0, ge=0.0, le=0.8)
    label: str = ""
    source_doc_id: str = ""


class ProjectState(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)
    schema_version: int = Field(default=2, ge=1)
    project_info: ProjectInfo
    levels: list[Level] = Field(..., max_length=200)
    grids: Grids = Field(default_factory=Grids)
    columns: list[Column] = Field(..., max_length=5000)
    beams: list[Beam] = Field(default_factory=list, max_length=10000)
    openings: list[FloorOpening] = Field(default_factory=list)
    chb_walls: list[ChbWallLine] = Field(default_factory=list, max_length=5000)
    structural_model: StructuralModelState = Field(default_factory=StructuralModelState)
    member_sizing: MemberSizingState = Field(default_factory=MemberSizingState)
    load_generation: LoadGenerationState = Field(default_factory=LoadGenerationState)
    analysis_design: AnalysisDesignState = Field(default_factory=AnalysisDesignState)
    reporting: ReportState = Field(default_factory=ReportState)
    cad_drawings: CadDrawingState = Field(default_factory=CadDrawingState)
    revisions: list[ProjectRevisionSnapshot] = Field(default_factory=list, max_length=200)
    soil_investigation: SoilInvestigationParams = Field(default_factory=SoilInvestigationParams)
    foundation_system: Literal["isolated_combined", "mat_raft"] = "isolated_combined"
    merged_footing_groups: list[list[int]] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_references(self):
        level_ids = {x.id for x in self.levels}
        col_ids = {x.id for x in self.columns}
        if len(level_ids) != len(self.levels):
            raise ValueError("Level IDs must be unique.")
        if len(col_ids) != len(self.columns):
            raise ValueError("Column IDs must be unique.")
        for beam in self.beams:
            if beam.start_col not in col_ids or beam.end_col not in col_ids:
                raise ValueError(f"{beam.id}: beam references an unknown column.")
            if beam.level not in level_ids:
                raise ValueError(f"{beam.id}: beam references an unknown level.")
            if beam.start_col == beam.end_col:
                raise ValueError(f"{beam.id}: start and end columns must differ.")
        return self


def compute_engineering_input_fingerprint(project: ProjectState) -> str:
    """Canonical SHA-256 hash of all engineering inputs affecting structural analysis & design."""
    ad = project.analysis_design
    payload = {
        "schema_version": project.schema_version,
        "design_code": project.project_info.design_code,
        "materials": project.project_info.materials.model_dump(mode="json"),
        "levels": [lv.model_dump(mode="json") for lv in project.levels],
        "grids": project.grids.model_dump(mode="json"),
        "columns": [c.model_dump(mode="json") for c in project.columns],
        "beams": [b.model_dump(mode="json") for b in project.beams],
        "openings": [o.model_dump(mode="json") for o in project.openings],
        "chb_walls": [w.model_dump(mode="json") for w in project.chb_walls],
        "soil_investigation": project.soil_investigation.model_dump(mode="json"),
        "foundation_system": project.foundation_system,
        "merged_footing_groups": project.merged_footing_groups,
        "structural_model": project.structural_model.model_dump(
            mode="json", exclude={"engineer_approved", "generated_at", "validation_issues"}
        ),
        "member_sizing": project.member_sizing.model_dump(
            mode="json", exclude={"engineer_approved", "generated_at", "validation_issues"}
        ),
        "load_generation": project.load_generation.model_dump(
            mode="json", exclude={"engineer_approved", "generated_at", "validation_issues"}
        ),
        "design_inputs": {
            "params": ad.params.model_dump(mode="json"),
            "retaining_wall_inputs": [rw.model_dump(mode="json") for rw in ad.retaining_wall_inputs],
            "stair_inputs": [st.model_dump(mode="json") for st in ad.stair_inputs],
            "roof_truss_inputs": [tr.model_dump(mode="json") for tr in ad.roof_truss_inputs],
            "strap_footing_designs": [sf.model_dump(mode="json") for sf in ad.strap_footing_designs],
            "member_design_overrides": {
                "beams": [
                    (
                        b.member_id,
                        b.width_mm,
                        b.depth_mm,
                        b.bars_top_start,
                        b.bars_bot_mid,
                        b.bars_top_end,
                        b.stirrups_support,
                        b.stirrups_midspan,
                    )
                    for b in ad.beam_designs
                ],
                "columns": [
                    (c.member_id, c.width_mm, c.depth_mm, c.main_bars, c.ties_confined, c.ties_mid)
                    for c in ad.column_designs
                ],
                "footings": [
                    (f.footing_tag, f.node_id, f.b_m, f.l_m, f.thickness_mm, f.bottom_bars_x, f.bottom_bars_z)
                    for f in ad.footing_designs
                ],
                "combined_footings": [
                    (
                        cf.combined_id,
                        cf.merged_node_ids,
                        cf.length_l_m,
                        cf.width_b_m,
                        cf.thickness_mm,
                        cf.top_long_bars,
                        cf.bot_long_bars,
                        cf.bot_trans_bars,
                    )
                    for cf in ad.combined_footing_designs
                ],
                "mat_foundation": (
                    (
                        ad.mat_foundation_design.mat_id,
                        ad.mat_foundation_design.width_bx_m,
                        ad.mat_foundation_design.length_lz_m,
                        ad.mat_foundation_design.thickness_mm,
                        ad.mat_foundation_design.top_bars_x,
                        ad.mat_foundation_design.top_bars_z,
                        ad.mat_foundation_design.bot_bars_x,
                        ad.mat_foundation_design.bot_bars_z,
                    )
                    if ad.mat_foundation_design is not None
                    else None
                ),
            },
        },
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def clear_design_approval(ad: AnalysisDesignState) -> None:
    """Reset engineer approval flags and metadata when engineering inputs change."""
    ad.engineer_approved = False
    ad.approved_at = None
    ad.approved_by = None
    ad.approved_git_commit = None
    ad.approved_verification_run_id = None
    ad.approved_release_gate = None
    ad.approved_unverified_override = False
    ad.approved_override_reason = None
    ad.approved_input_fingerprint = None
