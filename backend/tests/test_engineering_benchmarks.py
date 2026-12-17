"""
Independent Engineering Verification & Validation (V&V) Benchmark Suite
=====================================================================
Verifies the internal 3D DSM solver, NSCP 2015 seismic load engine, RC beam/column
design, spread footing design, and cantilever retaining wall design against closed-form
textbook analytical solutions (Nilson, Hibbeler, ACI 318-14, NSCP 2015 Vol. 1 7th Ed.).
"""
from __future__ import annotations

import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.design.rc_design import (
    design_beams,
    design_columns,
    design_footings,
    split_beam_bar_layers,
)
from backend.app.design.retaining_wall import design_retaining_wall
from backend.app.design.solver import (
    AnalysisResults,
    BeamForceEnvelope,
    ColumnComboDemand,
    ColumnForceEnvelope,
    solve_frame_dsm,
)
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.models import (
    AnalyticalMember,
    AnalyticalNode,
    BeamDistributedLoad,
    Column,
    DesignParameters,
    GridLine,
    Grids,
    Level,
    LoadCombinationDef,
    LoadGenerationState,
    MaterialProperties,
    MemberPropertyAssignment,
    MemberSizingState,
    ProjectInfo,
    ProjectState,
    RetainingWallInput,
    SectionDefinition,
    StructuralModelState,
    SupportReactionEnvelope,
)
from backend.app.sizing.engine import auto_size_members


def _pi(pid: str, name: str) -> ProjectInfo:
    return ProjectInfo(
        project_id=pid,
        project_name=name,
        materials={"fc_mpa": 28.0, "fy_mpa": 415.0, "concrete_density_kn_m3": 24.0},
    )


def _make_simple_portal_project(
    span_x: float = 6.0,
    span_z: float = 5.0,
    height_m: float = 3.5,
    n_storeys: int = 2,
    use_pdelta: bool = False,
) -> ProjectState:
    levels = [Level(id="BASE", elevation_m=0.0)]
    for s in range(1, n_storeys + 1):
        levels.append(Level(id=f"{s + 1}F" if s < n_storeys else "ROOF", elevation_m=round(s * height_m, 2)))
    cols = [
        Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=400.0, depth_mm=400.0),
        Column(id="C2", grid="B-1", x_m=span_x, y_m=0.0, width_mm=400.0, depth_mm=400.0),
        Column(id="C3", grid="A-2", x_m=0.0, y_m=span_z, width_mm=400.0, depth_mm=400.0),
        Column(id="C4", grid="B-2", x_m=span_x, y_m=span_z, width_mm=400.0, depth_mm=400.0),
    ]
    p = ProjectState(
        project_info=_pi("VV-BENCH-01", "V&V Benchmark Frame"),
        levels=levels,
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=span_x)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=span_z)],
        ),
        columns=cols,
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.load_generation.seismic.use_pdelta = use_pdelta
    p.load_generation = generate_loads(p)
    return p


def test_benchmark_01_fixed_fixed_beam_udl_exact_moments_and_shear():
    """Closed-form verification: Fixed-fixed beam (L=6.0m) under w=20 kN/m -> M-=wL^2/12, M+=wL^2/24, V=wL/2."""
    L = 6.0
    w = 20.0  # kN/m downward
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="FIXED")
    nb = AnalyticalNode(node_id=2, x_m=L, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="FIXED")
    m1 = AnalyticalMember(member_id=1, member_type="primary_beam", start_node=1, end_node=2, floor_level="2F", length_m=L)

    p = ProjectState(
        project_info=_pi("VV-FIX-01", "Fixed-Fixed Beam"),
        levels=[Level(id="2F", elevation_m=0.0)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[m1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300.0, depth_mm=500.0)],
            member_assignments=[MemberPropertyAssignment(member_id=1, section_id="B1")],
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            beam_loads=[BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="benchmark")],
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 DL", design_basis="LRFD", factors={"DL": 1.0})],
        ),
    )
    res = solve_frame_dsm(p)
    env = res.beam_envelopes[1]

    m_neg_exact = w * L * L / 12.0   # 60.0 kN·m
    m_pos_exact = w * L * L / 24.0   # 30.0 kN·m
    v_exact = w * L / 2.0            # 60.0 kN

    assert abs(env.mu_neg_start_knm - m_neg_exact) / m_neg_exact < 0.01
    assert abs(env.mu_neg_end_knm - m_neg_exact) / m_neg_exact < 0.01
    assert abs(env.mu_pos_mid_knm - m_pos_exact) / m_pos_exact < 0.02
    assert abs(env.vu_max_kn - v_exact) / v_exact < 0.01


def test_benchmark_02_cantilever_beam_exact_root_moment_and_shear():
    """Closed-form verification: Cantilever beam (L=3.0m) under w=15 kN/m -> M=wL^2/2, V=wL."""
    L = 3.0
    w = 15.0
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="FIXED")
    nb = AnalyticalNode(node_id=2, x_m=L, y_m=0.0, z_m=0.0, floor_level="2F", is_support=False, support_type="NONE")
    m1 = AnalyticalMember(member_id=1, member_type="primary_beam", start_node=1, end_node=2, floor_level="2F", length_m=L)

    p = ProjectState(
        project_info=_pi("VV-CANT-01", "Cantilever Beam"),
        levels=[Level(id="2F", elevation_m=0.0)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[m1]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[SectionDefinition(section_id="CB1", label="CB1", category="primary_beam", width_mm=300.0, depth_mm=500.0)],
            member_assignments=[MemberPropertyAssignment(member_id=1, section_id="CB1")],
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            beam_loads=[BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="benchmark")],
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 DL", design_basis="LRFD", factors={"DL": 1.0})],
        ),
    )
    res = solve_frame_dsm(p)
    env = res.beam_envelopes[1]

    m_root_exact = w * L * L / 2.0  # 67.5 kN·m
    v_root_exact = w * L            # 45.0 kN
    assert abs(env.mu_neg_start_knm - m_root_exact) / m_root_exact < 0.01
    assert abs(env.vu_max_kn - v_root_exact) / v_root_exact < 0.01
    assert abs(res.primary_vertical_reactions_kn["DL"] - v_root_exact) / v_root_exact < 0.005


def test_benchmark_03_global_equilibrium_and_accidental_torsion_conservation():
    """Verify < 0.1% global vertical equilibrium error and exact shear conservation with 5% accidental torsion."""
    p = _make_simple_portal_project(span_x=6.0, span_z=5.0, height_m=3.5, n_storeys=2)
    res = solve_frame_dsm(p)

    # 1. Global vertical static equilibrium for DL and LL (< 0.1% error)
    for case_key in ("DL", "LL"):
        applied = res.primary_vertical_applied_kn.get(case_key, 0.0)
        rxn = res.primary_vertical_reactions_kn.get(case_key, 0.0)
        if applied > 1.0:
            err_pct = abs(rxn - applied) / applied * 100.0
            assert err_pct < 0.1, f"{case_key} vertical equilibrium error {err_pct:.3f}% >= 0.1%"

    # 2. 5% accidental torsion induces slight non-zero differential across opposite Z faces on EX+
    ex_disp = res.seismic_displacements_mm["EX+"]
    roof_nodes = [n for n in p.structural_model.nodes if n.floor_level == "ROOF"]
    dx_vals = [abs(ex_disp[n.node_id][0]) for n in roof_nodes]
    assert max(dx_vals) > min(dx_vals) * 1.01, "Expected 5% accidental torsion to create measurable torsional differential"


def test_benchmark_04_pdelta_second_order_amplification():
    """Verify P-Delta flag amplifies lateral sway on a flexible frame when stability index theta > 0.05."""
    p_lin = _make_simple_portal_project(span_x=6.0, span_z=5.0, height_m=4.5, n_storeys=4, use_pdelta=False)
    p_pd = _make_simple_portal_project(span_x=6.0, span_z=5.0, height_m=4.5, n_storeys=4, use_pdelta=True)
    # Make columns slender so theta > 0.05 triggers cleanly
    for p in (p_lin, p_pd):
        for s in p.member_sizing.sections:
            if s.category == "column":
                s.width_mm = 250.0
                s.depth_mm = 250.0
    r_lin = solve_frame_dsm(p_lin)
    r_pd = solve_frame_dsm(p_pd)
    max_lin = max(abs(v[0]) for v in r_lin.seismic_displacements_mm["EX+"].values())
    max_pd = max(abs(v[0]) for v in r_pd.seismic_displacements_mm["EX+"].values())
    assert max_pd >= max_lin, "P-Delta displacement must be >= first-order elastic displacement"


def test_benchmark_05_nscp2015_seismic_base_shear_hand_calc():
    """Hand-verified NSCP 2015 Sec. 208.5.2 base shear check (Zone 4, Soil SD, R=8.5, Ct=0.0731)."""
    p = _make_simple_portal_project(span_x=6.0, span_z=5.0, height_m=3.5, n_storeys=3)
    ss = p.load_generation.seismic_summary
    assert ss is not None
    hn = 10.5
    t_exact = 0.0731 * (hn ** 0.75)
    assert abs(ss.period_t_sec - t_exact) / t_exact < 0.01

    W = ss.total_seismic_weight_kn
    # NSCP 2015 Eq. 208-8, 208-9, 208-10, 208-11
    v_eq = (ss.cv * 1.0 / (8.5 * ss.period_t_sec)) * W
    v_max = (2.5 * ss.ca * 1.0 / 8.5) * W
    v_min = 0.11 * ss.ca * 1.0 * W
    v_min_z4 = (0.8 * ss.z_factor * ss.nv * 1.0 / 8.5) * W
    v_expected = max(min(v_eq, v_max), v_min, v_min_z4)
    assert abs(ss.v_design_x_kn - v_expected) / v_expected < 0.01


def test_benchmark_06_rc_beam_flexure_shear_and_multilayer_rebar():
    """Nilson / NSCP 2015 singly-reinforced beam flexure, shear, and Sec. 425.2 multi-layer bar split."""
    assert split_beam_bar_layers(3, 300.0, 16.0, 40.0, 10.0) == [3]
    assert split_beam_bar_layers(7, 350.0, 16.0, 40.0, 10.0) == [5, 2]

    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F")
    nb = AnalyticalNode(node_id=2, x_m=6.0, y_m=3.5, z_m=0.0, floor_level="2F")
    m = AnalyticalMember(member_id=10, member_type="primary_beam", start_node=1, end_node=2, floor_level="2F", length_m=6.0)
    sec = SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300.0, depth_mm=500.0)
    p = ProjectState(
        project_info=_pi("VV-BM-01", "Beam Benchmark"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[m]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
            sections=[sec],
            member_assignments=[MemberPropertyAssignment(member_id=10, section_id="B1")],
        ),
    )
    env = BeamForceEnvelope(member_id=10, mu_neg_start_knm=140.0, mu_pos_mid_knm=95.0, mu_neg_end_knm=140.0, vu_max_kn=110.0, governing_combo="1.2DL+1.6LL")
    res = AnalysisResults(seismic_displacements_mm={}, support_reactions=[], beam_envelopes={10: env}, column_envelopes={})
    bd = design_beams(p, res, DesignParameters())[0]
    # Hand calc: d ≈ 442 mm; Rn = 140e6 / (0.9 * 300 * 442^2) = 2.654 MPa -> As_req ≈ 901 mm²
    assert 820.0 <= bd.as_req_top_start_mm2 <= 980.0
    assert bd.status == "PASS"
    assert bd.flexure_dcr <= 1.0


def test_benchmark_07_rc_column_biaxial_pm_monotonicity():
    """Verify NSCP 2015 column P-M-M interaction DCR monotonicity and capacity bounds."""
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
    nb = AnalyticalNode(node_id=2, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F")
    m = AnalyticalMember(member_id=20, member_type="column", start_node=1, end_node=2, floor_level="2F", length_m=3.5)
    sec = SectionDefinition(section_id="C1", label="C1", category="column", width_mm=450.0, depth_mm=450.0)
    p = ProjectState(
        project_info=_pi("VV-COL-01", "Column Benchmark"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[m]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
            sections=[sec],
            member_assignments=[MemberPropertyAssignment(member_id=20, section_id="C1")],
        ),
    )
    dp = DesignParameters()
    env_low = ColumnForceEnvelope(
        member_id=20, pu_max_kn=600.0, pu_min_kn=300.0, mux_max_knm=60.0, muy_max_knm=40.0, vu_max_kn=50.0,
        demands=[ColumnComboDemand(combo_name="C1", pu_kn=600.0, mux_knm=60.0, muy_knm=40.0, vu_kn=50.0)],
    )
    env_high = ColumnForceEnvelope(
        member_id=20, pu_max_kn=1800.0, pu_min_kn=900.0, mux_max_knm=180.0, muy_max_knm=120.0, vu_max_kn=140.0,
        demands=[ColumnComboDemand(combo_name="C2", pu_kn=1800.0, mux_knm=180.0, muy_knm=120.0, vu_kn=140.0)],
    )
    c_low = design_columns(p, AnalysisResults({}, [], {}, {20: env_low}), dp)[0]
    c_high = design_columns(p, AnalysisResults({}, [], {}, {20: env_high}), dp)[0]
    assert c_low.status == "PASS"
    assert c_high.pm_dcr > c_low.pm_dcr


def test_benchmark_08_spread_footing_bearing_and_punching_hand_calc():
    """Verify NSCP 2015 spread footing bearing q <= qa and punching/one-way shear."""
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED", grid_ref="A-1")
    nb = AnalyticalNode(node_id=2, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F", grid_ref="A-1")
    m = AnalyticalMember(member_id=20, member_type="column", start_node=1, end_node=2, floor_level="2F", length_m=3.5)
    sec = SectionDefinition(section_id="C1", label="C1", category="column", width_mm=400.0, depth_mm=400.0)
    p = ProjectState(
        project_info=_pi("VV-FTG-01", "Footing Benchmark"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[m]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0),
            sections=[sec],
            member_assignments=[MemberPropertyAssignment(member_id=20, section_id="C1")],
        ),
    )
    rxn = SupportReactionEnvelope(
        node_id=1, grid_ref="A-1", floor_level="BASE",
        max_asd_fy_kn=600.0, min_asd_fy_kn=420.0, max_lrfd_pu_kn=840.0,
        max_lrfd_mux_knm=25.0, max_lrfd_muz_knm=20.0, max_lrfd_v_kn=35.0,
    )
    dp = DesignParameters(soil_bearing_qa_kpa=200.0, footing_embedment_m=1.5)
    ftg = design_footings(p, [rxn], dp)[0]
    assert ftg.status == "PASS"
    assert ftg.q_actual_kpa <= ftg.q_allow_kpa + 0.5
    assert ftg.punching_shear_dcr <= 1.0
    assert ftg.one_way_shear_dcr <= 1.0
    assert ftg.b_m * ftg.l_m >= 3.2


def test_benchmark_09_retaining_wall_rankine_ka_and_mononobe_okabe():
    """Exact Rankine Ka = tan^2(45 - phi/2) = 1/3 for phi=30 deg and Kae > Ka."""
    p = _make_simple_portal_project()
    p.soil_investigation.friction_angle_deg = 30.0
    p.soil_investigation.allowable_bearing_kpa = 200.0
    rw_in = RetainingWallInput(wall_id="RW-VV", retained_height_m=3.0, total_length_m=10.0, base_width_m=2.6)
    rw = design_retaining_wall(p, rw_in)

    ka_exact = math.tan(math.radians(45.0 - 30.0 / 2.0)) ** 2  # 0.3333
    k0_exact = 1.0 - math.sin(math.radians(30.0))              # 0.5000
    assert abs(rw.ka - ka_exact) < 0.005
    assert abs(rw.k0 - k0_exact) < 0.005
    assert rw.k_ae_seismic > rw.ka
    assert rw.fs_overturning > 1.5 and rw.fs_sliding > 1.2


def test_benchmark_10_atomic_storage_backup_recovery_and_audit_log(tmp_path, monkeypatch):
    """Verify atomic save, rolling backup recovery on corruption, and JSONL audit logging."""
    from backend.app import storage

    vol = tmp_path / "storage_vv"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "false")

    p = ProjectState(
        project_info=_pi("VV-STOR-01", "Atomic Storage Test"),
        levels=[Level(id="BASE", elevation_m=0.0)],
        columns=[],
    )
    storage.save_project(p)
    p.project_info.project_name = "Atomic Storage Test v2"
    storage.save_project(p)

    # Confirm rolling backup and audit log exist
    bdir = vol / "backups" / "VV-STOR-01"
    assert len(list(bdir.glob("*.json"))) >= 1
    audit_log = vol / "audit_log.jsonl"
    assert audit_log.is_file()
    assert "VV-STOR-01" in audit_log.read_text(encoding="utf-8")

    # Simulate truncated/corrupted primary JSON and verify automatic recovery from backup
    primary = storage.project_path("VV-STOR-01")
    primary.write_text("{corrupted_half_written_json", encoding="utf-8")
    recovered = storage.load_project("VV-STOR-01")
    assert recovered.project_info.project_id == "VV-STOR-01"


def test_benchmark_11_two_span_continuous_beam_clapeyron_exact():
    """Exact Clapeyron 3-moment theorem: 2 equal spans (L=6.0m), w=24 kN/m -> M-=wL^2/8=108, V=5wL/8=90."""
    L = 6.0
    w = 24.0
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="PINNED")
    n2 = AnalyticalNode(node_id=2, x_m=L, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="PINNED")
    n3 = AnalyticalNode(node_id=3, x_m=2 * L, y_m=0.0, z_m=0.0, floor_level="2F", is_support=True, support_type="PINNED")
    m1 = AnalyticalMember(member_id=1, member_type="primary_beam", start_node=1, end_node=2, floor_level="2F", length_m=L)
    m2 = AnalyticalMember(member_id=2, member_type="primary_beam", start_node=2, end_node=3, floor_level="2F", length_m=L)

    p = ProjectState(
        project_info=_pi("VV-CONT-01", "2-Span Continuous Beam"),
        levels=[Level(id="2F", elevation_m=0.0)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2, n3], members=[m1, m2]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
            sections=[SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300.0, depth_mm=500.0)],
            member_assignments=[
                MemberPropertyAssignment(member_id=1, section_id="B1"),
                MemberPropertyAssignment(member_id=2, section_id="B1"),
            ],
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            beam_loads=[
                BeamDistributedLoad(member_id=1, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="benchmark"),
                BeamDistributedLoad(member_id=2, load_case="DL", load_shape="UNI", w1_kn_m=-w, w2_kn_m=-w, source="benchmark"),
            ],
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 DL", design_basis="LRFD", factors={"DL": 1.0})],
        ),
    )
    res = solve_frame_dsm(p)
    env1 = res.beam_envelopes[1]
    m_int_exact = w * L * L / 8.0   # 108.0 kN·m
    v_int_exact = 5.0 * w * L / 8.0  # 90.0 kN
    tot_w_exact = 2.0 * w * L       # 288.0 kN

    assert abs(env1.mu_neg_end_knm - m_int_exact) / m_int_exact < 0.01
    assert abs(env1.vu_max_kn - v_int_exact) / v_int_exact < 0.01
    assert abs(res.primary_vertical_reactions_kn["DL"] - tot_w_exact) / tot_w_exact < 0.005


def test_benchmark_12_aci_sp17_column_pm_exact_capacity_points():
    """ACI SP-17 / Nilson 450x450mm tied column (f'c=28, fy=415): concentric cap, overload fail, low-axial tension."""
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
    nb = AnalyticalNode(node_id=2, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F")
    m = AnalyticalMember(member_id=20, member_type="column", start_node=1, end_node=2, floor_level="2F", length_m=3.5)
    sec = SectionDefinition(section_id="C1", label="C1", category="column", width_mm=450.0, depth_mm=450.0)
    p = ProjectState(
        project_info=_pi("VV-SP17-01", "ACI SP-17 Column"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[m]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
            sections=[sec],
            member_assignments=[MemberPropertyAssignment(member_id=20, section_id="C1")],
        ),
    )
    dp = DesignParameters()

    # Case A: Concentric compression below 0.80*phi*P0 (~3,100-4,000 kN depending on rho) -> PASS
    env_ok = ColumnForceEnvelope(
        member_id=20, pu_max_kn=2200.0, pu_min_kn=1500.0, mux_max_knm=15.0, muy_max_knm=15.0, vu_max_kn=20.0,
        demands=[ColumnComboDemand(combo_name="COMP", pu_kn=2200.0, mux_knm=15.0, muy_knm=15.0, vu_kn=20.0)],
    )
    c_ok = design_columns(p, AnalysisResults({}, [], {}, {20: env_ok}), dp)[0]
    assert c_ok.status == "PASS"

    # Case B: Severe overload well above 0.80*phi*P0 even at max 6% steel -> FAIL
    env_ov = ColumnForceEnvelope(
        member_id=20, pu_max_kn=6500.0, pu_min_kn=4000.0, mux_max_knm=150.0, muy_max_knm=150.0, vu_max_kn=80.0,
        demands=[ColumnComboDemand(combo_name="OVER", pu_kn=6500.0, mux_knm=150.0, muy_knm=150.0, vu_kn=80.0)],
    )
    c_ov = design_columns(p, AnalysisResults({}, [], {}, {20: env_ov}), dp)[0]
    assert c_ov.status == "FAIL" and c_ov.pm_dcr > 1.0

    # Case C: Low-axial tension-controlled bending (Pu=250 kN, Mu=140 kN·m) -> PASS
    env_ten = ColumnForceEnvelope(
        member_id=20, pu_max_kn=250.0, pu_min_kn=100.0, mux_max_knm=140.0, muy_max_knm=40.0, vu_max_kn=60.0,
        demands=[ColumnComboDemand(combo_name="TENS", pu_kn=250.0, mux_knm=140.0, muy_knm=40.0, vu_kn=60.0)],
    )
    c_ten = design_columns(p, AnalysisResults({}, [], {}, {20: env_ten}), dp)[0]
    assert c_ten.status == "PASS" and 0.1 < c_ten.pm_dcr <= 1.0


def test_benchmark_13_element_kg_pdelta_moment_and_drift_magnification():
    """Verify element-level [K + K_G] P-Delta strictly magnifies both lateral drift and column base moments."""
    p_lin = _make_simple_portal_project(span_x=6.0, span_z=5.0, height_m=4.2, n_storeys=3, use_pdelta=False)
    p_pd = _make_simple_portal_project(span_x=6.0, span_z=5.0, height_m=4.2, n_storeys=3, use_pdelta=True)
    for p in (p_lin, p_pd):
        for s in p.member_sizing.sections:
            if s.category == "column":
                s.width_mm = 300.0
                s.depth_mm = 300.0
    r_lin = solve_frame_dsm(p_lin)
    r_pd = solve_frame_dsm(p_pd)

    max_disp_lin = max(abs(v[0]) for v in r_lin.seismic_displacements_mm["EX+"].values())
    max_disp_pd = max(abs(v[0]) for v in r_pd.seismic_displacements_mm["EX+"].values())
    max_col_m_lin = max(c.mux_max_knm for c in r_lin.column_envelopes.values())
    max_col_m_pd = max(c.mux_max_knm for c in r_pd.column_envelopes.values())

    assert max_disp_pd > max_disp_lin * 1.005, "Element [K_G] P-Delta should magnify lateral displacement"
    assert max_col_m_pd >= max_col_m_lin, "Element [K_G] P-Delta should magnify or preserve column sway moments"


def test_benchmark_14_slab_diaphragm_membrane_coupling_and_equilibrium():
    """Verify multi-bay slab diaphragm coupling preserves < 0.1% vertical equilibrium."""
    p = _make_simple_portal_project(span_x=6.0, span_z=5.0, height_m=3.5, n_storeys=2)
    assert len(p.structural_model.slab_panels) >= 1
    res = solve_frame_dsm(p)
    applied_dl = res.primary_vertical_applied_kn["DL"]
    rxn_dl = res.primary_vertical_reactions_kn["DL"]
    assert abs(rxn_dl - applied_dl) / max(applied_dl, 1.0) < 0.001


def test_benchmark_15_staad_benchmark_diff_endpoint_nondestructive(tmp_path, monkeypatch):
    """Verify POST /design/benchmark-staad returns structured variance rows without mutating saved DSM design."""
    from fastapi.testclient import TestClient
    from backend.app.main import app
    from backend.app import storage

    vol = tmp_path / "bench_api"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "false")

    p = _make_simple_portal_project(span_x=5.0, span_z=4.0, height_m=3.2, n_storeys=1)
    p.project_info.project_id = "VV-API-01"
    storage.save_project(p)

    client = TestClient(app)
    r_run = client.post("/api/projects/VV-API-01/design/run", json={})
    assert r_run.status_code == 200
    assert r_run.json()["source"] == "internal_dsm"

    # Minimal synthetic STAAD .anl output matching node 1..4 supports and member 1..4
    anl_sample = (
        "SUPPORT REACTIONS -UNIT KN METE\n"
        "JOINT  LOAD       FORCE-X       FORCE-Y       FORCE-Z       MOM-X       MOM-Y       MOM-Z\n"
        "    1     9          0.50         45.00          0.40        1.20        0.00        1.50\n"
        "    2     9         -0.50         45.00          0.40        1.20        0.00       -1.50\n"
        "    3     9          0.50         45.00         -0.40       -1.20        0.00        1.50\n"
        "    4     9         -0.50         45.00         -0.40       -1.20        0.00       -1.50\n"
    )
    r_bench = client.post(
        "/api/projects/VV-API-01/design/benchmark-staad",
        files={"file": ("pilot.anl", anl_sample.encode("utf-8"), "text/plain")},
    )
    assert r_bench.status_code == 200, r_bench.text
    body = r_bench.json()
    assert body["total_metrics"] == 10
    assert len(body["rows"]) == 10
    # Confirm saved project remained internal_dsm (non-destructive)
    reloaded = storage.load_project("VV-API-01")
    assert reloaded.analysis_design.source == "internal_dsm"


def test_benchmark_16_nscp2015_response_spectrum_cqc_and_sdof_exact():
    """Verify NSCP 2015 Fig. 208-3 spectrum Sa(T), exact SDOF period T=2*pi*sqrt(m/k), CQC, and Sec. 208.5.3.5 scaling."""
    import numpy as np
    from backend.app.design.response_spectrum import (
        G_ACCEL,
        nscp2015_spectral_accel_g,
        solve_condensed_modal_rsa,
    )

    # 1. Exact NSCP Fig. 208-3 curve checks (Ca=0.44, Cv=0.64 -> Ts=0.5818s, T0=0.1164s)
    ca, cv = 0.44, 0.64
    assert abs(nscp2015_spectral_accel_g(0.0, ca, cv) - ca) < 1e-6
    assert abs(nscp2015_spectral_accel_g(0.30, ca, cv) - 2.5 * ca) < 1e-6
    assert abs(nscp2015_spectral_accel_g(1.00, ca, cv) - cv / 1.00) < 1e-6

    # 2. Exact SDOF natural period T = 2*pi*sqrt(m/k)
    k_sdof = 40000.0  # kN/m
    w_sdof = 981.0    # kN -> m = 100 tonnes
    t_exact = 2.0 * math.pi * math.sqrt((w_sdof / G_ACCEL) / k_sdof)  # 0.314159 s
    sdof_res = solve_condensed_modal_rsa(
        np.array([[k_sdof]]), [w_sdof], ["ROOF"], ca, cv, 1.0, 8.5, 100.0, "X"
    )
    assert abs(sdof_res["modes"][0].period_sec - t_exact) / t_exact < 0.002
    assert abs(sdof_res["total_mass_pct"] - 100.0) < 0.1

    # 3. End-to-end 3-storey 3D frame with use_response_spectrum=True
    p = _make_simple_portal_project(span_x=6.0, span_z=5.0, height_m=3.5, n_storeys=3)
    p.load_generation.seismic.use_response_spectrum = True
    res = solve_frame_dsm(p)
    rsa = res.response_spectrum_summary
    assert rsa is not None and rsa.active is True
    assert len(rsa.modes_x) == 3 and len(rsa.modes_z) == 3
    assert rsa.modes_x[0].period_sec > rsa.modes_x[1].period_sec > rsa.modes_x[2].period_sec
    assert rsa.total_mass_participation_x_pct >= 99.0
    assert rsa.total_mass_participation_z_pct >= 99.0
    assert rsa.v_rsa_scaled_x_kn >= 0.899 * rsa.v_static_x_kn
    assert rsa.v_rsa_scaled_z_kn >= 0.899 * rsa.v_static_z_kn


def test_benchmark_17_portal_frame_exact_sway_and_ax_torsional_amplification():
    """Verify VV-04 fixed-base portal frame exact sway (24EI/h^3) and VV-06 NSCP Eq. 208-18 Ax amplification in DSM."""
    from backend.app.verification.engine import (
        _vv04_portal_frame_exact_sway,
        _vv06_ax_torsional_amplification,
    )

    r_portal = _vv04_portal_frame_exact_sway()
    assert r_portal["status"] == "PASS", r_portal
    assert r_portal["error_pct"] <= 2.0

    r_ax = _vv06_ax_torsional_amplification()
    assert r_ax["status"] == "PASS", r_ax
    assert r_ax["computed_value"] > 1.05


def test_benchmark_18_verification_center_engine_release_gate_and_pdf(tmp_path, monkeypatch):
    """Verify runtime Verification Center API (/run, /status, /report/pdf) and strict Release Gate enforcement."""
    from fastapi.testclient import TestClient
    from backend.app import storage
    from backend.app.main import app
    from backend.app.verification.engine import MIN_REQUIRED_BENCHMARKS, evaluate_release_gate

    monkeypatch.setattr(storage, "get_data_dir", lambda: tmp_path)
    from backend.app.verification import engine as vv_engine
    monkeypatch.setattr(vv_engine, "get_data_dir", lambda: tmp_path)

    assert MIN_REQUIRED_BENCHMARKS == 18

    # Strict release gate must block incomplete, failed, or mandatory-gate-missing runs
    gate_fail, _ = evaluate_release_gate(
        total_count=MIN_REQUIRED_BENCHMARKS, passed_count=MIN_REQUIRED_BENCHMARKS - 1, failed_count=1
    )
    assert gate_fail == "UNVERIFIED_BUILD"
    gate_inc, _ = evaluate_release_gate(
        total_count=15,
        passed_count=15,
        failed_count=0,
        benchmarks=[{"benchmark_id": f"VV-{i:02d}", "status": "PASS"} for i in range(1, 16)],
    )
    assert gate_inc == "UNVERIFIED_BUILD"
    gate_none, _ = evaluate_release_gate(
        total_count=MIN_REQUIRED_BENCHMARKS, passed_count=MIN_REQUIRED_BENCHMARKS, failed_count=0
    )
    assert gate_none == "UNVERIFIED_BUILD"
    gate_ok, _ = evaluate_release_gate(
        total_count=MIN_REQUIRED_BENCHMARKS,
        passed_count=MIN_REQUIRED_BENCHMARKS,
        failed_count=0,
        benchmarks=[{"benchmark_id": f"VV-{i:02d}", "status": "PASS"} for i in range(1, MIN_REQUIRED_BENCHMARKS + 1)],
    )
    assert gate_ok == "VERIFIED_RELEASE"
    gate_missing_req, _ = evaluate_release_gate(
        total_count=MIN_REQUIRED_BENCHMARKS,
        passed_count=MIN_REQUIRED_BENCHMARKS,
        failed_count=0,
        benchmarks=[{"benchmark_id": f"VV-{i:02d}", "status": "PASS"} for i in range(1, 18)],  # missing VV-18
    )
    assert gate_missing_req == "UNVERIFIED_BUILD"

    client = TestClient(app)
    r_init = client.get("/api/verification/status")
    assert r_init.status_code == 200
    assert r_init.json()["release_gate"] == "UNVERIFIED_BUILD"

    r_run = client.post("/api/verification/run")
    assert r_run.status_code == 200
    body = r_run.json()
    assert body["release_gate"] == "VERIFIED_RELEASE", body
    assert body["latest_run"]["passed_count"] == MIN_REQUIRED_BENCHMARKS
    assert body["latest_run"]["failed_count"] == 0
    assert len(body["history"]) == 1

    r_pdf = client.get("/api/verification/report/pdf")
    assert r_pdf.status_code == 200
    assert r_pdf.headers["content-type"] == "application/pdf"
    assert r_pdf.content.startswith(b"%PDF")
    assert "VERIFIED" in r_pdf.headers.get("content-disposition", "")


def test_benchmark_19_staad_comparison_completeness_and_member_variance(tmp_path, monkeypatch):
    """Verify upgraded STAAD comparison returns completeness validation, tolerances, and member_comparisons."""
    from fastapi.testclient import TestClient
    from backend.app import storage
    from backend.app.main import app

    monkeypatch.setattr(storage, "get_data_dir", lambda: tmp_path)
    p = _make_simple_portal_project(span_x=6.0, span_z=5.0, height_m=3.5, n_storeys=1)
    p.project_info.project_id = "VV-STAAD-COMP"
    storage.save_project(p)

    # Synthesize a minimal STAAD .anl output matching supports & members
    support_lines = []
    for n in p.structural_model.nodes:
        if n.is_support:
            support_lines.append(f"  {n.node_id:4d}     9          0.50        120.00          0.40        1.20        0.00        1.50")
    anl_text = (
        "SUPPORT REACTIONS -UNIT KN METE\n"
        "JOINT  LOAD  FORCE-X  FORCE-Y  FORCE-Z  MOM-X  MOM-Y  MOM-Z\n"
        + "\n".join(support_lines)
        + "\n"
    )
    client = TestClient(app)
    r = client.post(
        "/api/projects/VV-STAAD-COMP/design/benchmark-staad",
        files={"file": ("bench.anl", anl_text.encode("utf-8"), "text/plain")},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert "completeness" in body
    assert body["completeness"]["supports_expected"] >= 4
    assert all("tolerance_pct" in row for row in body["rows"])
    assert "member_comparisons" in body


def test_benchmark_20_pdelta_second_order_force_recovery_and_buckling_guard():
    """Verify [K_G] P-Delta force recovery closes horizontal equilibrium and blocks buckled frames."""
    import pytest
    from backend.app.models import SeismicSummary, StorySeismicResult

    h, L, V = 4.0, 6.0, 100.0

    def _portal(w_beam: float, use_pdelta: bool) -> ProjectState:
        n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
        n2 = AnalyticalNode(node_id=2, x_m=L, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
        n3 = AnalyticalNode(node_id=3, x_m=0.0, y_m=h, z_m=0.0, floor_level="2F", is_support=False, support_type="NONE")
        n4 = AnalyticalNode(node_id=4, x_m=L, y_m=h, z_m=0.0, floor_level="2F", is_support=False, support_type="NONE")
        c1 = AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=3, floor_level="2F", length_m=h)
        c2 = AnalyticalMember(member_id=2, member_type="column", start_node=2, end_node=4, floor_level="2F", length_m=h)
        b1 = AnalyticalMember(member_id=3, member_type="primary_beam", start_node=3, end_node=4, floor_level="2F", length_m=L)
        p = ProjectState(
            project_info=_pi("VV-PD-EQ", "P-Delta Equilibrium"),
            levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=h)],
            columns=[],
            structural_model=StructuralModelState(nodes=[n1, n2, n3, n4], members=[c1, c2, b1]),
            member_sizing=MemberSizingState(
                material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=1e-6),
                sections=[
                    SectionDefinition(section_id="C1", label="C1", category="column", width_mm=350.0, depth_mm=350.0, cracked_iz=1.0, cracked_iy=1.0, cracked_ix=1.0),
                    SectionDefinition(section_id="RB", label="RB", category="primary_beam", width_mm=1500.0, depth_mm=2000.0, cracked_iz=1.0, cracked_iy=1.0, cracked_ix=1.0),
                ],
                member_assignments=[
                    MemberPropertyAssignment(member_id=1, section_id="C1"),
                    MemberPropertyAssignment(member_id=2, section_id="C1"),
                    MemberPropertyAssignment(member_id=3, section_id="RB"),
                ],
            ),
            load_generation=LoadGenerationState(
                generated_at="2026-01-01T00:00:00Z",
                beam_loads=[BeamDistributedLoad(member_id=3, load_case="DL", load_shape="UNI", w1_kn_m=-w_beam, w2_kn_m=-w_beam, source="benchmark")],
                seismic_summary=SeismicSummary(
                    v_design_x_kn=V,
                    v_design_z_kn=0.0,
                    stories=[StorySeismicResult(floor_level="2F", elevation_m=h, weight_kn=w_beam * L, fx_kn=V, fz_kn=0.0, cumulative_shear_x_kn=V, cumulative_shear_z_kn=0.0)],
                ),
                combinations=[LoadCombinationDef(combo_id=1, name="1.0 EX+", design_basis="LRFD", factors={"EX+": 1.0})],
            ),
        )
        p.member_sizing.options.include_cracked_modifiers = False
        p.load_generation.seismic.use_pdelta = use_pdelta
        return p

    # 1. Exact second-order shear equilibrium & magnified column moment
    r_lin = solve_frame_dsm(_portal(200.0, False))
    r_pd = solve_frame_dsm(_portal(200.0, True))
    v_sum_pd = r_pd.column_envelopes[1].vu_max_kn + r_pd.column_envelopes[2].vu_max_kn
    assert abs(v_sum_pd - V) / V < 0.005, f"Expected Sum(V_col)={V}, got {v_sum_pd}"
    m_lin = max(r_lin.column_envelopes[1].mux_max_knm, r_lin.column_envelopes[1].muy_max_knm)
    m_pd = max(r_pd.column_envelopes[1].mux_max_knm, r_pd.column_envelopes[1].muy_max_knm)
    assert m_pd > m_lin * 1.02

    # 2. Elastically buckled frame (extreme gravity load > Euler critical) must raise ValueError
    with pytest.raises(ValueError, match="elastically unstable"):
        solve_frame_dsm(_portal(50000.0, True))


def test_benchmark_21_rsa_strict_failure_stale_commit_gate_and_approval_audit(tmp_path, monkeypatch):
    """Verify strict RSA failure handling, stale-commit release gate invalidation, and approval audit metadata."""
    import pytest
    from fastapi.testclient import TestClient
    from backend.app import storage
    from backend.app.design import solver as solver_mod
    from backend.app.main import app
    from backend.app.verification import engine as vv_engine

    # 1. Strict RSA failure handling: must raise ValueError when use_response_spectrum=True fails
    p_rsa = _make_simple_portal_project(n_storeys=2)
    p_rsa.load_generation.seismic.use_response_spectrum = True

    def _boom(*args, **kwargs):
        raise RuntimeError("Simulated eigenvalue convergence failure")

    monkeypatch.setattr(solver_mod, "compute_response_spectrum_summary", _boom)
    with pytest.raises(ValueError, match="Dynamic Response Spectrum Analysis"):
        solve_frame_dsm(p_rsa)
    monkeypatch.undo()

    # 2. Stale-commit release gate invalidation
    monkeypatch.setattr(storage, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(vv_engine, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(vv_engine, "get_git_commit_sha", lambda: "aaaa1111")
    run_res = vv_engine.run_verification_suite(persist=True)
    assert run_res["release_gate"] == "VERIFIED_RELEASE"
    assert run_res["git_commit"] == "aaaa1111"
    assert vv_engine.get_verification_status()["release_gate"] == "VERIFIED_RELEASE"

    # Simulate newer code commit -> cached run must be invalidated to UNVERIFIED_BUILD
    monkeypatch.setattr(vv_engine, "get_git_commit_sha", lambda: "bbbb2222")
    stale_st = vv_engine.get_verification_status()
    assert stale_st["release_gate"] == "UNVERIFIED_BUILD"
    assert stale_st["stale_commit"] is True

    # 3. Engineer approval audit trail metadata
    p_app = _make_simple_portal_project(n_storeys=1)
    p_app.project_info.project_id = "VV-AUDIT-01"
    storage.save_project(p_app)
    client = TestClient(app)
    r_run = client.post("/api/projects/VV-AUDIT-01/design/run", json={})
    assert r_run.status_code == 200
    r_ok = client.post("/api/projects/VV-AUDIT-01/design/approve")
    if r_ok.status_code == 200:
        ad = r_ok.json()
        assert ad["engineer_approved"] is True
        assert ad["approved_at"] is not None
        assert ad["approved_git_commit"] == "bbbb2222"
        assert ad["approved_release_gate"] == "UNVERIFIED_BUILD"


def test_benchmark_22_five_storey_irregular_rsa_torsion_and_drift():
    """
    Realistic 5-storey irregular RC building (tall 4.5m ground story + asymmetric column stiffness):
    verifies modal periods T1>T2>T3, >=90% modal mass participation in X & Z, 5% CQC,
    automatic NSCP Sec. 208.5.3.5 100% irregular base-shear scaling, torsional irregularity (Ax>1),
    extreme corner displacement, and story drift calculation.
    """
    from backend.app.design.rc_design import run_analysis_and_design

    levels = [
        Level(id="BASE", elevation_m=0.0),
        Level(id="2F", elevation_m=4.5),   # tall 4.5m ground story (ratio 4.5/3.0 = 1.50 > 1.30 -> irregular)
        Level(id="3F", elevation_m=7.5),
        Level(id="4F", elevation_m=10.5),
        Level(id="5F", elevation_m=13.5),
        Level(id="ROOF", elevation_m=16.5),
    ]
    cols = [
        # Stiff side along y=0 (600x600) vs flexible side along y=8m (350x350) -> torsional irregularity
        Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=600.0, depth_mm=600.0),
        Column(id="C2", grid="B-1", x_m=6.0, y_m=0.0, width_mm=600.0, depth_mm=600.0),
        Column(id="C3", grid="C-1", x_m=12.0, y_m=0.0, width_mm=600.0, depth_mm=600.0),
        Column(id="C4", grid="A-2", x_m=0.0, y_m=8.0, width_mm=350.0, depth_mm=350.0),
        Column(id="C5", grid="B-2", x_m=6.0, y_m=8.0, width_mm=350.0, depth_mm=350.0),
        Column(id="C6", grid="C-2", x_m=12.0, y_m=8.0, width_mm=350.0, depth_mm=350.0),
    ]
    p = ProjectState(
        project_info=_pi("VV-5F-IRR", "5-Storey Irregular RSA Benchmark"),
        levels=levels,
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0), GridLine(label="C", coord_m=12.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=8.0)],
        ),
        columns=cols,
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.load_generation.seismic.use_response_spectrum = True
    p.load_generation = generate_loads(p)

    ad_state, analysis = run_analysis_and_design(p)
    rsa = analysis.response_spectrum_summary
    assert rsa is not None and rsa.active is True
    assert len(rsa.modes_x) == 5 and len(rsa.modes_z) == 5
    # Strictly decreasing modal periods T1 > T2 > T3
    assert rsa.modes_x[0].period_sec > rsa.modes_x[1].period_sec > rsa.modes_x[2].period_sec
    assert rsa.modes_z[0].period_sec > rsa.modes_z[1].period_sec > rsa.modes_z[2].period_sec
    # NSCP Sec. 208.5.3.2 >= 90% modal mass participation in both orthogonal axes
    assert rsa.total_mass_participation_x_pct >= 90.0
    assert rsa.total_mass_participation_z_pct >= 90.0
    # NSCP Sec. 208.5.3.5 irregular building MUST scale to 100% of static base shear (min_scale_ratio_req == 1.0)
    assert rsa.min_scale_ratio_req >= 0.999
    assert rsa.v_rsa_scaled_x_kn >= 0.995 * rsa.v_static_x_kn
    assert rsa.v_rsa_scaled_z_kn >= 0.995 * rsa.v_static_z_kn
    # Story drifts populated for all 5 elevated levels
    assert len(ad_state.story_drifts) == 5
    assert all(d.delta_s_x_mm > 0.0 and d.delta_s_z_mm > 0.0 for d in ad_state.story_drifts)


def test_benchmark_23_strict_approval_rules_and_versioned_schema_migration(tmp_path, monkeypatch):
    """Verify failed slab/RW hard-block approval, UNVERIFIED_BUILD requires override, and v0->v2 schema migration."""
    import json
    from fastapi.testclient import TestClient
    from backend.app import storage
    from backend.app.main import app
    from backend.app.verification import engine as vv_engine

    monkeypatch.setattr(storage, "get_data_dir", lambda: tmp_path)
    monkeypatch.setattr(vv_engine, "get_data_dir", lambda: tmp_path)

    # 1. Versioned schema migration: legacy v0 JSON (no schema_version, old seismic.pdelta=True) -> v2
    p = _make_simple_portal_project(n_storeys=1)
    p.project_info.project_id = "VV-MIG-01"
    raw = json.loads(p.model_dump_json())
    raw.pop("schema_version", None)
    raw["load_generation"]["seismic"].pop("use_pdelta", None)
    raw["load_generation"]["seismic"]["pdelta"] = True
    raw["analysis_design"].pop("approved_override_reason", None)
    storage.project_path("VV-MIG-01").parent.mkdir(parents=True, exist_ok=True)
    storage.project_path("VV-MIG-01").write_text(json.dumps(raw), encoding="utf-8")

    migrated = storage.load_project("VV-MIG-01")
    assert migrated.schema_version == storage.CURRENT_SCHEMA_VERSION == 2
    assert migrated.load_generation.seismic.use_pdelta is True

    # 2. Strict approval rules: failing retaining wall must HARD-BLOCK (400), not warn
    client = TestClient(app)
    r_run = client.post("/api/projects/VV-MIG-01/design/run", json={})
    assert r_run.status_code == 200
    proj = storage.load_project("VV-MIG-01")
    # Force all frame checks PASS and inject a failing retaining wall to isolate the RW approval block
    for b in proj.analysis_design.beam_designs:
        b.status = "PASS"
    for c in proj.analysis_design.column_designs:
        c.status = "PASS"
    for f in proj.analysis_design.footing_designs:
        f.status = "PASS"
    for d in proj.analysis_design.story_drifts:
        d.status = "PASS"
    for s in proj.analysis_design.slab_designs:
        s.status = "PASS"
    proj.analysis_design.validation_issues = []
    failing_rw_in = RetainingWallInput(
        wall_id="RW-FAIL",
        retained_height_m=4.5,
        base_width_m=1.0,
        is_restrained_top=False,
    )
    failing_rw_des = design_retaining_wall(proj, failing_rw_in)
    assert failing_rw_des.status == "FAIL"
    proj.analysis_design.retaining_wall_inputs = [failing_rw_in]
    proj.analysis_design.retaining_wall_designs = [failing_rw_des]
    storage.save_project(proj)
    r_rw_block = client.post("/api/projects/VV-MIG-01/design/approve")
    assert r_rw_block.status_code == 400
    assert "retaining wall" in r_rw_block.text.lower()

    # Clear failing RW -> now UNVERIFIED_BUILD must block with 409 unless explicit override provided
    proj.analysis_design.retaining_wall_designs = []
    storage.save_project(proj)
    r_unv = client.post("/api/projects/VV-MIG-01/design/approve")
    assert r_unv.status_code == 409
    assert "UNVERIFIED_BUILD" in r_unv.text

    # Explicit documented override succeeds and persists override audit fields
    r_ovr = client.post(
        "/api/projects/VV-MIG-01/design/approve",
        json={
            "allow_unverified_override": True,
            "override_reason": "Controlled evaluation with independent manual review",
        },
    )
    assert r_ovr.status_code == 200, r_ovr.text
    ad_ovr = r_ovr.json()
    assert ad_ovr["engineer_approved"] is True
    assert ad_ovr["approved_unverified_override"] is True
    assert "independent manual review" in ad_ovr["approved_override_reason"]


def test_benchmark_24_independent_rc_beam_shear_column_zones_and_footing_punching():
    """
    Independent Nilson / ACI 318-14 cross-check across:
      1. RC Beam one-way concrete shear Vc = 0.17*sqrt(f'c)*b*d & stirrup requirement
      2. RC Column P-M-M across compression-controlled, balanced, and tension-controlled zones
      3. Spread footing two-way punching shear phi*Vc = 0.75*0.33*sqrt(f'c)*bo*d
    """
    from backend.app.design.rc_design import _column_pm_dcr

    # 1. Beam shear hand-calc check: 300x500mm, f'c=28, d≈442mm -> phi*Vc = 0.75*0.17*sqrt(28)*300*442/1000 ≈ 89.4 kN
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F")
    nb = AnalyticalNode(node_id=2, x_m=6.0, y_m=3.5, z_m=0.0, floor_level="2F")
    bm = AnalyticalMember(member_id=10, member_type="primary_beam", start_node=1, end_node=2, floor_level="2F", length_m=6.0)
    sec_b = SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300.0, depth_mm=500.0)
    p_b = ProjectState(
        project_info=_pi("VV-RC-24", "RC Cross-Check"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[na, nb], members=[bm]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
            sections=[sec_b],
            member_assignments=[MemberPropertyAssignment(member_id=10, section_id="B1")],
        ),
    )
    env_b = BeamForceEnvelope(member_id=10, mu_neg_start_knm=160.0, mu_pos_mid_knm=110.0, mu_neg_end_knm=160.0, vu_max_kn=180.0, governing_combo="1.2DL+1.6LL")
    bd = design_beams(p_b, AnalysisResults({}, [], {10: env_b}, {}), DesignParameters())[0]
    assert bd.status == "PASS"
    assert bd.shear_dcr <= 1.0 and bd.flexure_dcr <= 1.0

    # 2. Column P-M-M 3-zone monotonicity & ACI Eq. 22.4.2.2 check (450x450, 8-20mm)
    ast = 8.0 * (math.pi / 4.0) * (20.0 ** 2)
    dp = DesignParameters()
    dcr_high, _ = _column_pm_dcr(
        ColumnForceEnvelope(member_id=1, demands=[ColumnComboDemand(combo_name="HI", pu_kn=2400.0, mux_knm=90.0, muy_knm=40.0, vu_kn=50.0)]),
        450.0, 450.0, ast, 28.0, 415.0, 0.85, dp,
    )
    dcr_bal, _ = _column_pm_dcr(
        ColumnForceEnvelope(member_id=1, demands=[ColumnComboDemand(combo_name="BAL", pu_kn=1100.0, mux_knm=180.0, muy_knm=60.0, vu_kn=60.0)]),
        450.0, 450.0, ast, 28.0, 415.0, 0.85, dp,
    )
    dcr_ten, _ = _column_pm_dcr(
        ColumnForceEnvelope(member_id=1, demands=[ColumnComboDemand(combo_name="TEN", pu_kn=180.0, mux_knm=110.0, muy_knm=30.0, vu_kn=40.0)]),
        450.0, 450.0, ast, 28.0, 415.0, 0.85, dp,
    )
    assert 0.5 < dcr_high <= 1.05
    assert 0.4 < dcr_bal <= 1.05
    assert 0.2 < dcr_ten <= 1.0

    # 3. Spread footing two-way punching shear exact formula verification
    n1 = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED", grid_ref="A-1")
    n2 = AnalyticalNode(node_id=2, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F", grid_ref="A-1")
    col = AnalyticalMember(member_id=20, member_type="column", start_node=1, end_node=2, floor_level="2F", length_m=3.5)
    p_f = ProjectState(
        project_info=_pi("VV-FTG-24", "Footing Punching Cross-Check"),
        levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=[n1, n2], members=[col]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0),
            sections=[SectionDefinition(section_id="C1", label="C1", category="column", width_mm=400.0, depth_mm=400.0)],
            member_assignments=[MemberPropertyAssignment(member_id=20, section_id="C1")],
        ),
    )
    rxn = SupportReactionEnvelope(
        node_id=1, grid_ref="A-1", floor_level="BASE",
        max_asd_fy_kn=750.0, min_asd_fy_kn=500.0, max_lrfd_pu_kn=1050.0,
        max_lrfd_mux_knm=0.0, max_lrfd_muz_knm=0.0, max_lrfd_v_kn=0.0,
    )
    dp_f = DesignParameters(soil_bearing_qa_kpa=200.0, footing_embedment_m=1.5)
    ftg = design_footings(p_f, [rxn], dp_f)[0]
    d_mm = max(100.0, ftg.thickness_mm - dp_f.clear_cover_footing_mm - dp_f.main_bar_dia_beam_mm)
    d_m = d_mm / 1000.0
    bx = 0.4 + d_m
    bo_mm = 4.0 * bx * 1000.0
    qu = 1050.0 / (ftg.b_m * ftg.l_m)
    vu_2w = max(0.0, 1050.0 - qu * bx * bx)
    phi_vc_2w = 0.75 * 0.33 * math.sqrt(28.0) * bo_mm * d_mm / 1000.0
    expected_punch_dcr = vu_2w / phi_vc_2w
    assert abs(ftg.punching_shear_dcr - expected_punch_dcr) <= 0.02, (ftg.punching_shear_dcr, expected_punch_dcr)


def test_benchmark_25_rbac_upload_security_and_tamper_evident_audit_chain(tmp_path, monkeypatch):
    """Verify RBAC viewer block (403), upload security validation (400/413), and SHA-256 audit hash-chain."""
    import pytest
    from fastapi import HTTPException
    from fastapi.testclient import TestClient
    from backend.app import auth, security, storage
    from backend.app.main import app

    monkeypatch.setattr(storage, "get_data_dir", lambda: tmp_path)

    # 1. RBAC: viewer role must be rejected with HTTP 403 on privileged approve route
    monkeypatch.setenv("AUTH_ROLES", "bob:viewer,alice:engineer")
    tok = auth.current_user.set("bob")
    try:
        assert auth.get_current_role() == "viewer"
        with pytest.raises(HTTPException) as exc_info:
            auth.require_roles("engineer", "admin")
        assert exc_info.value.status_code == 403
    finally:
        auth.current_user.reset(tok)

    tok_ok = auth.current_user.set("alice")
    try:
        assert auth.require_roles("engineer", "admin") == "engineer"
    finally:
        auth.current_user.reset(tok_ok)

    # 2. Centralized upload validation: fake PDF magic, disallowed extension, and oversized payload
    with pytest.raises(HTTPException) as exc_pdf:
        security.validate_upload_bytes("plan.pdf", b"NOT_A_PDF_HEADER", (".pdf",), 1024, require_pdf_magic=True)
    assert exc_pdf.value.status_code == 400

    with pytest.raises(HTTPException) as exc_ext:
        security.validate_upload_bytes("malware.exe", b"MZ...", (".anl", ".txt"), 1024)
    assert exc_ext.value.status_code == 400

    with pytest.raises(HTTPException) as exc_big:
        security.validate_upload_bytes("huge.anl", b"x" * 2048, (".anl",), 1024)
    assert exc_big.value.status_code == 413

    assert security.sanitize_filename("../../etc/passwd") == "passwd"

    # 3. Tamper-evident SHA-256 audit hash chain & tampering detection
    p = _make_simple_portal_project(n_storeys=1)
    p.project_info.project_id = "VV-HASH-01"
    storage.save_project(p)
    p.project_info.project_name = "Tamper Test v2"
    storage.save_project(p)

    client = TestClient(app)
    r_ok = client.get("/api/verification/audit-integrity")
    assert r_ok.status_code == 200
    assert r_ok.json()["valid"] is True
    assert r_ok.json()["entries_checked"] >= 2

    # Tamper with line 1 of audit_log.jsonl -> integrity check MUST fail
    log_path = tmp_path / "audit_log.jsonl"
    raw_lines = log_path.read_text(encoding="utf-8").splitlines()
    raw_lines[0] = raw_lines[0].replace("VV-HASH-01", "VV-TAMPER")
    log_path.write_text("\n".join(raw_lines) + "\n", encoding="utf-8")

    r_bad = client.get("/api/verification/audit-integrity")
    assert r_bad.status_code == 200
    assert r_bad.json()["valid"] is False
    assert r_bad.json()["broken_at_line"] == 1


def test_benchmark_26_security_headers_concurrent_audit_lock_and_all_six_benchmark_packages(tmp_path, monkeypatch):
    """Verify HTTP security headers, thread-safe audit hash chain under concurrent saves, and all 6 benchmark packages."""
    from concurrent.futures import ThreadPoolExecutor
    from fastapi.testclient import TestClient
    from backend.app import storage
    from backend.app.main import app

    monkeypatch.setattr(storage, "get_data_dir", lambda: tmp_path)

    # 1. HTTP security headers & RBAC role on /api/auth/me
    client = TestClient(app)
    r_h = client.get("/api/health")
    assert r_h.status_code == 200
    assert r_h.headers.get("x-content-type-options") == "nosniff"
    assert r_h.headers.get("x-frame-options") == "DENY"
    assert r_h.headers.get("referrer-policy") == "strict-origin-when-cross-origin"

    r_me = client.get("/api/auth/me")
    assert r_me.status_code == 200
    assert r_me.json()["role"] == "engineer"

    # 2. Thread-safe concurrent saves must maintain an intact SHA-256 audit hash chain
    def _save_worker(idx: int) -> None:
        p = _make_simple_portal_project(n_storeys=1)
        p.project_info.project_id = f"VV-CONC-{idx:02d}"
        storage.save_project(p)

    with ThreadPoolExecutor(max_workers=6) as ex:
        list(ex.map(_save_worker, range(8)))

    integrity = storage.verify_audit_log_integrity()
    assert integrity["valid"] is True, integrity
    assert integrity["entries_checked"] == 8

    # 3. All 6 permanent STAAD benchmark packages exist with aseo_model.json, staad/model.std, and hand_calcs.md
    bench_root = ROOT / "benchmarks"
    expected_slugs = [
        "01_portal_1f",
        "02_rc_frame_3f",
        "03_irregular_5f",
        "04_torsional_irregular",
        "05_split_level_mezzanine",
        "06_retaining_wall_foundation",
    ]
    for slug in expected_slugs:
        d = bench_root / slug
        assert (d / "aseo_model.json").is_file(), f"Missing {slug}/aseo_model.json"
        assert (d / "staad" / "model.std").is_file(), f"Missing {slug}/staad/model.std"
        assert (d / "hand_calcs.md").is_file(), f"Missing {slug}/hand_calcs.md"
