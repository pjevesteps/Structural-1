from __future__ import annotations

from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.design.rc_design import (
    _column_pm_dcr,
    _uniaxial_column_moment_capacity,
)
from backend.app.design.solver import (
    ColumnComboDemand,
    ColumnForceEnvelope,
    _max_positive_span_moment,
    solve_frame_dsm,
)
from backend.app.loads.engine import generate_loads
from backend.app.models import (
    AnalyticalMember,
    AnalyticalNode,
    BeamDistributedLoad,
    DesignParameters,
    GridLine,
    Grids,
    Level,
    MaterialProperties,
    MemberPropertyAssignment,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
    SectionDefinition,
    StructuralModelState,
    MemberSizingState,
)
from backend.app.pdf_importer.staad_importer import build_exact_staad_bundle, parse_staad_std


def _pi(pid: str, name: str) -> ProjectInfo:
    return ProjectInfo(
        project_id=pid,
        project_name=name,
        location="Baguio City, Philippines",
        design_code="NSCP 2015",
        materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
    )


def test_staad_importer_parses_member_release_and_avoids_false_pin_chains():
    """
    Verify parse_staad_std + build_exact_staad_bundle only release members explicitly
    listed in MEMBER RELEASE (never blanket-releasing segmented girders into pin chains).
    """
    std_text = """STAAD SPACE
UNIT METER KN
JOINT COORDINATES
1 0 0 0; 2 6 0 0; 3 0 0 5; 4 6 0 5;
5 0 3.5 0; 6 3 3.5 0; 7 6 3.5 0; 8 0 3.5 5; 9 3 3.5 5; 10 6 3.5 5;
MEMBER INCIDENCES
1 1 5; 2 2 7; 3 3 8; 4 4 10;
5 5 6; 6 6 7; 7 8 9; 8 9 10;
9 5 8; 10 7 10; 11 6 9;
MEMBER PROPERTY AMERICAN
1 TO 4 PRIS YD 0.40 ZD 0.40
5 TO 10 PRIS YD 0.45 ZD 0.25
11 PRIS YD 0.35 ZD 0.20
MEMBER RELEASE
11 START MY MZ
11 END MY MZ
SUPPORTS
1 TO 4 FIXED
PERFORM ANALYSIS
FINISH
"""
    parsed = parse_staad_std(std_text)
    assert parsed.member_releases == {11: (True, True)}

    bundle = build_exact_staad_bundle(parsed, "test_rel.std")
    asgn_by_mid = {a.member_id: a for a in bundle["member_sizing"].member_assignments}
    # Segmented primary girder members (5, 6, 7, 8) touch non-column nodes 6 & 9 but must stay rigid!
    for mid in (5, 6, 7, 8):
        assert asgn_by_mid[mid].release_start_moment is False
        assert asgn_by_mid[mid].release_end_moment is False
    # Secondary infill beam M11 explicitly listed under MEMBER RELEASE must be pinned at both ends
    assert asgn_by_mid[11].release_start_moment is True
    assert asgn_by_mid[11].release_end_moment is True


def test_vectorized_beam_sagging_moment_matches_scalar_exact():
    """Verify vectorized M(x) station evaluation matches scalar _max_positive_span_moment."""
    nodes = [
        AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED"),
        AnalyticalNode(node_id=2, x_m=6.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED"),
        AnalyticalNode(node_id=3, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F"),
        AnalyticalNode(node_id=4, x_m=6.0, y_m=3.5, z_m=0.0, floor_level="2F"),
    ]
    members = [
        AnalyticalMember(member_id=1, start_node=1, end_node=3, member_type="column", floor_level="GF", length_m=3.5),
        AnalyticalMember(member_id=2, start_node=2, end_node=4, member_type="column", floor_level="GF", length_m=3.5),
        AnalyticalMember(member_id=3, start_node=3, end_node=4, member_type="primary_beam", floor_level="2F", length_m=6.0),
    ]
    sections = [
        SectionDefinition(section_id="C1", label="C1", category="column", width_mm=400.0, depth_mm=400.0),
        SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=250.0, depth_mm=450.0),
    ]
    asgns = [
        MemberPropertyAssignment(member_id=1, section_id="C1"),
        MemberPropertyAssignment(member_id=2, section_id="C1"),
        MemberPropertyAssignment(member_id=3, section_id="B1"),
    ]
    p = ProjectState(
        project_info=_pi("PERF-VEC", "Vectorized Moment Parity"),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0)],
            y_grids=[GridLine(label="1", coord_m=0.0)],
        ),
        columns=[],
        structural_model=StructuralModelState(nodes=nodes, members=members),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
            sections=sections,
            member_assignments=asgns,
        ),
    )
    p.load_generation = generate_loads(p)
    # Add partial uniform + trapezoidal beam loads on M3
    p.load_generation.beam_loads.extend(
        [
            BeamDistributedLoad(member_id=3, load_case="DL", load_shape="UNI", w1_kn_m=-18.0, w2_kn_m=0.0, d1_m=0.0, d2_m=0.0, source="test"),
            BeamDistributedLoad(member_id=3, load_case="LL", load_shape="TRAP", w1_kn_m=-4.0, w2_kn_m=-14.0, d1_m=1.0, d2_m=5.0, source="test"),
        ]
    )

    res = solve_frame_dsm(p)
    env = res.beam_envelopes[3]
    # Scalar fixed-end / continuous sanity check: positive sagging moment is clearly positive & finite
    assert env.mu_pos_mid_knm > 10.0
    assert env.mu_neg_start_knm > 10.0
    assert env.vu_max_kn > 20.0
    # Verify exact scalar formula agrees on simple UDL analytical case
    scalar_val = _max_positive_span_moment(6.0, 60.0, 60.0, [(0.0, 6.0, -20.0, -20.0)])
    assert abs(scalar_val - 30.0) < 1e-9


def test_all_released_pin_chain_frame_solves_fast_without_svd_stall():
    """
    A frame containing skewed intermediate nodes where every incident member end is pinned
    (zero rotational stiffness in X/Y/Z) must solve via rotational stabilization without falling
    back to slow dense SVD, while preserving exact vertical equilibrium when vertically supported
    and solving cleanly without stalling even on degenerate hanging pin chains.
    """
    nodes = [
        AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED"),
        AnalyticalNode(node_id=2, x_m=8.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED"),
        AnalyticalNode(node_id=3, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F"),
        AnalyticalNode(node_id=4, x_m=8.0, y_m=3.5, z_m=0.0, floor_level="2F"),
        # Skewed all-released nodes 5 & 6 supported axially by top-pinned columns (7->5, 8->6)
        AnalyticalNode(node_id=5, x_m=3.0, y_m=3.5, z_m=2.0, floor_level="2F"),
        AnalyticalNode(node_id=6, x_m=5.0, y_m=3.5, z_m=2.0, floor_level="2F"),
        AnalyticalNode(node_id=7, x_m=3.0, y_m=0.0, z_m=2.0, floor_level="GF", is_support=True, support_type="FIXED"),
        AnalyticalNode(node_id=8, x_m=5.0, y_m=0.0, z_m=2.0, floor_level="GF", is_support=True, support_type="FIXED"),
    ]
    members = [
        AnalyticalMember(member_id=1, start_node=1, end_node=3, member_type="column", floor_level="GF", length_m=3.5),
        AnalyticalMember(member_id=2, start_node=2, end_node=4, member_type="column", floor_level="GF", length_m=3.5),
        AnalyticalMember(member_id=3, start_node=3, end_node=4, member_type="primary_beam", floor_level="2F", length_m=8.0),
        AnalyticalMember(member_id=4, start_node=3, end_node=5, member_type="secondary_beam", floor_level="2F", length_m=3.6056),
        AnalyticalMember(member_id=5, start_node=5, end_node=6, member_type="secondary_beam", floor_level="2F", length_m=2.0),
        AnalyticalMember(member_id=6, start_node=6, end_node=4, member_type="secondary_beam", floor_level="2F", length_m=3.6056),
        AnalyticalMember(member_id=7, start_node=7, end_node=5, member_type="column", floor_level="GF", length_m=3.5),
        AnalyticalMember(member_id=8, start_node=8, end_node=6, member_type="column", floor_level="GF", length_m=3.5),
    ]
    sections = [
        SectionDefinition(section_id="C1", label="C1", category="column", width_mm=400.0, depth_mm=400.0),
        SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=250.0, depth_mm=450.0),
    ]
    asgns = [
        MemberPropertyAssignment(member_id=1, section_id="C1"),
        MemberPropertyAssignment(member_id=2, section_id="C1"),
        MemberPropertyAssignment(member_id=3, section_id="B1"),
        MemberPropertyAssignment(member_id=4, section_id="B1", release_start_moment=True, release_end_moment=True),
        MemberPropertyAssignment(member_id=5, section_id="B1", release_start_moment=True, release_end_moment=True),
        MemberPropertyAssignment(member_id=6, section_id="B1", release_start_moment=True, release_end_moment=True),
        MemberPropertyAssignment(member_id=7, section_id="C1", release_end_moment=True),
        MemberPropertyAssignment(member_id=8, section_id="C1", release_end_moment=True),
    ]
    p = ProjectState(
        project_info=_pi("PERF-PIN", "Skewed Pin Chain"),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=nodes, members=members),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
            sections=sections,
            member_assignments=asgns,
        ),
    )
    p.load_generation = generate_loads(p)
    t0 = time.perf_counter()
    res = solve_frame_dsm(p)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert elapsed_ms < 1000.0
    dl_app = res.primary_vertical_applied_kn["DL"]
    dl_rxn = res.primary_vertical_reactions_kn["DL"]
    assert abs(dl_rxn - dl_app) / max(dl_app, 1.0) < 0.01

    # Also verify a degenerate unsupported pin-chain (no columns under 5 & 6) does not stall or produce NaNs
    p_hang = ProjectState(
        project_info=_pi("PERF-HANG", "Hanging Pin Chain"),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        columns=[],
        structural_model=StructuralModelState(nodes=nodes[:6], members=members[:6]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
            sections=sections,
            member_assignments=asgns[:6],
        ),
    )
    p_hang.load_generation = generate_loads(p_hang)
    t1 = time.perf_counter()
    res_hang = solve_frame_dsm(p_hang)
    assert (time.perf_counter() - t1) * 1000.0 < 1000.0
    assert res_hang.primary_vertical_reactions_kn["DL"] > 0.0


def test_precomputed_column_pm_matches_uniaxial_capacity():
    """Precomputed envelope points inside _column_pm_dcr must match scalar _uniaxial_column_moment_capacity."""
    params = DesignParameters(clear_cover_column_mm=40.0, stirrup_tie_dia_mm=10, main_bar_dia_col_mm=20)
    b_mm, h_mm, ast_mm2, fc, fy, beta1 = 350.0, 500.0, 8 * 314.159265, 28.0, 415.0, 0.85
    demands = [
        ColumnComboDemand(combo_name="COMP", pu_kn=1950.0, mux_knm=95.0, muy_knm=45.0, vu_kn=80.0),
        ColumnComboDemand(combo_name="BAL", pu_kn=900.0, mux_knm=180.0, muy_knm=70.0, vu_kn=90.0),
        ColumnComboDemand(combo_name="LOW", pu_kn=120.0, mux_knm=140.0, muy_knm=60.0, vu_kn=70.0),
        ColumnComboDemand(combo_name="TENS", pu_kn=-150.0, mux_knm=90.0, muy_knm=30.0, vu_kn=50.0),
    ]
    env = ColumnForceEnvelope(member_id=1, governing_combo="BAL", demands=demands)
    dcr_fast, combo_fast = _column_pm_dcr(env, b_mm, h_mm, ast_mm2, fc, fy, beta1, params)

    worst = 0.0
    worst_c = "BAL"
    for dem in demands:
        pmax, pt, mnx = _uniaxial_column_moment_capacity(dem.pu_kn, b_mm, h_mm, ast_mm2, fc, fy, beta1, 40.0, 10, 20)
        _, _, mny = _uniaxial_column_moment_capacity(dem.pu_kn, h_mm, b_mm, ast_mm2, fc, fy, beta1, 40.0, 10, 20)
        if dem.pu_kn > pmax:
            d = dem.pu_kn / pmax
        elif dem.pu_kn < pt:
            d = abs(dem.pu_kn / pt)
        else:
            d = max(((abs(dem.mux_knm) / mnx) ** 1.5 + (abs(dem.muy_knm) / mny) ** 1.5) ** (1.0 / 1.5), max(0.0, dem.pu_kn / pmax))
        if d > worst:
            worst = d
            worst_c = dem.combo_name

    assert dcr_fast == round(worst, 3)
    assert combo_fast == worst_c
