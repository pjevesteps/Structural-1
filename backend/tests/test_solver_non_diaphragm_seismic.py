"""Focused unit tests for tributary-mass-weighted lateral seismic distribution on non-diaphragm floors."""

from __future__ import annotations

import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.design.solver import solve_frame_dsm
from backend.app.models import (
    AnalyticalMember,
    AnalyticalNode,
    BeamDistributedLoad,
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
    SeismicSummary,
    SizingOptions,
    StorySeismicResult,
    StructuralModelState,
)


def _build_two_frame_non_diaphragm_project(
    *,
    w_frame_a_kn_m: float,
    w_frame_b_kn_m: float,
    density_kn_m3: float = 1e-9,
    v_x_kn: float = 100.0,
) -> ProjectState:
    """
    Two independent parallel 2D X-frames at z=0 (Frame A, stiffer 500x500 cols) and
    z=6 m (Frame B, softer 300x300 cols) with zero slab panels (non-diaphragm roof).
    """
    span_x = 5.0
    height_m = 3.5
    lz = 6.0

    nodes = [
        # Frame A (z = 0)
        AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED"),
        AnalyticalNode(node_id=2, x_m=span_x, y_m=0.0, z_m=0.0, floor_level="GF", is_support=True, support_type="FIXED"),
        AnalyticalNode(node_id=3, x_m=0.0, y_m=height_m, z_m=0.0, floor_level="ROOF"),
        AnalyticalNode(node_id=4, x_m=span_x, y_m=height_m, z_m=0.0, floor_level="ROOF"),
        # Frame B (z = 6 m)
        AnalyticalNode(node_id=5, x_m=0.0, y_m=0.0, z_m=lz, floor_level="GF", is_support=True, support_type="FIXED"),
        AnalyticalNode(node_id=6, x_m=span_x, y_m=0.0, z_m=lz, floor_level="GF", is_support=True, support_type="FIXED"),
        AnalyticalNode(node_id=7, x_m=0.0, y_m=height_m, z_m=lz, floor_level="ROOF"),
        AnalyticalNode(node_id=8, x_m=span_x, y_m=height_m, z_m=lz, floor_level="ROOF"),
    ]
    members = [
        # Frame A columns (1, 2) + beam (5)
        AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=3, floor_level="GF", length_m=height_m),
        AnalyticalMember(member_id=2, member_type="column", start_node=2, end_node=4, floor_level="GF", length_m=height_m),
        AnalyticalMember(member_id=5, member_type="primary_beam", start_node=3, end_node=4, floor_level="ROOF", length_m=span_x),
        # Frame B columns (3, 4) + beam (6)
        AnalyticalMember(member_id=3, member_type="column", start_node=5, end_node=7, floor_level="GF", length_m=height_m),
        AnalyticalMember(member_id=4, member_type="column", start_node=6, end_node=8, floor_level="GF", length_m=height_m),
        AnalyticalMember(member_id=6, member_type="primary_beam", start_node=7, end_node=8, floor_level="ROOF", length_m=span_x),
    ]
    beam_loads: list[BeamDistributedLoad] = []
    if w_frame_a_kn_m > 0.0:
        beam_loads.append(
            BeamDistributedLoad(
                member_id=5, load_case="DL", load_shape="UNI", w1_kn_m=-w_frame_a_kn_m, w2_kn_m=-w_frame_a_kn_m, source="test"
            )
        )
    if w_frame_b_kn_m > 0.0:
        beam_loads.append(
            BeamDistributedLoad(
                member_id=6, load_case="DL", load_shape="UNI", w1_kn_m=-w_frame_b_kn_m, w2_kn_m=-w_frame_b_kn_m, source="test"
            )
        )
    total_w = max(1.0, (w_frame_a_kn_m + w_frame_b_kn_m) * span_x)

    return ProjectState(
        project_info=ProjectInfo(
            project_id="NON-DIA-MASS",
            project_name="Non-Diaphragm Tributary Seismic Test",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=24.0),
        ),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="ROOF", elevation_m=height_m)],
        columns=[],
        structural_model=StructuralModelState(nodes=nodes, members=members, slab_panels=[]),
        member_sizing=MemberSizingState(
            material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, density_kn_m3=density_kn_m3),
            sections=[
                SectionDefinition(section_id="CA", label="CA", category="column", width_mm=500.0, depth_mm=500.0),
                SectionDefinition(section_id="CB", label="CB", category="column", width_mm=300.0, depth_mm=300.0),
                SectionDefinition(section_id="B1", label="B1", category="primary_beam", width_mm=300.0, depth_mm=500.0),
            ],
            member_assignments=[
                MemberPropertyAssignment(member_id=1, section_id="CA"),
                MemberPropertyAssignment(member_id=2, section_id="CA"),
                MemberPropertyAssignment(member_id=3, section_id="CB"),
                MemberPropertyAssignment(member_id=4, section_id="CB"),
                MemberPropertyAssignment(member_id=5, section_id="B1"),
                MemberPropertyAssignment(member_id=6, section_id="B1"),
            ],
            options=SizingOptions(include_cracked_modifiers=False),
        ),
        load_generation=LoadGenerationState(
            generated_at="2026-01-01T00:00:00Z",
            beam_loads=beam_loads,
            seismic_summary=SeismicSummary(
                v_design_x_kn=v_x_kn,
                v_design_z_kn=0.0,
                stories=[
                    StorySeismicResult(
                        floor_level="ROOF",
                        elevation_m=height_m,
                        weight_kn=total_w,
                        fx_kn=v_x_kn,
                        fz_kn=0.0,
                        cumulative_shear_x_kn=v_x_kn,
                        cumulative_shear_z_kn=0.0,
                    )
                ],
            ),
            combinations=[LoadCombinationDef(combo_id=1, name="1.0 EX+", design_basis="LRFD", factors={"EX+": 1.0})],
        ),
    )


def test_non_diaphragm_floor_distributes_lateral_force_by_tributary_weight() -> None:
    """Heavier non-diaphragm frame receives proportionally higher lateral force and total base shear matches V_x."""
    p = _build_two_frame_non_diaphragm_project(w_frame_a_kn_m=40.0, w_frame_b_kn_m=10.0, v_x_kn=100.0)
    res = solve_frame_dsm(p)

    # Frame A carries 80% of ROOF weight (stiffer 500x500 cols), Frame B carries 20% (softer 300x300 cols).
    # With NSCP Sec. 208.5.6 M_ta = ax_x * 0.05 * 6.0 * 100 over 4 nodes at z in {0, 6}:
    # couple per frame = ax_x * 5.0 kN, while translational share = 80.0 kN vs 20.0 kN.
    ax_x = res.torsional_ax_by_floor["ROOF"]["ax_x"]
    couple_kn = ax_x * 5.0
    v_frame_a = res.column_envelopes[1].vu_max_kn + res.column_envelopes[2].vu_max_kn
    v_frame_b = res.column_envelopes[3].vu_max_kn + res.column_envelopes[4].vu_max_kn

    assert v_frame_a > v_frame_b * 2.5
    assert math.isclose(v_frame_a, 80.0 + couple_kn, rel_tol=5e-3)
    assert math.isclose(v_frame_b, 20.0 + couple_kn, rel_tol=5e-3)
    assert math.isclose((v_frame_a - couple_kn) + (v_frame_b - couple_kn), 100.0, rel_tol=1e-4)


def test_non_diaphragm_floor_zero_dl_falls_back_to_uniform_distribution() -> None:
    """When nodal DL weights on a non-diaphragm floor are <= 1e-6 kN, solver falls back cleanly to uniform 1/N."""
    p = _build_two_frame_non_diaphragm_project(w_frame_a_kn_m=0.0, w_frame_b_kn_m=0.0, v_x_kn=100.0)
    res = solve_frame_dsm(p)

    ax_x = res.torsional_ax_by_floor["ROOF"]["ax_x"]
    couple_kn = ax_x * 5.0
    v_frame_a = res.column_envelopes[1].vu_max_kn + res.column_envelopes[2].vu_max_kn
    v_frame_b = res.column_envelopes[3].vu_max_kn + res.column_envelopes[4].vu_max_kn

    # Uniform 50/50 split with dual-sign +-couple_kn torsional amplification (+couple_kn governs both envelopes)
    assert math.isclose(v_frame_a, 50.0 + couple_kn, rel_tol=5e-3)
    assert math.isclose(v_frame_b, 50.0 + couple_kn, rel_tol=5e-3)
    assert math.isclose((v_frame_a - couple_kn) + (v_frame_b - couple_kn), 100.0, rel_tol=1e-4)
