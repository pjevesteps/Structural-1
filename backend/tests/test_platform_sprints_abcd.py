from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend.app import main as main_mod
from backend.app import storage as storage_mod
from backend.app.design.anl_parser import parse_staad_anl
from backend.app.design.foundation_suite import compute_net_bearing_kpa
from backend.app.design.retaining_wall import design_retaining_wall
from backend.app.design.secondary_elements import design_slabs
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import compute_wind_kz, resolve_seismic_base_elevation
from backend.app.models import (
    AnalyticalMember,
    BomCostParameters,
    AnalyticalNode,
    Column,
    CombinedFootingDesign,
    DesignParameters,
    GridLine,
    Grids,
    Level,
    MatFoundationDesign,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
    RetainingWallInput,
    SectionDefinition,
    SizingOptions,
    SlabPanel,
    SoilInvestigationParams,
)
from backend.app.reports.bom_engine import compute_bom_summary
from backend.app.security import sanitize_filename
from backend.app.sizing.engine import auto_size_members
from backend.app.sizing.validator import validate_member_sizing
from backend.app.verification.engine import (
    build_verification_pdf,
    get_git_commit_sha,
)


def _base_project(pid: str = "SPRINT-TEST") -> ProjectState:
    return ProjectState(
        project_info=ProjectInfo(
            project_id=pid,
            project_name="Sprint ABCD Test Frame",
            location="Baguio",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=[
            Level(id="1F", elevation_m=0.0),
            Level(id="2F", elevation_m=3.2),
        ],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=5.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=4.5)],
        ),
        columns=[
            Column(id=f"C-1F-{g}", grid=g, floor_level="1F", x_m=x, y_m=y, width_mm=350, depth_mm=350)
            for g, x, y in [("A-1", 0.0, 0.0), ("B-1", 5.0, 0.0), ("A-2", 0.0, 4.5), ("B-2", 5.0, 4.5)]
        ],
    )


# ---------------------------------------------------------------------------
# Sprint A: Windows/Python 3.15 Storage, Security, Approval & V&V Hardening
# ---------------------------------------------------------------------------
def test_sprint_a_windows_reserved_project_ids_and_filenames():
    for bad in ("CON", "PRN", "AUX", "NUL", "COM1", "LPT9", "a" * 81):
        with pytest.raises(ValueError):
            storage_mod.validate_project_id(bad)

    assert sanitize_filename(r"C:\Users\eng\plan.pdf") == "plan.pdf"
    assert sanitize_filename("CON.pdf") != "CON.pdf"
    assert not sanitize_filename("plan.dxf... ").endswith(".")


def test_sprint_a_rmtree_safe_handles_readonly_files(tmp_path: Path):
    target = tmp_path / "ro_dir"
    target.mkdir()
    ro_file = target / "locked.txt"
    ro_file.write_text("readonly", encoding="utf-8")
    os.chmod(ro_file, stat.S_IREAD)
    storage_mod._rmtree_safe(target)
    assert not target.exists()


def test_sprint_a_delete_project_does_not_delete_sibling_exports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(storage_mod, "DATA_DIR", tmp_path / "projects")
    exports_dir = tmp_path / "exports"
    exports_dir.mkdir(parents=True, exist_ok=True)

    p1 = _base_project("PROJ-1")
    p10 = _base_project("PROJ-10")
    storage_mod.save_project(p1)
    storage_mod.save_project(p10)

    f1 = exports_dir / "PROJ-1_report.pdf"
    f10 = exports_dir / "PROJ-10_report.pdf"
    f1.write_bytes(b"p1")
    f10.write_bytes(b"p10")

    storage_mod.delete_project("PROJ-1")
    assert not f1.exists()
    assert f10.exists(), "Sibling project export PROJ-10_report.pdf must not be deleted"


def test_sprint_a_client_cannot_forge_engineer_approved_on_save(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(storage_mod, "DATA_DIR", tmp_path / "projects")
    p = _base_project("FORGE-01")
    p.analysis_design.engineer_approved = True
    with TestClient(main_mod.app) as client:
        res = client.post("/api/projects", json=p.model_dump())
    assert res.status_code == 200, res.text
    reloaded = storage_mod.load_project("FORGE-01")
    assert reloaded.analysis_design.engineer_approved is False


def test_sprint_a_verification_pdf_xml_escaping_and_railway_sha(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("GIT_COMMIT", raising=False)
    monkeypatch.delenv("GITHUB_SHA", raising=False)
    monkeypatch.setenv("RAILWAY_GIT_COMMIT_SHA", "abcdef1234567890")
    get_git_commit_sha.cache_clear()
    try:
        assert get_git_commit_sha() == "abcdef12"
    finally:
        get_git_commit_sha.cache_clear()

    rec = {
        "run_id": "RUN-XML-1",
        "timestamp_utc": "2026-12-12T00:00:00Z",
        "app_version": "1.2.0",
        "git_commit": "abcdef123456",
        "python_version": "3.15.0",
        "total_benchmarks": 1,
        "passed_count": 1,
        "failed_count": 0,
        "max_numeric_error_pct": 0.01,
        "verdict": "VERIFIED_RELEASE",
        "benchmarks": [
            {
                "benchmark_id": "BM-XML",
                "category": "Sanity",
                "title": "Shear <Vc & Vu> Check",
                "code_reference": "NSCP 2015 §422.5 <Table 1 & 2>",
                "expected_value": "10.0 < 12.0",
                "actual_value": "10.0 & OK",
                "error_pct": 0.0,
                "tolerance_pct": 1.0,
                "passed": True,
                "notes": "Contains <tag> & ampersand",
            }
        ],
    }
    pdf_bytes = build_verification_pdf(rec)
    assert pdf_bytes.startswith(b"%PDF-")


# ---------------------------------------------------------------------------
# Sprint B: Engineering Math, NSCP Code Checks, Parser & BOM Fixes
# ---------------------------------------------------------------------------
def test_sprint_b_wind_exposure_b_kz_and_basement_seismic_base():
    # NSCP 2015 Table 207B.3-1 Case 2 MWFRS Exposure B: z_min = 9.144 m -> Kz = 0.70
    assert compute_wind_kz(4.0, "B") == pytest.approx(0.70, abs=0.01)
    assert compute_wind_kz(9.0, "B") == pytest.approx(0.70, abs=0.01)

    p = _base_project("BSMT-01")
    p.levels = [
        Level(id="B2", elevation_m=-6.0),
        Level(id="B1", elevation_m=-3.0),
        Level(id="GF", elevation_m=0.0),
        Level(id="2F", elevation_m=3.5),
    ]
    assert resolve_seismic_base_elevation(p.levels) == pytest.approx(0.0, abs=1e-6)


def test_sprint_b_cantilever_depth_and_zone2_validator():
    p = _base_project("CANT-Z2")
    p.structural_model = generate_structural_model(p)
    # Add a 2.4 m cantilever beam (NSCP Table 409.3.1.1 min depth = L/8 = 300 mm)
    max_nid = max(n.node_id for n in p.structural_model.nodes)
    max_mid = max(m.member_id for m in p.structural_model.members)
    anchor = next(n for n in p.structural_model.nodes if n.floor_level == "2F")
    tip = AnalyticalNode(
        node_id=max_nid + 1,
        x_m=anchor.x_m + 2.4,
        y_m=anchor.y_m,
        z_m=anchor.z_m,
        floor_level="2F",
        grid_ref="CANT",
    )
    p.structural_model.nodes.append(tip)
    cant_m = AnalyticalMember(
        member_id=max_mid + 1,
        start_node=anchor.node_id,
        end_node=tip.node_id,
        member_type="cantilever_beam",
        floor_level="2F",
        grid_ref="CANT",
        length_m=2.4,
    )
    p.structural_model.members.append(cant_m)

    sz = auto_size_members(p, options=SizingOptions(seismic_smrf_zone4=False, beam_span_depth_ratio=14.0))
    p.member_sizing = sz
    sec_by_id = {s.section_id: s for s in sz.sections}
    asgn = next(a for a in sz.member_assignments if a.member_id == cant_m.member_id)
    assert sec_by_id[asgn.section_id].depth_mm >= 300.0

    # Force a shallow 200 mm depth on the 2.4 m cantilever in Zone 2 -> validator MUST catch BEAM_UNDER_MIN_DEPTH
    p.member_sizing.sections.append(
        SectionDefinition(section_id="CB-SHALLOW", label="CB 250x200", category="primary_beam", width_mm=250.0, depth_mm=200.0)
    )
    asgn.section_id = "CB-SHALLOW"
    issues = validate_member_sizing(p)
    assert any(i.code == "BEAM_UNDER_MIN_DEPTH" and f"M{cant_m.member_id}" in i.entity_ids for i in issues)


def test_sprint_b_anl_parser_summary_cm_unit_boundary():
    sample_anl = """
    STAAD.Pro V8i
    UNIT METER KN
    SUMMARY OF JOINT DISPLACEMENTS (CM)
    JOINT  LOAD   X-TRANS    Y-TRANS    Z-TRANS    X-ROT    Y-ROT    Z-ROT
      1      1     1.500     -0.200      0.500     0.000    0.000    0.000
    """
    p = _base_project("ANL-CM")
    p.structural_model = generate_structural_model(p)
    parsed = parse_staad_anl(sample_anl, p)
    # 1.500 cm = 15.0 mm (NOT 1.500 mm from false-positive "MM" inside "SUMMARY")
    all_dx = [
        abs(vec[0])
        for cmap in (parsed.seismic_displacements_mm, parsed.case_displacements_mm)
        for node_map in cmap.values()
        for vec in node_map.values()
    ]
    assert all_dx, "Expected parsed joint displacement"
    assert max(all_dx) == pytest.approx(15.0, abs=0.1)


def test_sprint_b_retaining_wall_heel_eccentricity_and_high_water_table_qnet():
    p = _base_project("RW-WT")
    p.soil_investigation = SoilInvestigationParams(
        allowable_bearing_kpa=100.0,
        soil_unit_weight_kn_m3=19.0,
        embedment_depth_m=2.0,
        water_table_depth_m=0.5,
    )
    q_net, _, _ = compute_net_bearing_kpa(p, 400.0)
    assert 10.0 <= q_net < 50.0

    rw = design_retaining_wall(
        p,
        RetainingWallInput(
            wall_id="RW-HEEL",
            retained_height_m=2.0,
            stem_thickness_mm=250.0,
            base_width_m=2.4,
            toe_width_m=0.2,
            base_thickness_mm=300.0,
            surcharge_kpa=5.0,
        ),
    )
    assert rw.max_toe_bearing_kpa > 0.0
    assert rw.max_toe_bearing_kpa < 500.0


def test_sprint_b_bom_no_duplicate_combined_or_mat_rows():
    p = _base_project("BOM-DEDUP")
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.analysis_design.generated_at = "2026-12-12T00:00:00Z"
    p.analysis_design.combined_footing_designs = [
        CombinedFootingDesign(
            combined_id="CF-1",
            center_x_m=2.5,
            center_z_m=0.0,
            y_m=0.0,
            length_l_m=4.0,
            width_b_m=1.8,
            thickness_mm=500.0,
            total_pu_kn=800.0,
            total_ps_kn=600.0,
            q_max_kpa=120.0,
            q_net_allow_kpa=150.0,
            bearing_dcr=0.80,
            one_way_shear_dcr=0.50,
            punching_shear_dcr=0.45,
            top_long_bars="16mm @ 150mm o.c.",
            bot_long_bars="16mm @ 150mm o.c.",
            bot_trans_bars="16mm @ 175mm o.c.",
            status="PASS",
        )
    ]
    p.analysis_design.mat_foundation_design = MatFoundationDesign(
        mat_id="MAT-1",
        y_m=0.0,
        min_x_m=-0.5,
        max_x_m=5.5,
        min_z_m=-0.5,
        max_z_m=5.0,
        width_bx_m=6.0,
        length_lz_m=5.5,
        thickness_mm=600.0,
        total_ps_kn=1800.0,
        total_pu_kn=2400.0,
        eccentricity_ex_m=0.05,
        eccentricity_ez_m=0.05,
        q_max_kpa=85.0,
        q_min_kpa=45.0,
        q_net_allow_kpa=150.0,
        bearing_dcr=0.57,
        max_punching_dcr=0.55,
        top_bars_x="16mm @ 150mm o.c.",
        top_bars_z="16mm @ 150mm o.c.",
        bot_bars_x="16mm @ 150mm o.c.",
        bot_bars_z="16mm @ 150mm o.c.",
        status="PASS",
    )
    bom = compute_bom_summary(p, BomCostParameters())
    cf_rows = [r for r in bom.concrete_rows if "Combined" in r.element_group]
    mat_rows = [r for r in bom.concrete_rows if "Mat" in r.element_group]
    assert len(cf_rows) == 1
    assert len(mat_rows) == 1


def test_sprint_b_two_way_slab_spacing_cap_2h():
    p = _base_project("SLAB-2H")
    p.structural_model = generate_structural_model(p)
    p.structural_model.slab_panels = [
        SlabPanel(
            panel_id="S1",
            floor_level="2F",
            lx_m=4.0,
            ly_m=4.5,
            slab_action="two_way",
            polygon_m=[[0.0, 0.0], [4.0, 0.0], [4.0, 4.5], [0.0, 4.5]],
            gross_area_sqm=18.0,
            opening_deduction_sqm=0.0,
            net_area_sqm=18.0,
        )
    ]
    p.member_sizing = auto_size_members(p)
    # 100 mm thick 2-way slab -> NSCP §408.7.2.2 max_s = min(2*100, 300) = 200 mm
    for sa in p.member_sizing.slab_assignments:
        sa.thickness_mm = 100.0
    slabs = design_slabs(p, DesignParameters())
    assert len(slabs) == 1
    # Parse spacing from "10mm @ 200mm o.c."
    spacing_str = slabs[0].short_span_pos.split("@")[1].split("mm")[0].strip()
    assert int(spacing_str) <= 200


def test_module03_long_span_auto_beam_and_max_span_warning():
    from backend.app.models import GeometryGenerationOptions

    p = _base_project("LONG-SPAN")
    p.grids = Grids(
        x_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=14.5)],
        y_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=10.2)],
    )
    p.columns = [
        Column(id=f"C-1F-{g}", grid=g, floor_level="1F", x_m=x, y_m=y, width_mm=400, depth_mm=400)
        for g, x, y in [("1-A", 0.0, 0.0), ("2-A", 14.5, 0.0), ("1-B", 0.0, 10.2), ("2-B", 14.5, 10.2)]
    ]

    # Default max_beam_span_m = 20.0 m -> connects all 4 perimeter beams on 2F (both 14.5 m and 10.2 m)
    sm = generate_structural_model(p)
    beams_2f = [m for m in sm.members if m.floor_level == "2F" and m.member_type == "primary_beam"]
    assert len(beams_2f) == 4
    assert any(abs(m.length_m - 14.5) < 0.05 for m in beams_2f)

    # Explicit tight cap (12.0 m) -> skips 14.5 m spans AND emits BEAM_SKIPPED_MAX_SPAN warning
    sm_tight = generate_structural_model(p, options=GeometryGenerationOptions(max_beam_span_m=12.0))
    beams_tight = [m for m in sm_tight.members if m.floor_level == "2F" and m.member_type == "primary_beam"]
    assert len(beams_tight) == 2
    assert any(i.code == "BEAM_SKIPPED_MAX_SPAN" for i in sm_tight.validation_issues)


def test_validator_cracked_modifiers_off_emitted_once_for_smrf_only():
    p = _base_project("CRACKED-ONCE")
    p.structural_model = generate_structural_model(p)
    # Zone 4 SMRF with cracked modifiers off -> emitted exactly ONCE (not once per beam)
    p.member_sizing = auto_size_members(
        p, options=SizingOptions(seismic_smrf_zone4=True, include_cracked_modifiers=False)
    )
    issues_z4 = validate_member_sizing(p)
    cm_z4 = [i for i in issues_z4 if i.code == "CRACKED_MODIFIERS_OFF"]
    assert len(cm_z4) == 1

    # Zone 2 (non-SMRF) with cracked modifiers off -> NOT emitted
    p.member_sizing.options.seismic_smrf_zone4 = False
    issues_z2 = validate_member_sizing(p)
    assert not any(i.code == "CRACKED_MODIFIERS_OFF" for i in issues_z2)
