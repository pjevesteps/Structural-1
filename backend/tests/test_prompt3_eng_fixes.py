"""Focused regression tests for Prompt 3 fixes (ENG-09, ENG-03, ENG-10, ENG-11, ENG-12)."""

from __future__ import annotations

import math
from pathlib import Path
import re
import sys

import cv2
import ezdxf
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app.design.rc_design import (
    _is_seismic_combo_name,
    design_beams,
    design_columns,
    run_analysis_and_design,
)
from backend.app.design.solver import AnalysisResults, BeamForceEnvelope, ColumnForceEnvelope
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.models import (
    AnalyticalMember,
    AnalyticalNode,
    BeamDistributedLoad,
    BomCostParameters,
    ChbWallLine,
    Column,
    DesignParameters,
    GridLine,
    Grids,
    Level,
    MaterialProperties,
    MemberPropertyAssignment,
    MemberSizingState,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
    SectionDefinition,
    SlabDesignSchedule,
    StructuralModelState,
)
from backend.app.pdf_importer.cad_importer import (
    _detect_unit_and_scale_with_warning,
    _parse_dxf_document,
)
from backend.app.pdf_importer.detector import _load_deskewed_page_image
from backend.app.pdf_importer.inspector import (
    deskew_image_array,
    estimate_raster_skew_deg_from_array,
)
from backend.app.reports.bom_engine import compute_bom_summary
from backend.app.sizing.engine import auto_size_members
from backend.app.verification.engine import (
    MIN_REQUIRED_BENCHMARKS,
    evaluate_release_gate,
    run_verification_suite,
)


def _pi(pid: str, name: str) -> ProjectInfo:
    return ProjectInfo(
        project_id=pid,
        project_name=name,
        materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=24.0),
    )


def test_eng09_smrf_detailing_and_vc_zero_gated_by_seismic_zone() -> None:
    """ENG-09: Zone 2 uses IMRF spacing and retains concrete Vc, whereas Zone 4 enforces SMRF & Vc=0."""
    na = AnalyticalNode(node_id=1, x_m=0.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
    nb = AnalyticalNode(node_id=2, x_m=0.0, y_m=3.5, z_m=0.0, floor_level="2F")
    nc = AnalyticalNode(node_id=3, x_m=5.0, y_m=3.5, z_m=0.0, floor_level="2F")
    nd = AnalyticalNode(node_id=4, x_m=5.0, y_m=0.0, z_m=0.0, floor_level="BASE", is_support=True, support_type="FIXED")
    members = [
        AnalyticalMember(member_id=1, member_type="column", start_node=1, end_node=2, floor_level="2F", length_m=3.5),
        AnalyticalMember(member_id=2, member_type="column", start_node=4, end_node=3, floor_level="2F", length_m=3.5),
        AnalyticalMember(member_id=3, member_type="primary_beam", start_node=2, end_node=3, floor_level="2F", length_m=5.0),
    ]

    def _make_zone_proj(zone: int) -> ProjectState:
        p = ProjectState(
            project_info=_pi(f"Z{zone}-SMRF", f"Zone {zone}"),
            levels=[Level(id="BASE", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
            columns=[],
            structural_model=StructuralModelState(nodes=[na, nb, nc, nd], members=members),
            member_sizing=MemberSizingState(
                material=MaterialProperties(fc_mpa=28.0, fy_main_mpa=415.0, fy_tie_mpa=275.0),
                sections=[
                    SectionDefinition(section_id="C1", label="450x450", category="column", width_mm=450.0, depth_mm=450.0),
                    SectionDefinition(section_id="B1", label="300x500", category="primary_beam", width_mm=300.0, depth_mm=500.0),
                ],
                member_assignments=[
                    MemberPropertyAssignment(member_id=1, section_id="C1"),
                    MemberPropertyAssignment(member_id=2, section_id="C1"),
                    MemberPropertyAssignment(member_id=3, section_id="B1"),
                ],
            ),
        )
        p.load_generation.seismic.zone = zone
        return p

    dp = DesignParameters()
    res = AnalysisResults(
        seismic_displacements_mm={},
        support_reactions=[],
        beam_envelopes={
            3: BeamForceEnvelope(
                member_id=3,
                mu_neg_start_knm=120.0,
                mu_pos_mid_knm=80.0,
                mu_neg_end_knm=120.0,
                vu_max_kn=135.0,
                governing_combo="1.32 DL + 1.0 EX+ + 0.5 LL",
            )
        },
        column_envelopes={
            1: ColumnForceEnvelope(
                member_id=1,
                pu_max_kn=180.0,  # Low axial < 0.05 * Ag * f'c = 283.5 kN
                pu_min_kn=90.0,
                mux_max_knm=95.0,
                muy_max_knm=20.0,
                vu_max_kn=110.0,
                governing_combo="1.32 DL + 1.0 EX+ + 0.5 LL",
            ),
            2: ColumnForceEnvelope(
                member_id=2,
                pu_max_kn=180.0,
                pu_min_kn=90.0,
                mux_max_knm=95.0,
                muy_max_knm=20.0,
                vu_max_kn=110.0,
                governing_combo="1.32 DL + 1.0 EX+ + 0.5 LL",
            ),
        },
    )

    p4 = _make_zone_proj(4)
    p2 = _make_zone_proj(2)
    b4 = design_beams(p4, res, dp)[0]
    b2 = design_beams(p2, res, dp)[0]
    c4 = design_columns(p4, res, dp)[0]
    c2 = design_columns(p2, res, dp)[0]

    # Zone 4 applies Vc = 0 on seismic beam/low-axial column shear -> higher shear_dcr & tighter spacing than Zone 2
    assert any("Vc = 0" in n for n in b4.notes)
    assert not any("Vc = 0" in n for n in b2.notes)
    assert b4.shear_dcr > b2.shear_dcr

    assert any("Vc = 0" in n for n in c4.notes)
    assert not any("Vc = 0" in n for n in c2.notes)
    assert c4.shear_dcr > c2.shear_dcr
    assert "200" in b2.stirrups_midspan or "225" in b2.stirrups_midspan or "150" in b2.stirrups_support

    # Full run_analysis_and_design skips evaluate_smrf_joints on Zone 2 and evaluates on Zone 4
    def _portal(zone: int) -> ProjectState:
        proj = ProjectState(
            project_info=_pi(f"Z{zone}-FULL", f"Zone {zone} Full"),
            levels=[Level(id="BASE", elevation_m=0.0), Level(id="ROOF", elevation_m=3.5)],
            grids=Grids(
                x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=5.0)],
                y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=5.0)],
            ),
            columns=[
                Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=400.0, depth_mm=400.0),
                Column(id="C2", grid="B-1", x_m=5.0, y_m=0.0, width_mm=400.0, depth_mm=400.0),
                Column(id="C3", grid="A-2", x_m=0.0, y_m=5.0, width_mm=400.0, depth_mm=400.0),
                Column(id="C4", grid="B-2", x_m=5.0, y_m=5.0, width_mm=400.0, depth_mm=400.0),
            ],
        )
        proj.structural_model = generate_structural_model(proj)
        proj.member_sizing = auto_size_members(proj)
        proj.load_generation.seismic.zone = zone
        proj.load_generation = generate_loads(proj)
        return proj

    ad_z2, _ = run_analysis_and_design(_portal(2))
    ad_z4, _ = run_analysis_and_design(_portal(4))
    assert ad_z2.smrf_joint_checks == []
    assert len(ad_z4.smrf_joint_checks) >= 4


def test_eng03_bom_wires_slab_designs_and_chb_walls() -> None:
    """ENG-03: BOM honors ad.slab_designs thickness/bars and project.chb_walls heights & opening deductions."""
    p = ProjectState(
        project_info=_pi("ENG03-BOM", "BOM Slab CHB"),
        levels=[Level(id="1F", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=5.0)],
        ),
        columns=[
            Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=350.0, depth_mm=350.0),
            Column(id="C2", grid="B-1", x_m=6.0, y_m=0.0, width_mm=350.0, depth_mm=350.0),
            Column(id="C3", grid="A-2", x_m=0.0, y_m=5.0, width_mm=350.0, depth_mm=350.0),
            Column(id="C4", grid="B-2", x_m=6.0, y_m=5.0, width_mm=350.0, depth_mm=350.0),
        ],
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.load_generation = generate_loads(p)
    p.analysis_design, _ = run_analysis_and_design(p)

    # Clear slab panel and substitute explicit SlabDesignSchedule + ChbWallLine
    pid = p.analysis_design.slab_designs[0].panel_id
    p.analysis_design.slab_designs = [
        SlabDesignSchedule(
            panel_id=pid,
            floor_level="2F",
            lx_m=5.0,
            ly_m=6.0,
            thickness_mm=150.0,
            short_span_cont_neg="12mm @ 125mm o.c.",
            short_span_disc_neg="12mm @ 150mm o.c.",
            short_span_pos="12mm @ 125mm o.c.",
            long_span_neg="12mm @ 150mm o.c.",
            long_span_pos="12mm @ 150mm o.c.",
            status="PASS",
        )
    ]
    p.chb_walls = [
        ChbWallLine(
            wall_id="W1",
            floor_level="2F",
            start_m=[0.0, 0.0],
            end_m=[6.0, 0.0],
            thickness_mm=150,
            height_m=2.8,
            opening_deduction_ratio=0.0,
        )
    ]
    bom_no_open = compute_bom_summary(p, BomCostParameters(include_chb_masonry=True))

    # Adding 25% opening deduction reduces explicit wall area cleanly without double-counting beam_loads
    p.chb_walls[0].opening_deduction_ratio = 0.25
    # Also thicken scheduled slab to 200mm -> increases RC Slabs net_volume_m3
    p.analysis_design.slab_designs[0].thickness_mm = 200.0
    bom_with_open = compute_bom_summary(p, BomCostParameters(include_chb_masonry=True))

    assert bom_no_open.total_chb_area_m2 == pytest.approx(6.0 * 2.8, abs=0.02)
    assert bom_with_open.total_chb_area_m2 == pytest.approx(6.0 * 2.8 * 0.75, abs=0.02)
    slabs_1 = next(r for r in bom_no_open.concrete_rows if r.element_group == "RC Slabs")
    slabs_2 = next(r for r in bom_with_open.concrete_rows if r.element_group == "RC Slabs")
    assert slabs_2.net_volume_m3 > slabs_1.net_volume_m3
    assert any(r.diameter_mm == 12 and r.net_length_m > 0.0 for r in bom_with_open.rebar_rows)


def test_eng10_opencv_deskew_aligns_image_and_avoids_double_rotation(tmp_path: Path) -> None:
    """ENG-10: cv2.warpAffine deskews tilted scans cleanly on OpenCV 5.1 and skips double rotation."""
    canvas = np.full((600, 600), 255, dtype=np.uint8)
    for y in range(100, 501, 50):
        cv2.line(canvas, (80, y), (520, y), 0, 2)
    rot_m = cv2.getRotationMatrix2D((300.0, 300.0), -2.5, 1.0)
    tilted = cv2.warpAffine(canvas, rot_m, (600, 600), borderMode=cv2.BORDER_CONSTANT, borderValue=255)

    est = estimate_raster_skew_deg_from_array(tilted)
    assert est == pytest.approx(2.5, abs=0.35)

    deskewed = deskew_image_array(tilted, est)
    residual = estimate_raster_skew_deg_from_array(deskewed)
    assert abs(residual) <= 0.25

    # Writing already-deskewed PNG to disk and loading with skew_deg=est must not re-tilt it
    png_path = tmp_path / "deskewed.png"
    cv2.imwrite(str(png_path), deskewed)
    loaded = _load_deskewed_page_image(png_path, est, grayscale=True)
    assert loaded is not None
    assert abs(estimate_raster_skew_deg_from_array(loaded)) <= 0.25


def test_eng11_dxf_unitless_warning_and_lwpolyline_bulge_tessellation() -> None:
    """ENG-11: Ambiguous unitless 120<ext<=1000 DXFs default to 'm' with warning and LWPOLYLINE bulges tessellate."""
    doc = ezdxf.new("R2010")
    doc.header["$INSUNITS"] = 0
    msp = doc.modelspace()
    msp.add_line((0.0, 0.0), (350.0, 0.0))
    msp.add_lwpolyline(
        [(0.0, 0.0, 0.0, 0.0, 0.5), (10.0, 0.0, 0.0, 0.0, 0.0), (10.0, 5.0, 0.0, 0.0, 0.0)],
        close=True,
    )

    unit, scale, warning = _detect_unit_and_scale_with_warning(doc)
    assert unit == "m"
    assert scale == 1.0
    assert warning is not None and "ambiguous extent" in warning

    _, _, polys_m, _, _, _ = _parse_dxf_document(doc, scale)
    assert len(polys_m) == 1
    pts = polys_m[0]["pts"]
    assert len(pts) >= 5  # circular arc tessellated into multiple points, not collapsed to 3
    # Midpoint of CCW arc from (0,0) to (10,0) with bulge=+0.5 sits at (5.0, -2.5)
    assert min(y for _, y in pts) == pytest.approx(-2.5, abs=0.15)


def test_eng12_hardened_release_gate_and_report_metadata() -> None:
    """ENG-12: Release gate enforces all 18 checks including VV-16..VV-18, and benchmark report tracks 09f4761."""
    suite = run_verification_suite(persist=False)
    assert suite["total_count"] == MIN_REQUIRED_BENCHMARKS == 18
    assert suite["passed_count"] == 18
    assert suite["release_gate"] == "VERIFIED_RELEASE"
    ids = {b["benchmark_id"] for b in suite["benchmarks"]}
    assert {"VV-16", "VV-17", "VV-18"}.issubset(ids)

    gate_blocked, reason = evaluate_release_gate(
        18,
        18,
        0,
        benchmarks=[b for b in suite["benchmarks"] if b["benchmark_id"] != "VV-18"],
    )
    assert gate_blocked == "UNVERIFIED_BUILD"
    assert "VV-18" in reason

    report_head = (ROOT / "benchmarks" / "benchmark_100_report.md").read_text(encoding="utf-8")[:400]
    assert re.search(r"Git Commit:\*\*\s*`[0-9a-f]{7,}`", report_head)


def test_eng17_seismic_combo_name_regex() -> None:
    """ENG-17: _is_seismic_combo_name matches EX/EZ combo tokens while ignoring words like EXTERIOR/FLEXURE."""
    assert _is_seismic_combo_name("1.2 DL + 1.0 EX+") is True
    assert _is_seismic_combo_name("0.9 DL - 1.0 EZ-") is True
    assert _is_seismic_combo_name("1.2 DL + 1.0 EX + 0.3 EZ") is True
    assert _is_seismic_combo_name("1.2 DL + 1.0 EZ") is True

    assert _is_seismic_combo_name("EXTERIOR BEAM") is False
    assert _is_seismic_combo_name("FLEXURE CHECK") is False
    assert _is_seismic_combo_name("1.4 DL") is False
    assert _is_seismic_combo_name("") is False
    assert _is_seismic_combo_name(None) is False


def test_eng18_bom_preserves_manual_wall_load_on_same_floor_as_chb_wall() -> None:
    """ENG-18: Explicit chb_walls suppress legacy auto CHB loads without dropping unrelated manual wall loads."""
    p = ProjectState(
        project_info=_pi("ENG18-BOM", "BOM Manual Wall Dedup"),
        levels=[Level(id="1F", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=5.0)],
        ),
        columns=[
            Column(id="C1", grid="A-1", x_m=0.0, y_m=0.0, width_mm=350.0, depth_mm=350.0),
            Column(id="C2", grid="B-1", x_m=6.0, y_m=0.0, width_mm=350.0, depth_mm=350.0),
            Column(id="C3", grid="A-2", x_m=0.0, y_m=5.0, width_mm=350.0, depth_mm=350.0),
            Column(id="C4", grid="B-2", x_m=6.0, y_m=5.0, width_mm=350.0, depth_mm=350.0),
        ],
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.load_generation = generate_loads(p)
    p.analysis_design, _ = run_analysis_and_design(p)

    beams_2f = [
        m
        for m in p.structural_model.members
        if m.floor_level == "2F" and m.member_type in ("primary_beam", "edge_beam")
    ]
    assert len(beams_2f) >= 3
    beam_explicit, beam_manual, beam_legacy = beams_2f[0], beams_2f[1], beams_2f[2]

    p.chb_walls = [
        ChbWallLine(
            wall_id="W1",
            floor_level="2F",
            start_m=[0.0, 0.0],
            end_m=[float(beam_explicit.length_m), 0.0],
            thickness_mm=150,
            height_m=2.8,
            opening_deduction_ratio=0.0,
        )
    ]
    p.load_generation.beam_loads = [
        BeamDistributedLoad(
            member_id=beam_explicit.member_id,
            load_case="DL",
            load_shape="UNI",
            w1_kn_m=-8.0,
            source="chb_wall_150mm:W1",
        ),
        BeamDistributedLoad(
            member_id=beam_explicit.member_id,
            load_case="DL",
            load_shape="UNI",
            w1_kn_m=-5.0,
            source="manual_wall",
        ),
        BeamDistributedLoad(
            member_id=beam_manual.member_id,
            load_case="DL",
            load_shape="UNI",
            w1_kn_m=-6.0,
            source="manual_wall",
        ),
        BeamDistributedLoad(
            member_id=beam_legacy.member_id,
            load_case="DL",
            load_shape="UNI",
            w1_kn_m=-7.0,
            source="ext_chb_wall",
        ),
    ]

    bom = compute_bom_summary(p, BomCostParameters(include_chb_masonry=True))
    expected_area = (beam_explicit.length_m * 2.8) + (beam_manual.length_m * 3.5)
    assert bom.total_chb_area_m2 == pytest.approx(expected_area, abs=0.05)

