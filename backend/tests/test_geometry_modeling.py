"""
Focused unit tests for opt-in automatic upper-floor cantilever, edge beam, and
secondary beam generation plus hybrid end-release guardrails (DSM + STAAD export).
"""
from __future__ import annotations

from pathlib import Path
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.design.solver import solve_frame_dsm
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.models import (
    BeamDistributedLoad,
    Column,
    GeometryGenerationOptions,
    Level,
    LoadCombinationDef,
    ManualBeamOverride,
    ProjectInfo,
    ProjectState,
    SizingOptions,
    SlabPanel,
    StrapFootingDesign,
)
from backend.app.pdf_importer.staad_importer import build_exact_staad_bundle, parse_staad_std
from backend.app.sizing.engine import auto_size_members
from backend.app.staad import build_staad_text


def _make_base_portal(
    pid: str = "GEO-MOD",
    span_x: float = 6.0,
    span_z: float = 5.0,
    height_m: float = 3.6,
) -> ProjectState:
    return ProjectState(
        project_info=ProjectInfo(
            project_id=pid,
            project_name="Geometry Modeling Test Frame",
            location="Manila",
            design_code="NSCP 2015",
            materials={
                "fc_mpa": 28.0,
                "fy_mpa": 415.0,
                "concrete_density_kn_m3": 23.54,
            },
        ),
        levels=[
            Level(id="GF", elevation_m=0.0),
            Level(id="2F", elevation_m=height_m),
        ],
        columns=[
            Column(id="C1", grid="A-1", floor_level="ALL", x_m=0.0, y_m=0.0, width_mm=400.0, depth_mm=400.0),
            Column(id="C2", grid="B-1", floor_level="ALL", x_m=span_x, y_m=0.0, width_mm=400.0, depth_mm=400.0),
            Column(id="C3", grid="A-2", floor_level="ALL", x_m=0.0, y_m=span_z, width_mm=400.0, depth_mm=400.0),
            Column(id="C4", grid="B-2", floor_level="ALL", x_m=span_x, y_m=span_z, width_mm=400.0, depth_mm=400.0),
        ],
    )


def test_01_drawn_cantilever_and_auto_edge_beam():
    """Drawn cantilevers (even reversed tip->column) re-orient column->tip and auto-connect edge_beam."""
    proj = _make_base_portal("MOD-01")
    # Draw two cantilevers on 2F (y=3.6) beyond x=6.0 -> x=7.5:
    # intentionally draw the second one in reverse (tip -> column) to verify orientation fix
    proj.structural_model.manual_beams = [
        ManualBeamOverride(
            override_id="cant-1",
            floor_level="2F",
            start_xyz_m=[6.0, 3.6, 0.0],
            end_xyz_m=[7.5, 3.6, 0.0],
            member_type="primary_beam",
            grid_ref="CANT-1",
        ),
        ManualBeamOverride(
            override_id="cant-2-rev",
            floor_level="2F",
            start_xyz_m=[7.5, 3.6, 5.0],
            end_xyz_m=[6.0, 3.6, 5.0],
            member_type="primary_beam",
            grid_ref="CANT-2",
        ),
    ]
    opts = GeometryGenerationOptions(
        auto_detect_cantilevers=True,
        auto_connect_edge_beams=True,
    )
    sm = generate_structural_model(proj, opts)
    node_by_id = {n.node_id: n for n in sm.nodes}

    cants = [m for m in sm.members if m.member_type == "cantilever_beam"]
    edges = [m for m in sm.members if m.member_type == "edge_beam"]
    assert len(cants) == 2
    assert len(edges) == 1
    assert edges[0].auto_generated is True
    assert edges[0].length_m == pytest.approx(5.0, abs=1e-3)

    # Every cantilever must start at column (x=6.0) and end at tip (x=7.5)
    for cm in cants:
        assert node_by_id[cm.start_node].x_m == pytest.approx(6.0, abs=1e-3)
        assert node_by_id[cm.end_node].x_m == pytest.approx(7.5, abs=1e-3)

    # Idempotency check
    proj.structural_model = sm
    sm2 = generate_structural_model(proj, opts)
    assert len(sm2.members) == len(sm.members)
    assert len([m for m in sm2.members if m.member_type == "edge_beam"]) == 1


def test_02_slab_overhang_auto_projected_cantilever_and_edge_beam():
    """Architectural/slab footprint overhanging columns by > 0.25 m projects cantilevers + edge beam."""
    # Case A: <= 0.25 m overhang must NOT project cantilevers
    proj_small = _make_base_portal("MOD-02A")
    proj_small.structural_model.slab_panels = [
        SlabPanel(
            panel_id="FP-SMALL",
            floor_level="2F",
            polygon_m=[[0.0, 0.0], [6.25, 0.0], [6.25, 5.0], [0.0, 5.0]],
            lx_m=6.25,
            ly_m=5.0,
            gross_area_sqm=31.25,
            opening_deduction_sqm=0.0,
            net_area_sqm=31.25,
            slab_action="two_way",
        )
    ]
    opts = GeometryGenerationOptions(
        auto_detect_cantilevers=True,
        auto_connect_edge_beams=True,
    )
    sm_small = generate_structural_model(proj_small, opts)
    assert not any(m.member_type == "cantilever_beam" for m in sm_small.members)

    # Case B: 1.50 m overhang past +X column line -> 2 cantilevers + 1 edge beam (auto_generated=True)
    proj = _make_base_portal("MOD-02B")
    proj.structural_model.slab_panels = [
        SlabPanel(
            panel_id="FP-OVER",
            floor_level="2F",
            polygon_m=[[0.0, 0.0], [7.5, 0.0], [7.5, 5.0], [0.0, 5.0]],
            lx_m=7.5,
            ly_m=5.0,
            gross_area_sqm=37.5,
            opening_deduction_sqm=0.0,
            net_area_sqm=37.5,
            slab_action="two_way",
        )
    ]
    sm = generate_structural_model(proj, opts)
    node_by_id = {n.node_id: n for n in sm.nodes}
    cants = [m for m in sm.members if m.member_type == "cantilever_beam"]
    edges = [m for m in sm.members if m.member_type == "edge_beam"]
    assert len(cants) == 2
    assert len(edges) == 1
    assert all(m.auto_generated for m in cants)
    assert edges[0].auto_generated is True
    for cm in cants:
        assert cm.length_m == pytest.approx(1.5, abs=1e-3)
        assert node_by_id[cm.end_node].x_m == pytest.approx(7.5, abs=1e-3)
    # Overhang strip + main bay should both be detected as slab panels
    assert len(sm.slab_panels) == 2


def test_03_drawn_secondary_beam_and_parent_girder_t_junction_split():
    """Drawn beam-to-beam line classifies as secondary_beam and splits both parent girders."""
    proj = _make_base_portal("MOD-03", span_x=3.8, span_z=3.6)
    proj.structural_model.manual_beams = [
        ManualBeamOverride(
            override_id="drawn-sb",
            floor_level="2F",
            start_xyz_m=[1.9, 3.6, 0.0],
            end_xyz_m=[1.9, 3.6, 3.6],
            member_type="primary_beam",
            grid_ref="SB-MAN",
        )
    ]
    opts = GeometryGenerationOptions(
        auto_insert_secondary_beams=True,
        max_slab_panel_span_m=4.0,
    )
    sm = generate_structural_model(proj, opts)
    sec_beams = [m for m in sm.members if m.member_type == "secondary_beam"]
    prim_2f = [m for m in sm.members if m.floor_level == "2F" and m.member_type == "primary_beam"]
    assert len(sec_beams) == 1
    assert sec_beams[0].auto_generated is False
    assert sec_beams[0].length_m == pytest.approx(3.6, abs=1e-3)
    # 2 original X girders split into 4 segments + 2 Z girders = 6 primary_beam segments on 2F
    assert len(prim_2f) == 6
    # Slab panels split into two 1.9 m x 3.6 m panels
    assert len(sm.slab_panels) == 2
    assert all(sp.lx_m == pytest.approx(1.9, abs=1e-3) for sp in sm.slab_panels)


def test_04_auto_inserted_secondary_beam_on_6x5_panel():
    """6.0 m x 5.0 m panel with max_slab_panel_span_m=4.0 inserts 1 secondary_beam and recomputes panels."""
    proj = _make_base_portal("MOD-04", span_x=6.0, span_z=5.0)
    opts = GeometryGenerationOptions(
        auto_insert_secondary_beams=True,
        max_slab_panel_span_m=4.0,
    )
    sm = generate_structural_model(proj, opts)
    node_by_id = {n.node_id: n for n in sm.nodes}
    sec_beams = [m for m in sm.members if m.member_type == "secondary_beam"]
    prim_2f = [m for m in sm.members if m.floor_level == "2F" and m.member_type == "primary_beam"]

    assert len(sec_beams) == 1
    sb = sec_beams[0]
    assert sb.auto_generated is True
    assert sb.length_m == pytest.approx(5.0, abs=1e-3)  # spans shorter 5.0 m direction at x = 3.0 m
    assert node_by_id[sb.start_node].x_m == pytest.approx(3.0, abs=1e-3)
    assert node_by_id[sb.end_node].x_m == pytest.approx(3.0, abs=1e-3)
    assert len(prim_2f) == 6
    assert len(sm.slab_panels) == 2
    assert all(sp.lx_m == pytest.approx(3.0, abs=1e-3) and sp.ly_m == pytest.approx(5.0, abs=1e-3) for sp in sm.slab_panels)

    # Idempotency check
    proj.structural_model = sm
    sm2 = generate_structural_model(proj, opts)
    assert len([m for m in sm2.members if m.member_type == "secondary_beam"]) == 1
    assert len(sm2.slab_panels) == 2


def test_05_hybrid_dsm_secondary_beam_and_cantilever_exact_moments():
    """
    Verify hybrid release guardrails in DSM solver:
      - Released secondary_beam has near-zero end moments and M+ = w L^2 / 8 within 1%.
      - Cantilever beam retains fixed root (never released) with M_root = w L^2 / 2 + P L within 1%.
      - all_rigid mode keeps secondary_beam ends un-released.
    """
    proj = _make_base_portal("MOD-05", span_x=6.0, span_z=5.0)
    proj.structural_model.slab_panels = [
        SlabPanel(
            panel_id="FP-EXT",
            floor_level="2F",
            polygon_m=[[0.0, 0.0], [7.5, 0.0], [7.5, 5.0], [0.0, 5.0]],
            lx_m=7.5,
            ly_m=5.0,
            gross_area_sqm=37.5,
            opening_deduction_sqm=0.0,
            net_area_sqm=37.5,
            slab_action="two_way",
        )
    ]
    opts_hybrid = GeometryGenerationOptions(
        auto_detect_cantilevers=True,
        auto_connect_edge_beams=True,
        auto_insert_secondary_beams=True,
        max_slab_panel_span_m=4.0,
        end_release_mode="hybrid",
    )
    proj.structural_model = generate_structural_model(proj, opts_hybrid)
    proj.member_sizing = auto_size_members(
        proj,
        options=SizingOptions(seismic_smrf_zone4=True, include_cracked_modifiers=True, pin_secondary_beams=True),
    )

    asgn_by_mid = {a.member_id: a for a in proj.member_sizing.member_assignments}
    sec_by_id = {s.section_id: s for s in proj.member_sizing.sections}
    sb = next(m for m in proj.structural_model.members if m.member_type == "secondary_beam")
    cants = [m for m in proj.structural_model.members if m.member_type == "cantilever_beam"]
    edge = next(m for m in proj.structural_model.members if m.member_type == "edge_beam")
    prims = [m for m in proj.structural_model.members if m.member_type == "primary_beam"]

    # Hybrid guardrail assertions on Sizing assignments
    assert asgn_by_mid[sb.member_id].release_start_moment is True
    assert asgn_by_mid[sb.member_id].release_end_moment is True
    for cm in cants:
        assert asgn_by_mid[cm.member_id].release_start_moment is False
        assert asgn_by_mid[cm.member_id].release_end_moment is False
    assert asgn_by_mid[edge.member_id].release_start_moment is False
    assert asgn_by_mid[edge.member_id].release_end_moment is False
    for pm in prims:
        assert asgn_by_mid[pm.member_id].release_start_moment is False
        assert asgn_by_mid[pm.member_id].release_end_moment is False

    # Pure 1.0 DL load case to verify exact textbook beam & cantilever moments
    density = proj.member_sizing.material.density_kn_m3

    def _sw(mid: int) -> float:
        s = sec_by_id[asgn_by_mid[mid].section_id]
        return density * (s.width_mm / 1000.0) * (s.depth_mm / 1000.0)

    w_sb_ext = 15.0
    w_cant_ext = 10.0
    w_edge_ext = 12.0
    proj.load_generation.beam_loads = [
        BeamDistributedLoad(
            member_id=sb.member_id, load_case="DL", load_shape="UNI", w1_kn_m=-w_sb_ext, source="test"
        ),
        BeamDistributedLoad(
            member_id=edge.member_id, load_case="DL", load_shape="UNI", w1_kn_m=-w_edge_ext, source="test"
        ),
    ] + [
        BeamDistributedLoad(
            member_id=cm.member_id, load_case="DL", load_shape="UNI", w1_kn_m=-w_cant_ext, source="test"
        )
        for cm in cants
    ]
    proj.load_generation.generated_at = "2026-12-04T00:00:00+00:00"
    proj.load_generation.combinations = [
        LoadCombinationDef(combo_id=101, name="1.0 DL", design_basis="LRFD", factors={"DL": 1.0})
    ]

    dsm = solve_frame_dsm(proj)

    # Secondary beam: simply supported M+ = w * L^2 / 8, end moments = 0
    w_sb_tot = w_sb_ext + _sw(sb.member_id)
    expected_sb_mpos = w_sb_tot * (sb.length_m ** 2) / 8.0
    sb_env = dsm.beam_envelopes[sb.member_id]
    assert sb_env.mu_neg_start_knm < 1e-3
    assert sb_env.mu_neg_end_knm < 1e-3
    assert sb_env.mu_pos_mid_knm == pytest.approx(expected_sb_mpos, rel=0.01)

    # Cantilever root: M_root = w_c * L_c^2 / 2 + P_tip * L_c (P_tip = half symmetric edge beam total weight)
    w_edge_tot = w_edge_ext + _sw(edge.member_id)
    p_tip = 0.5 * w_edge_tot * edge.length_m
    for cm in cants:
        w_c_tot = w_cant_ext + _sw(cm.member_id)
        expected_root = 0.5 * w_c_tot * (cm.length_m ** 2) + p_tip * cm.length_m
        assert dsm.beam_envelopes[cm.member_id].mu_neg_start_knm == pytest.approx(expected_root, rel=0.01)

    # Verify all_rigid mode forces release flags to False
    proj_rigid = proj.model_copy(deep=True)
    proj_rigid.structural_model.options.end_release_mode = "all_rigid"
    sizing_rigid = auto_size_members(
        proj_rigid,
        options=SizingOptions(seismic_smrf_zone4=True, include_cracked_modifiers=True, pin_secondary_beams=True),
    )
    assert all((not a.release_start_moment and not a.release_end_moment) for a in sizing_rigid.member_assignments)


def test_06_staad_std_export_member_release_and_floor_diaphragm():
    """STAAD .std emits MEMBER RELEASE ONLY for released secondary_beams and preserves clean FLOOR DIAPHRAGM."""
    proj = _make_base_portal("MOD-06", span_x=6.0, span_z=5.0)
    proj.structural_model.slab_panels = [
        SlabPanel(
            panel_id="FP-EXT",
            floor_level="2F",
            polygon_m=[[0.0, 0.0], [7.5, 0.0], [7.5, 5.0], [0.0, 5.0]],
            lx_m=7.5,
            ly_m=5.0,
            gross_area_sqm=37.5,
            opening_deduction_sqm=0.0,
            net_area_sqm=37.5,
            slab_action="two_way",
        )
    ]
    opts = GeometryGenerationOptions(
        auto_detect_cantilevers=True,
        auto_connect_edge_beams=True,
        auto_insert_secondary_beams=True,
        max_slab_panel_span_m=4.0,
        end_release_mode="hybrid",
    )
    proj.structural_model = generate_structural_model(proj, opts)
    proj.member_sizing = auto_size_members(
        proj,
        options=SizingOptions(seismic_smrf_zone4=True, include_cracked_modifiers=True, pin_secondary_beams=True),
    )
    proj.load_generation = generate_loads(proj)

    std_text = build_staad_text(proj)
    assert "MEMBER RELEASE" in std_text
    rel_start = std_text.index("MEMBER RELEASE")
    rel_end = std_text.index("SUPPORTS")
    rel_block = std_text[rel_start:rel_end]

    sb = next(m for m in proj.structural_model.members if m.member_type == "secondary_beam")
    assert f"{sb.member_id} START MY MZ" in rel_block
    assert f"{sb.member_id} END MY MZ" in rel_block
    assert " MX" not in rel_block

    non_sec_ids = {m.member_id for m in proj.structural_model.members if m.member_type != "secondary_beam"}
    for line in rel_block.splitlines()[1:]:
        ids_on_line = {int(tok) for tok in line.split() if tok.isdigit()}
        assert ids_on_line.isdisjoint(non_sec_ids), f"Unexpected release on non-secondary member: {line}"

    assert "FLOOR DIAPHRAGM" in std_text
    assert "DIA 1 TYPE RIG HEI 3.600" in std_text


def test_07_support_level_tie_beams_default_false_enabled_true_and_explicit_strap():
    """
    Verify default-unchecked support-level tie/strap beam rule:
      - GeometryGenerationOptions().include_base_tie_beams defaults to False.
      - Default generation (footing_depth_m=0.0 and 1.5) creates 0 support-to-support beams,
        preserving strict ProjectState (extra='forbid') round-trip validation.
      - Opt-in include_base_tie_beams=True generates all 4 base tie beams as before.
      - Explicit StrapFootingDesign creates ONLY the strap tie beam connecting those supports
        even when include_base_tie_beams=False (with or without pedestal drop).
    """
    default_opts = GeometryGenerationOptions()
    assert default_opts.include_base_tie_beams is False

    # 1a. Default False with footing_depth_m=0.0
    proj_def = _make_base_portal("TIE-DEF-0")
    sm_def = generate_structural_model(proj_def)
    assert sm_def.options.include_base_tie_beams is False
    assert [m for m in sm_def.members if m.member_type == "tie_beam"] == []
    assert [m for m in sm_def.members if m.floor_level == "GF" and m.member_type != "column"] == []
    assert [m for m in sm_def.members if m.floor_level == "2F" and m.member_type == "primary_beam"]
    proj_def.structural_model = sm_def
    ProjectState.model_validate(proj_def.model_dump())

    # 1b. Default False with footing_depth_m=1.5 (pedestal drop)
    proj_ped = _make_base_portal("TIE-DEF-PED")
    sm_ped = generate_structural_model(proj_ped, GeometryGenerationOptions(footing_depth_m=1.5))
    sup_ids_ped = {n.node_id for n in sm_ped.nodes if n.is_support}
    assert len(sup_ids_ped) == 4
    assert [
        m
        for m in sm_ped.members
        if m.member_type != "column" and m.start_node in sup_ids_ped and m.end_node in sup_ids_ped
    ] == []
    assert [m for m in sm_ped.members if m.member_type == "tie_beam"] == []

    # 2. Enabled True -> generates 4 GF base tie beams as before
    proj_on = _make_base_portal("TIE-ON")
    sm_on = generate_structural_model(proj_on, GeometryGenerationOptions(include_base_tie_beams=True))
    ties_on = [m for m in sm_on.members if m.member_type == "tie_beam" and m.floor_level == "GF"]
    assert len(ties_on) == 4

    # 3a. Default False + explicit StrapFootingDesign at footing_depth_m=0.0
    proj_strap = _make_base_portal("TIE-STRAP-0")
    sm_init = generate_structural_model(proj_strap)
    sup_nodes_0 = sorted((n for n in sm_init.nodes if n.is_support), key=lambda n: (n.z_m, n.x_m))
    n_ext, n_int = sup_nodes_0[0], sup_nodes_0[1]
    proj_strap.analysis_design.strap_footing_designs = [
        StrapFootingDesign(
            strap_id="SF-1",
            exterior_node_id=n_ext.node_id,
            interior_node_id=n_int.node_id,
            eccentricity_m=0.6,
            ext_pad_b_m=1.4,
            ext_pad_l_m=1.8,
            int_pad_b_m=2.0,
            int_pad_l_m=2.0,
            strap_b_mm=350.0,
            strap_h_mm=600.0,
            strap_top_bars="4-20mm",
            strap_bot_bars="3-20mm",
            strap_stirrups="10mm @ 150mm o.c.",
            status="PASS",
        )
    ]
    proj_strap.structural_model = generate_structural_model(proj_strap, GeometryGenerationOptions())
    strap_ties = [m for m in proj_strap.structural_model.members if m.member_type == "tie_beam"]
    assert len(strap_ties) == 1
    assert strap_ties[0].grid_ref == "SF-1"
    assert strap_ties[0].manual_override is True
    assert {strap_ties[0].start_node, strap_ties[0].end_node} == {n_ext.node_id, n_int.node_id}

    # 3b. Re-generating with footing_depth_m=1.5 remaps the strap onto the new FTG_GF support nodes
    sm_strap_ped = generate_structural_model(proj_strap, GeometryGenerationOptions(footing_depth_m=1.5))
    ped_sup_nodes = sorted((n for n in sm_strap_ped.nodes if n.is_support), key=lambda n: (n.z_m, n.x_m))
    strap_ped_ties = [m for m in sm_strap_ped.members if m.member_type == "tie_beam"]
    assert len(strap_ped_ties) == 1
    assert {strap_ped_ties[0].start_node, strap_ped_ties[0].end_node} == {
        ped_sup_nodes[0].node_id,
        ped_sup_nodes[1].node_id,
    }


def test_08_staad_std_roundtrip_support_tie_beams_and_explicit_strap():
    """
    Verify .std export/import round-trip respects include_base_tie_beams default False,
    preserves True when enabled, and preserves only explicit strap-footing beams when False.
    """
    # 1. Default False (no strap) -> no support-to-support beams in .std or re-imported bundle
    proj_off = _make_base_portal("STD-TIE-OFF")
    proj_off.structural_model = generate_structural_model(proj_off)
    proj_off.member_sizing = auto_size_members(proj_off)
    std_off = build_staad_text(proj_off)
    assert "_TIE_BEAMS" not in std_off
    assert "_STRAP_BEAMS" not in std_off

    parsed_off = parse_staad_std(std_off)
    sup_off = set(parsed_off.supports.keys())
    assert len(sup_off) == 4
    sup_beams_off = [
        mid for mid, (n1, n2) in parsed_off.members.items() if n1 in sup_off and n2 in sup_off
    ]
    assert sup_beams_off == []
    bundle_off = build_exact_staad_bundle(parsed_off, "off.std")
    assert bundle_off["structural_model"].options.include_base_tie_beams is False
    assert [m for m in bundle_off["structural_model"].members if m.member_type == "tie_beam"] == []

    # 2. Enabled True -> 4 support tie beams in .std and round-trip preserves include_base_tie_beams=True
    proj_on = _make_base_portal("STD-TIE-ON")
    proj_on.structural_model = generate_structural_model(
        proj_on, GeometryGenerationOptions(include_base_tie_beams=True)
    )
    proj_on.member_sizing = auto_size_members(proj_on)
    std_on = build_staad_text(proj_on)
    assert "_TIE_BEAMS" in std_on

    parsed_on = parse_staad_std(std_on)
    sup_on = set(parsed_on.supports.keys())
    sup_beams_on = [
        mid for mid, (n1, n2) in parsed_on.members.items() if n1 in sup_on and n2 in sup_on
    ]
    assert len(sup_beams_on) == 4
    bundle_on = build_exact_staad_bundle(parsed_on, "on.std")
    assert bundle_on["structural_model"].options.include_base_tie_beams is True
    assert len([m for m in bundle_on["structural_model"].members if m.member_type == "tie_beam"]) == 4

    # 3. Default False + StrapFootingDesign added after geometry generation -> exported & re-imported cleanly
    proj_strap = _make_base_portal("STD-STRAP")
    proj_strap.structural_model = generate_structural_model(proj_strap)
    proj_strap.member_sizing = auto_size_members(proj_strap)
    sup_nodes = sorted((n for n in proj_strap.structural_model.nodes if n.is_support), key=lambda n: (n.z_m, n.x_m))
    n1, n2 = sup_nodes[0], sup_nodes[1]
    proj_strap.analysis_design.strap_footing_designs = [
        StrapFootingDesign(
            strap_id="SF-STD",
            exterior_node_id=n1.node_id,
            interior_node_id=n2.node_id,
            eccentricity_m=0.55,
            ext_pad_b_m=1.4,
            ext_pad_l_m=1.8,
            int_pad_b_m=2.0,
            int_pad_l_m=2.0,
            strap_b_mm=350.0,
            strap_h_mm=650.0,
            strap_top_bars="4-20mm",
            strap_bot_bars="3-20mm",
            strap_stirrups="10mm @ 150mm o.c.",
            status="PASS",
        )
    ]
    std_strap = build_staad_text(proj_strap)
    assert "_STRAP_BEAMS" in std_strap
    assert "_TIE_BEAMS" not in std_strap
    assert "PRIS YD 0.650 ZD 0.350" in std_strap

    parsed_strap = parse_staad_std(std_strap)
    sup_strap = set(parsed_strap.supports.keys())
    sup_incidences = [
        (mid, pair)
        for mid, (a, b) in parsed_strap.members.items()
        if a in sup_strap and b in sup_strap
        for pair in [(min(a, b), max(a, b))]
    ]
    assert len(sup_incidences) == 1
    assert sup_incidences[0][1] == (min(n1.node_id, n2.node_id), max(n1.node_id, n2.node_id))

    bundle_strap = build_exact_staad_bundle(parsed_strap, "strap.std")
    assert bundle_strap["structural_model"].options.include_base_tie_beams is False
    ties_rt = [m for m in bundle_strap["structural_model"].members if m.member_type == "tie_beam"]
    assert len(ties_rt) == 1
    assert {ties_rt[0].start_node, ties_rt[0].end_node} == {n1.node_id, n2.node_id}

    # 4. Explicit import suppression: include_base_tie_beams=False keeps only explicit_strap_pairs
    sup_pair_filter = {(min(n1.node_id, n2.node_id), max(n1.node_id, n2.node_id))}
    bundle_filtered = build_exact_staad_bundle(
        parsed_on,
        "filtered.std",
        include_base_tie_beams=False,
        explicit_strap_pairs=sup_pair_filter,
    )
    assert bundle_filtered["structural_model"].options.include_base_tie_beams is False
    ties_filtered = [m for m in bundle_filtered["structural_model"].members if m.member_type == "tie_beam"]
    assert len(ties_filtered) == 1
    assert (
        min(ties_filtered[0].start_node, ties_filtered[0].end_node),
        max(ties_filtered[0].start_node, ties_filtered[0].end_node),
    ) in sup_pair_filter
