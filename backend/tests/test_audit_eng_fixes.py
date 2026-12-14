"""Regression tests for ENG-01..ENG-04 audit fixes (P-Delta releases, override design, footing BOM, calc sheets)."""

from __future__ import annotations

import math

from backend.app.design.rc_design import override_member_design, run_analysis_and_design
from backend.app.design.solver import solve_frame_dsm
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.models import (
    AnalyticalMember,
    AnalyticalNode,
    BeamDistributedLoad,
    BomCostParameters,
    Column,
    MemberOverrideRequest,
    FootingDesignResult,
    GridLine,
    Grids,
    Level,
    LoadCombinationDef,
    LoadGenerationState,
    MaterialProperties,
    MemberPropertyAssignment,
    MemberSizingState,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
    SectionDefinition,
    SeismicParameters,
    SeismicSummary,
    SizingOptions,
    StoryDriftResult,
    StorySeismicResult,
    StructuralModelState,
)
from backend.app.reports.bom_engine import compute_bom_summary
from backend.app.reports.calc_sheets import build_member_calculation_sheets
from backend.app.sizing.engine import auto_size_members


def _make_pdelta_released_portal() -> ProjectState:
    """1-storey portal with one pinned-top column under gravity + lateral seismic with P-Delta enabled."""
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    n2 = AnalyticalNode(node_id=2, x_m=5.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED")
    n3 = AnalyticalNode(node_id=3, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F")
    n4 = AnalyticalNode(node_id=4, x_m=5.0, y_m=3.5, z_m=0.0, floor_level="2F")

    c1 = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=3, floor_level="GF", length_m=3.5)
    c2 = AnalyticalMember(member_id=2, member_type="column", start_node=2, end_node=4, floor_level="GF", length_m=3.5)
    b1 = AnalyticalMember(member_id=3, member_type="primary_beam", start_node=3, end_node=4, floor_level="2F", length_m=5.0)

    return ProjectState(
        project_info=ProjectInfo(
            project_id="ENG01-PD",
            project_name="P-Delta Released Column",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=24.0),
        ),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2, n3, n4], members=[c1, c2, b1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=24.0),
            sections=[
                SectionDefinition(section_id="C1", label="C1", category="column", width_mm=400, depth_mm=400),
                SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300, depth_mm=500),
            ],
            member_assignments=[
                MemberPropertyAssignment(member_id=1, section_id="C1"),
                # Release end moment on column 2 while keeping frame stable via fixed column 1
                MemberPropertyAssignment(member_id=2, section_id="C1", release_end_moment=True),
                MemberPropertyAssignment(member_id=3, section_id="B1"),
            ],
            options=SizingOptions(include_cracked_modifiers=False),
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            beam_loads=[
                BeamDistributedLoad(member_id=3, load_case="DL", load_shape="UNI", w1_kn_m=-30.0, w2_kn_m=-30.0, source="test"),
                BeamDistributedLoad(member_id=3, load_case="LL", load_shape="UNI", w1_kn_m=-15.0, w2_kn_m=-15.0, source="test"),
            ],
            seismic=SeismicParameters(use_response_spectrum=False, use_pdelta=True),
            seismic_summary=SeismicSummary(
                v_design_x_kn=30.0,
                stories=[
                    StorySeismicResult(
                        floor_level="2F",
                        elevation_m=3.5,
                        weight_kn=200.0,
                        fx_kn=30.0,
                        fz_kn=0.0,
                        cumulative_shear_x_kn=30.0,
                        cumulative_shear_z_kn=0.0,
                    )
                ],
            ),
            combinations=[
                LoadCombinationDef(combo_id=1, name="1.2 DL + 1.0 EX+ + 0.5 LL", design_basis="LRFD", factors={"DL": 1.2, "EX+": 1.0, "LL": 0.5}),
            ],
        ),
    )


def _make_full_design_project() -> ProjectState:
    p = ProjectState(
        project_info=ProjectInfo(
            project_id="ENG-FULL",
            project_name="Audit Engineering Project",
            location="Manila",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=24.0),
        ),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=5.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=5.0)],
        ),
        columns=[
            Column(id="C-A1", grid="A-1", floor_level="GF", x_m=0.0, y_m=0.0, width_mm=300, depth_mm=600),
            Column(id="C-B1", grid="B-1", floor_level="GF", x_m=5.0, y_m=0.0, width_mm=300, depth_mm=600),
            Column(id="C-A2", grid="A-2", floor_level="GF", x_m=0.0, y_m=5.0, width_mm=300, depth_mm=600),
            Column(id="C-B2", grid="B-2", floor_level="GF", x_m=5.0, y_m=5.0, width_mm=300, depth_mm=600),
        ],
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.load_generation = generate_loads(p)
    p.analysis_design, _ = run_analysis_and_design(p)
    return p


def test_eng01_pdelta_with_released_column_succeeds() -> None:
    p = _make_pdelta_released_portal()
    res = solve_frame_dsm(p)
    assert res.solver_stability_status == "STABLE"
    assert 1 in res.column_envelopes and 2 in res.column_envelopes
    assert abs(res.case_displacements_mm["EX+"][3][0]) > 0.0


def test_eng02_override_column_min_d_tension_vc_and_footing_beta() -> None:
    p = _make_full_design_project()
    col = p.analysis_design.column_designs[0]
    # Force rectangular column with tension Pu_min < 0 and known Vu (gravity combo exercises Sec. 422.5 axial Vc)
    col.width_mm = 300.0
    col.depth_mm = 600.0
    col.governing_combo = "1.2 DL + 1.6 LL + 0.5 LR"
    col.pu_min_kn = -200.0
    col.vu_max_kn = 150.0
    ad_tens = override_member_design(
        p,
        MemberOverrideRequest(target_type="column", target_id=str(col.member_id), updates={"width_mm": 300.0, "depth_mm": 600.0}),
    )
    dcr_tens = next(c for c in ad_tens.column_designs if c.member_id == col.member_id).shear_dcr

    # Compare against compression Pu_min = +200 kN: tension must yield strictly higher shear DCR
    col2 = next(c for c in p.analysis_design.column_designs if c.member_id == col.member_id)
    col2.pu_min_kn = 200.0
    ad_comp = override_member_design(
        p,
        MemberOverrideRequest(target_type="column", target_id=str(col.member_id), updates={"width_mm": 300.0, "depth_mm": 600.0}),
    )
    dcr_comp = next(c for c in ad_comp.column_designs if c.member_id == col.member_id).shear_dcr
    assert dcr_tens > dcr_comp

    # Footing override respects beta_angle_deg = 90 rotation for column dims
    ftg = p.analysis_design.footing_designs[0]
    col_m = next(
        m for m in p.structural_model.members
        if m.member_type == "column" and (m.start_node == ftg.node_id or m.end_node == ftg.node_id)
    )
    asgn = next(a for a in p.member_sizing.member_assignments if a.member_id == col_m.member_id)
    sec = next(s for s in p.member_sizing.sections if s.section_id == asgn.section_id)
    sec.width_mm, sec.depth_mm = 300.0, 700.0
    ftg.pu_kn = 900.0
    asgn.beta_angle_deg = 0.0
    override_member_design(
        p,
        MemberOverrideRequest(target_type="footing", target_id=str(ftg.node_id), updates={"b_m": 2.6, "l_m": 1.6, "thickness_mm": 350.0}),
    )
    dcr_1w_b0 = float(next(f for f in p.analysis_design.footing_designs if f.node_id == ftg.node_id).one_way_shear_dcr)
    # With beta=90, dx=300mm vs beta=0 dx=700mm along long footing axis b_m=2.6m -> higher directional X one-way shear
    asgn.beta_angle_deg = 90.0
    ad_rot = override_member_design(
        p,
        MemberOverrideRequest(target_type="footing", target_id=str(ftg.node_id), updates={"b_m": 2.6, "l_m": 1.6, "thickness_mm": 350.0}),
    )
    ftg_after = next(f for f in ad_rot.footing_designs if f.node_id == ftg.node_id)
    assert ftg_after.punching_shear_dcr > 0.0
    assert ftg_after.one_way_shear_dcr > dcr_1w_b0


def test_eng03_bom_footing_cut_lengths_not_swapped() -> None:
    p = _make_full_design_project()
    # Isolate BOM to a single rectangular footing (b_m=3.0, l_m=1.2) with distinct bar diameters in X vs Z
    p.analysis_design.beam_designs = []
    p.analysis_design.column_designs = []
    p.analysis_design.combined_footing_designs = []
    p.analysis_design.slab_designs = []
    p.analysis_design.retaining_wall_designs = []
    p.analysis_design.footing_designs = [
        FootingDesignResult(
            footing_tag="F1",
            node_id=1,
            grid_ref="A-1",
            base_elevation_m=0.0,
            p_service_kn=300.0,
            pu_kn=420.0,
            b_m=3.0,
            l_m=1.2,
            thickness_mm=400.0,
            q_actual_kpa=120.0,
            q_allow_kpa=150.0,
            bearing_dcr=0.8,
            one_way_shear_dcr=0.5,
            punching_shear_dcr=0.5,
            governing_dcr=0.8,
            bottom_bars_x="10-16mm @ 125mm o.c.",
            bottom_bars_z="10-12mm @ 250mm o.c.",
            status="PASS",
        )
    ]
    bom = compute_bom_summary(p, BomCostParameters())
    rebar_by_dia = {r.diameter_mm: r.net_length_m for r in bom.rebar_rows}
    # 16mm bars run along X (b_m=3.0m) -> cut_x = 3.0 - 0.15 + 0.30 = 3.15m -> 10 * 3.15 = 31.5m
    # 12mm bars run along Z (l_m=1.2m) -> cut_z = 1.2 - 0.15 + 0.30 = 1.35m -> 10 * 1.35 = 13.5m
    assert rebar_by_dia[16] > rebar_by_dia[12] * 2.0
    assert math.isclose(rebar_by_dia[16], 31.5, rel_tol=1e-2)
    assert math.isclose(rebar_by_dia[12], 13.5, rel_tol=1e-2)


def test_eng04_calc_sheets_column_phi_pn_max_and_story_q() -> None:
    p = _make_full_design_project()
    # Set distinct column Pu/Vu on GF so summed story Q differs from single-column ratio
    gf_cols = [c for c in p.analysis_design.column_designs if c.floor_level == "GF"]
    assert len(gf_cols) >= 2
    gf_cols[0].pu_max_kn = 600.0
    gf_cols[0].vu_max_kn = 100.0
    gf_cols[0].governing_dcr = 0.95
    gf_cols[0].pm_dcr = 0.95
    for c in gf_cols[1:]:
        c.pu_max_kn = 1200.0
        c.vu_max_kn = 20.0
        c.governing_dcr = 0.40

    p.analysis_design.story_drifts = [
        StoryDriftResult(
            floor_level="GF",
            elevation_m=3.5,
            story_height_m=3.5,
            elastic_disp_x_mm=10.0,
            elastic_disp_z_mm=5.0,
            delta_s_x_mm=10.0,
            delta_s_z_mm=5.0,
            delta_m_x_mm=30.0,
            delta_m_z_mm=15.0,
            drift_ratio_x=0.008,
            drift_ratio_z=0.004,
            allowable_drift_mm=87.5,
            status="PASS",
        )
    ]

    data = build_member_calculation_sheets(p)
    col_sheet = data["col_sheets"][0]
    rows_map = {r[0]: r[1] for r in col_sheet["rows"]}
    assert "phi*Pn,max =" in rows_map["Axial-Flexural (P-M-M) Check"]

    # Expected story Q = (sum Pu * delta_o) / (sum Vu * H)
    sum_p = sum(c.pu_max_kn for c in gf_cols)
    sum_v = sum(abs(c.vu_max_kn) for c in gf_cols)
    expected_q = (sum_p * 0.010) / (sum_v * 3.5)
    assert f"Q = {expected_q:.4f}" in rows_map["Stability Index (Q) & Slenderness"]
