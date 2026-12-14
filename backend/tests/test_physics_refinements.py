import math
import pytest

from backend.app.design.solver import solve_frame_dsm
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.models import (
    Column,
    GridLine,
    Grids,
    Level,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
    SectionDefinition,
    WindParameters,
)
from backend.app.sizing.engine import auto_size_members


def _make_frame(pid: str = "PHYS-1") -> ProjectState:
    p = ProjectState(
        project_info=ProjectInfo(
            project_id=pid,
            project_name="Physics Refinement Test",
            location="Manila, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=[Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.5)],
        grids=Grids(
            x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=5.0)],
            y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=4.0)],
        ),
        columns=[
            Column(id="C-A1", grid="A-1", floor_level="GF", x_m=0.0, y_m=0.0, width_mm=400, depth_mm=400),
            Column(id="C-B1", grid="B-1", floor_level="GF", x_m=5.0, y_m=0.0, width_mm=400, depth_mm=400),
            Column(id="C-A2", grid="A-2", floor_level="GF", x_m=0.0, y_m=4.0, width_mm=400, depth_mm=400),
            Column(id="C-B2", grid="B-2", floor_level="GF", x_m=5.0, y_m=4.0, width_mm=400, depth_mm=400),
        ],
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    return p


def test_eng05_mwfrs_wind_minimum_077_kpa_floor():
    """NSCP 2015 Sec. 207B.4.7: MWFRS wind pressure enforces 0.77 kPa floor when wind speed > 0."""
    p = _make_frame("WIND-FLOOR")
    low_wind = WindParameters(basic_wind_speed_kph=60.0, exposure_category="B")
    lg = generate_loads(p, wind=low_wind)
    assert lg.wind_summary is not None
    assert len(lg.wind_summary.stories) == 1
    st = lg.wind_summary.stories[0]
    # Tributary height at roof = 0.5 * 3.5 = 1.75 m; bz = 4.0 m, bx = 5.0 m
    expected_fx = 0.77 * 1.75 * 4.0
    expected_fz = 0.77 * 1.75 * 5.0
    assert st.fx_kn == pytest.approx(expected_fx, rel=1e-3)
    assert st.fz_kn == pytest.approx(expected_fz, rel=1e-3)


def test_eng08_circular_column_section_properties_and_stiffness():
    """Circular column sections use pi*D^2/4, pi*D^4/64, pi*D^4/32, and 0.9*A shear area."""
    p_rect = _make_frame("RECT-COL")
    p_rect.load_generation = generate_loads(p_rect)
    res_rect = solve_frame_dsm(p_rect)

    p_circ = _make_frame("CIRC-COL")
    for sec in p_circ.member_sizing.sections:
        if sec.category == "column":
            sec.shape = "circular"
    p_circ.load_generation = generate_loads(p_circ)
    res_circ = solve_frame_dsm(p_circ)

    assert res_rect.solver_stability_status == "STABLE"
    assert res_circ.solver_stability_status == "STABLE"
    # Circular column of diameter D has I = pi*D^4/64 < D^4/12 (0.589x), so lateral drift must be larger
    drift_rect = max(abs(v[0]) for v in res_rect.case_displacements_mm["EX+"].values())
    drift_circ = max(abs(v[0]) for v in res_circ.case_displacements_mm["EX+"].values())
    assert drift_circ > drift_rect * 1.15


def test_eng08_section_definition_default_shape_backward_compatible():
    """Existing payloads omitting shape deserialize cleanly as rectangular."""
    sec = SectionDefinition(
        section_id="C1",
        label="C1 400x400",
        category="column",
        width_mm=400.0,
        depth_mm=400.0,
    )
    assert sec.shape == "rectangular"
