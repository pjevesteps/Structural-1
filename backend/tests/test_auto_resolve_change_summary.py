from __future__ import annotations

from pathlib import Path
import sys

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import storage
from backend.app.design.auto_resolve import AutoResolveRequest, AutoResolveResponse, run_auto_resolve
from backend.app.design.rc_design import run_analysis_and_design
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.main import app
from backend.app.models import (
    Column,
    DesignParameters,
    FloorGravityLoad,
    GridLine,
    Grids,
    Level,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
)
from backend.app.sizing.engine import auto_size_members


def _make_multistory_payload(project_id: str = "AR-SUM-API") -> dict:
    cols = []
    cid = 1
    for gx_lbl, xm in [("1", 0.0), ("2", 5.0), ("3", 10.0)]:
        for gy_lbl, ym in [("A", 0.0), ("B", 4.5), ("C", 9.0)]:
            cols.append(
                {
                    "id": f"C{cid}",
                    "grid": f"{gy_lbl}-{gx_lbl}",
                    "x_m": xm,
                    "y_m": ym,
                    "width_mm": 400.0,
                    "depth_mm": 400.0,
                }
            )
            cid += 1

    return {
        "project_info": {
            "project_id": project_id,
            "project_name": f"Auto-Resolve Change Summary ({project_id})",
            "location": "Baguio City",
            "design_code": "NSCP 2015",
            "materials": {
                "fc_mpa": 28.0,
                "fy_mpa": 415.0,
                "concrete_density_kn_m3": 23.54,
            },
        },
        "levels": [
            {"id": "1F", "elevation_m": 0.0},
            {"id": "2F", "elevation_m": 3.2},
            {"id": "ROOF", "elevation_m": 6.4},
        ],
        "columns": cols,
    }


@pytest.fixture
def isolated_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    projects_dir = tmp_path / "data" / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(storage, "DATA_DIR", projects_dir)
    with TestClient(app) as client:
        yield client


def test_auto_resolve_api_returns_before_after_changes_and_zero_changes_when_passing(isolated_client: TestClient):
    pid = "AR-SUM-API"
    assert isolated_client.post("/api/projects", json=_make_multistory_payload(pid)).status_code == 200
    assert (
        isolated_client.post(
            f"/api/projects/{pid}/geometry/generate",
            json={
                "default_support_type": "FIXED",
                "include_base_tie_beams": False,
                "include_roof_slab": True,
            },
        ).status_code
        == 200
    )
    assert isolated_client.post(f"/api/projects/{pid}/sizing/auto-size").status_code == 200

    # Shrink primary beam sections so initial design produces real beam failures
    proj = ProjectState.model_validate(isolated_client.get(f"/api/projects/{pid}").json())
    for sec in proj.member_sizing.sections:
        if sec.category != "column":
            shrunk = sec.model_copy(
                update={
                    "width_mm": 200.0,
                    "depth_mm": 250.0,
                    "label": f"{sec.section_id} (200x250)",
                }
            )
            assert (
                isolated_client.post(
                    f"/api/projects/{pid}/sizing/sections",
                    json=shrunk.model_dump(),
                ).status_code
                == 200
            )
    assert isolated_client.post(f"/api/projects/{pid}/loads/generate").status_code == 200
    assert isolated_client.post(f"/api/projects/{pid}/design/run").status_code == 200

    # First Auto-Resolve run: captures before/after diffs cleanly
    res1 = isolated_client.post(
        f"/api/projects/{pid}/design/auto-resolve",
        json={"max_iterations": 6, "enforce_scwb": True},
    )
    assert res1.status_code == 200, res1.text
    parsed1 = AutoResolveResponse.model_validate(res1.json())
    assert parsed1.converged is True
    assert len(parsed1.changes) > 0

    beam_changes = [ch for ch in parsed1.changes if ch.element_type == "beam"]
    assert beam_changes, f"Expected beam changes in summary, got: {parsed1.changes}"
    assert any(
        ch.before_section == "200x250 mm"
        and ch.after_section != ch.before_section
        and ch.before_status == "FAIL"
        and ch.after_status == "PASS"
        and "Section upsized" in ch.reason
        for ch in beam_changes
    )
    for ch in parsed1.changes:
        assert ch.member_id
        assert ch.label
        assert ch.element_type in {"beam", "column", "footing", "slab", "retaining_wall"}
        assert ch.before_section
        assert ch.after_section
        assert ch.before_rebar
        assert ch.after_rebar

    # Strictly validate ProjectState(extra="forbid") after Auto-Resolve
    after_proj = ProjectState.model_validate(isolated_client.get(f"/api/projects/{pid}").json())
    assert after_proj.analysis_design.generated_at is not None

    # Second Auto-Resolve run right after convergence: returns empty changes gracefully
    res2 = isolated_client.post(
        f"/api/projects/{pid}/design/auto-resolve",
        json={"max_iterations": 6, "enforce_scwb": True},
    )
    assert res2.status_code == 200, res2.text
    parsed2 = AutoResolveResponse.model_validate(res2.json())
    assert parsed2.converged is True
    assert parsed2.changes == []


def test_auto_resolve_change_summary_captures_rebar_first_scwb_and_footing_changes():
    # 1. Rebar-first SCWB upgrade (400x400 columns + 300x500 beams)
    levels = [
        Level(id="GF", elevation_m=0.0),
        Level(id="2F", elevation_m=3.2),
        Level(id="RD", elevation_m=6.4),
    ]
    grids = Grids(
        x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=5.0), GridLine(label="C", coord_m=10.0)],
        y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=5.0)],
    )
    cols = [
        Column(
            id=f"C-{fl}-{xl}{zl}",
            grid=f"{xl}-{zl}",
            floor_level=fl,
            x_m=gx,
            y_m=gz,
            width_mm=400.0,
            depth_mm=400.0,
        )
        for fl in ("GF", "2F")
        for gx, xl in ((0.0, "A"), (5.0, "B"), (10.0, "C"))
        for gz, zl in ((0.0, "1"), (5.0, "2"))
    ]
    p = ProjectState(
        project_info=ProjectInfo(
            project_id="AR-SCWB-SUM",
            project_name="Rebar-First SCWB Change Summary",
            location="Baguio City, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=levels,
        grids=grids,
        columns=cols,
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    for sec in p.member_sizing.sections:
        if sec.category == "column":
            sec.width_mm = 400.0
            sec.depth_mm = 400.0
            sec.label = f"{sec.section_id} (400x400)"
        else:
            sec.width_mm = 300.0
            sec.depth_mm = 500.0
            sec.label = f"{sec.section_id} (300x500)"
    p.load_generation = generate_loads(p)
    p.analysis_design, _ = run_analysis_and_design(
        p, DesignParameters(main_bar_dia_col_mm=16, main_bar_dia_beam_mm=16)
    )

    resp = run_auto_resolve(p, AutoResolveRequest(max_iterations=6, enforce_scwb=True))
    assert resp.converged is True
    col_rebar_changes = [
        ch
        for ch in resp.changes
        if ch.element_type == "column" and "Rebar-first SCWB upgrade" in ch.reason
    ]
    assert col_rebar_changes, f"Expected Rebar-first SCWB upgrade entries in {resp.changes}"
    for ch in col_rebar_changes:
        assert ch.before_section == ch.after_section
        assert ch.before_rebar != ch.after_rebar

    # 2. Footing changes captured when column enlargement / heavy gravity load alters footing sizing
    p_ftg = ProjectState(
        project_info=ProjectInfo(
            project_id="AR-FTG-SUM",
            project_name="Footing Change Summary Test",
            location="Baguio City, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=24.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.4)],
        grids=grids,
        columns=[c for c in cols if c.floor_level == "GF"],
    )
    p_ftg.structural_model = generate_structural_model(p_ftg)
    p_ftg.member_sizing = auto_size_members(p_ftg)
    for sec in p_ftg.member_sizing.sections:
        if sec.category == "column":
            sec.width_mm = 250.0
            sec.depth_mm = 250.0
            sec.label = f"{sec.section_id} (250x250)"
    p_ftg.load_generation.floor_loads = [
        FloorGravityLoad(floor_level="2F", sdl_finish_kpa=18.0, live_load_kpa=12.0)
    ]
    p_ftg.load_generation = generate_loads(p_ftg)
    p_ftg.analysis_design, _ = run_analysis_and_design(
        p_ftg, DesignParameters(soil_bearing_qa_kpa=100.0)
    )
    resp_ftg = run_auto_resolve(p_ftg, AutoResolveRequest(max_iterations=6, enforce_scwb=True))
    ftg_changes = [ch for ch in resp_ftg.changes if ch.element_type == "footing"]
    assert ftg_changes, f"Expected footing changes in {resp_ftg.changes}"
    assert any(ch.before_section != ch.after_section or ch.before_rebar != ch.after_rebar for ch in ftg_changes)
