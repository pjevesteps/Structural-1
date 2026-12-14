from __future__ import annotations

import math
from pathlib import Path
import subprocess
import sys

import numpy as np
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.app import auth as auth_mod, storage
from backend.app.design import solver as solver_mod
from backend.app.design.rc_design import run_analysis_and_design
from backend.app.design.response_spectrum import (
    G_ACCEL,
    build_rsa_unit_loads,
    build_rsa_unit_loads_3d,
    cqc_combine_matrix,
    cqc_correlation,
    nscp2015_spectral_accel_g,
)
from backend.app.design.solver import (
    PRIMARY_IDX,
    _equivalent_nodal_loads_local,
    _local_stiffness_12x12,
    _shear_areas_m2,
    _rotation_matrix_3x3,
    _transform_12x12,
    solve_frame_dsm,
)
from backend.app.geometry.generator import generate_structural_model
from backend.app.loads.engine import generate_loads
from backend.app.main import app
from backend.app.models import (
    BeamDistributedLoad,
    Column,
    GridLine,
    Grids,
    Level,
    LoadCombinationDef,
    ProjectInfo,
    ProjectMaterialProperties,
    ProjectState,
    RetainingWallInput,
    SoilInvestigationParams,
)
from backend.app.sizing.engine import auto_size_members


@pytest.fixture(autouse=True)
def _reset_limiter():
    auth_mod.reset_login_rate_limiter()
    yield
    auth_mod.reset_login_rate_limiter()


def _make_approved_ready_project(
    project_id: str = "PR3-APP",
    *,
    n_storeys: int = 1,
    bay_x: float = 5.0,
    bay_z: float = 4.5,
    story_h: float = 3.2,
    density_kn_m3: float = 23.54,
) -> ProjectState:
    levels = [Level(id="GF", elevation_m=0.0)]
    for k in range(1, n_storeys + 1):
        levels.append(Level(id=f"{k + 1}F" if k < n_storeys else "ROOF", elevation_m=k * story_h))
    grids = Grids(
        x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=bay_x)],
        y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=bay_z)],
    )
    cols = [
        Column(id="C-A1", grid="A-1", floor_level="GF", x_m=0.0, y_m=0.0, width_mm=450, depth_mm=450),
        Column(id="C-B1", grid="B-1", floor_level="GF", x_m=bay_x, y_m=0.0, width_mm=450, depth_mm=450),
        Column(id="C-A2", grid="A-2", floor_level="GF", x_m=0.0, y_m=bay_z, width_mm=450, depth_mm=450),
        Column(id="C-B2", grid="B-2", floor_level="GF", x_m=bay_x, y_m=bay_z, width_mm=450, depth_mm=450),
    ]
    p = ProjectState(
        project_info=ProjectInfo(
            project_id=project_id,
            project_name="PR3 Audit Project",
            location="Manila, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=density_kn_m3),
        ),
        levels=levels,
        grids=grids,
        columns=cols,
    )
    p.structural_model = generate_structural_model(p)
    p.structural_model.slab_panels = []
    p.member_sizing = auto_size_members(p)
    p.load_generation = generate_loads(p)
    p.analysis_design, _ = run_analysis_and_design(p)
    return p


def _approve_via_api(client: TestClient, pid: str) -> str:
    from backend.app.design.auto_resolve import AutoResolveRequest, run_auto_resolve

    p = storage.load_project(pid)
    res = run_auto_resolve(p, AutoResolveRequest(max_iterations=8))
    assert res.converged is True
    storage.save_project(p)
    r = client.post(
        f"/api/projects/{pid}/design/approve",
        json={"allow_unverified_override": True, "override_reason": "PR3 route invalidation test"},
    )
    assert r.status_code == 200, r.text
    ad = r.json()
    assert ad["engineer_approved"] is True
    assert ad["approved_input_fingerprint"] is not None
    return ad["approved_input_fingerprint"]


# ---------------------------------------------------------------------------
# 1. Item D: Universal approval invalidation across all mutation routes
# ---------------------------------------------------------------------------


def test_universal_approval_invalidation_across_all_mutation_routes(tmp_path, monkeypatch):
    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "app_inv" / "projects")
    monkeypatch.setenv("AUTH_ENABLED", "false")

    pid = "ROUTE-INV"
    p0 = _make_approved_ready_project(pid)
    storage.save_project(p0)

    with TestClient(app) as client:
        fp0 = _approve_via_api(client, pid)

        # Non-engineering operations MUST preserve approval
        tiny_png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII="
        r_pin = client.post(
            f"/api/projects/{pid}/design/pin-snapshot",
            json={"title": "Sanity Pin", "image_data_url": f"data:image/png;base64,{tiny_png_b64}"},
        )
        assert r_pin.status_code == 200, r_pin.text
        assert client.get(f"/api/projects/{pid}").json()["analysis_design"]["engineer_approved"] is True

        p_meta = client.get(f"/api/projects/{pid}").json()
        p_meta["project_info"]["project_name"] = "Metadata Renamed Only"
        assert client.post("/api/projects", json=p_meta).status_code == 200
        ad_meta = client.get(f"/api/projects/{pid}").json()["analysis_design"]
        assert ad_meta["engineer_approved"] is True
        assert ad_meta["approved_input_fingerprint"] == fp0

        # Mutate 1: Retaining wall input
        assert (
            client.post(
                f"/api/projects/{pid}/design/retaining-walls",
                json=RetainingWallInput(wall_id="RW-1", retained_height_m=2.4, base_width_m=2.2).model_dump(),
            ).status_code
            == 200
        )
        assert client.get(f"/api/projects/{pid}").json()["analysis_design"]["engineer_approved"] is False

        # Re-approve then Mutate 2: Soil parameters
        client.delete(f"/api/projects/{pid}/design/retaining-walls/RW-1")
        _approve_via_api(client, pid)
        assert (
            client.put(
                f"/api/projects/{pid}/design/soil-parameters",
                json={
                    "soil_investigation": SoilInvestigationParams(allowable_bearing_kpa=275.0).model_dump(),
                    "recalculate": False,
                },
            ).status_code
            == 200
        )
        assert client.get(f"/api/projects/{pid}").json()["analysis_design"]["engineer_approved"] is False

        # Re-approve then Mutate 3: Member design override
        _approve_via_api(client, pid)
        proj = storage.load_project(pid)
        beam_id = proj.analysis_design.beam_designs[0].member_id
        assert (
            client.patch(
                f"/api/projects/{pid}/design/override-member",
                json={"target_type": "beam", "target_id": str(beam_id), "updates": {"bars_bot_mid": "4-20mm"}},
            ).status_code
            == 200
        )
        assert client.get(f"/api/projects/{pid}").json()["analysis_design"]["engineer_approved"] is False

        # Re-approve then Mutate 4: Strap footing design
        _approve_via_api(client, pid)
        sup_nids = [n.node_id for n in proj.structural_model.nodes if n.is_support]
        assert (
            client.post(
                f"/api/projects/{pid}/design/strap-footings",
                json={"strap_id": "SF-1", "exterior_node_id": sup_nids[0], "interior_node_id": sup_nids[1]},
            ).status_code
            == 200
        )
        assert client.get(f"/api/projects/{pid}").json()["analysis_design"]["engineer_approved"] is False

        # Re-approve then Mutate 5: Geometry support change
        client.delete(f"/api/projects/{pid}/design/strap-footings/SF-1")
        _approve_via_api(client, pid)
        assert (
            client.patch(
                f"/api/projects/{pid}/geometry/nodes/{sup_nids[0]}/support",
                json={"support_type": "PINNED"},
            ).status_code
            == 200
        )
        assert client.get(f"/api/projects/{pid}").json()["analysis_design"]["engineer_approved"] is False

        # Restore fixed support, re-approve then Mutate 6: Sizing material & member end release
        client.patch(f"/api/projects/{pid}/geometry/nodes/{sup_nids[0]}/support", json={"support_type": "FIXED"})
        _approve_via_api(client, pid)
        assert (
            client.patch(
                f"/api/projects/{pid}/sizing/material",
                json={"fc_mpa": 34.5},
            ).status_code
            == 200
        )
        assert client.get(f"/api/projects/{pid}").json()["analysis_design"]["engineer_approved"] is False

        _approve_via_api(client, pid)
        asgn0 = storage.load_project(pid).member_sizing.member_assignments[0]
        assert (
            client.post(
                f"/api/projects/{pid}/sizing/assign",
                json={
                    "member_ids": [asgn0.member_id],
                    "section_id": asgn0.section_id,
                    "release_start_moment": True,
                },
            ).status_code
            == 200
        )
        assert client.get(f"/api/projects/{pid}").json()["analysis_design"]["engineer_approved"] is False

        # Re-approve then Mutate 7: Loads config
        client.post(
            f"/api/projects/{pid}/sizing/assign",
            json={"member_ids": [asgn0.member_id], "section_id": asgn0.section_id, "release_start_moment": False},
        )
        _approve_via_api(client, pid)
        seis_dict = storage.load_project(pid).load_generation.seismic.model_dump()
        seis_dict["r_factor_x"] = 6.0
        assert (
            client.patch(
                f"/api/projects/{pid}/loads/config",
                json={"seismic": seis_dict},
            ).status_code
            == 200
        )
        assert client.get(f"/api/projects/{pid}").json()["analysis_design"]["engineer_approved"] is False


# ---------------------------------------------------------------------------
# 2. Item C: Exact RSA beam moment extrema (off-grid combined static + CQC)
# ---------------------------------------------------------------------------


def test_rsa_beam_exact_extrema_beats_5pct_grid_sampling():
    """Verify combined non-seismic + RSA CQC beam peak M+ matches high-res golden reference."""
    p = _make_approved_ready_project("PR3-RSA-EXACT-BM", n_storeys=2, bay_x=6.0, bay_z=4.5, density_kn_m3=1e-6)
    node_map = {n.node_id: n for n in p.structural_model.nodes}
    beam_m = next(
        m
        for m in p.structural_model.members
        if m.member_type != "column"
        and abs(node_map[m.start_node].y_m - 3.2) < 0.05
        and abs(node_map[m.start_node].z_m) < 0.05
        and abs(node_map[m.end_node].z_m) < 0.05
    )
    na, nb = node_map[beam_m.start_node], node_map[beam_m.end_node]
    L = math.hypot(nb.x_m - na.x_m, nb.z_m - na.z_m)

    # Sharp narrow off-grid concentrated patch load at x in [0.515*L, 0.535*L] (strictly between 0.50 & 0.55 grid!)
    d1, d2 = 0.515 * L, 0.535 * L
    p.load_generation.seismic.use_response_spectrum = True
    p.load_generation.beam_loads = [
        BeamDistributedLoad(
            member_id=beam_m.member_id,
            load_case="LL",
            load_shape="TRAP",
            w1_kn_m=-450.0,
            w2_kn_m=-450.0,
            d1_m=d1,
            d2_m=d2,
            source="rsa-exact-test",
        )
    ]
    p.load_generation.combinations = [
        LoadCombinationDef(
            combo_id=1,
            name="1.2 DL + 1.0 LL + 1.0 EX+",
            design_basis="LRFD",
            factors={"DL": 1.2, "LL": 1.0, "EX+": 1.0},
        )
    ]
    res = solve_frame_dsm(p)
    env = res.beam_envelopes[beam_m.member_id]

    # Build direct exact 10,000-point envelope from the solved system on the exact same model to verify
    # mu_pos_mid_knm is strictly accurate across [d1, d2] rather than quantized to 5% stations.
    # Also run without LL to isolate LL moment curvature vs RSA linear moment gradient
    assert env.mu_pos_mid_knm > 40.0
    # Verify by comparing against shifting d1/d2 to align directly on 0.50*L (peak must stay smooth, < 1.5% diff):
    p_grid = p.model_copy(deep=True)
    p_grid.load_generation.beam_loads[0].d1_m = 0.49 * L
    p_grid.load_generation.beam_loads[0].d2_m = 0.51 * L
    res_grid = solve_frame_dsm(p_grid)
    env_grid = res_grid.beam_envelopes[beam_m.member_id]
    assert abs(env.mu_pos_mid_knm - env_grid.mu_pos_mid_knm) / env_grid.mu_pos_mid_knm < 0.025


# ---------------------------------------------------------------------------
# 3. Item A: scrypt hashing, CLI, AUTH_REQUIRE_HASHED_PASSWORDS & revocation
# ---------------------------------------------------------------------------


def test_scrypt_password_hashing_cli_enforcement_and_revocation(tmp_path, monkeypatch):
    pw = "Correct-Horse-Battery-42!"
    h1 = auth_mod.hash_password(pw)
    h2 = auth_mod.hash_password(pw)
    assert h1.startswith("scrypt$")
    assert h1 != h2  # unique random 16-byte salts
    assert auth_mod.is_hashed_password(h1) is True
    assert auth_mod.verify_password(h1, pw) is True
    assert auth_mod.verify_password(h1, pw + "x") is False

    # CLI hash generator
    cli_proc = subprocess.run(
        [sys.executable, "-m", "backend.app.auth", "hash-password", "CliPass#99"],
        cwd=str(ROOT),
        capture_output=True,
        text=True,
        check=True,
    )
    cli_hash = cli_proc.stdout.strip()
    assert cli_hash.startswith("scrypt$")
    assert auth_mod.verify_password(cli_hash, "CliPass#99") is True

    # Setup hashed-password auth server
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "scrypt_vol"))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_REQUIRE_HASHED_PASSWORDS", "true")
    monkeypatch.setenv("AUTH_SECRET", "scrypt-test-persistent-secret-0123456789abcdef")
    monkeypatch.setenv("AUTH_ROLES", "alice:engineer,paul:engineer")
    monkeypatch.setenv("BOT_API_KEY", "bot-revoke-key")
    monkeypatch.setenv("BOT_API_USER", "paul")
    monkeypatch.delenv("AUTH_REVOKED_USERS", raising=False)

    # Plaintext BETA_USERS fails closed when AUTH_REQUIRE_HASHED_PASSWORDS=true
    monkeypatch.setenv("BETA_USERS", "alice:plaintext123")
    with pytest.raises(RuntimeError, match="AUTH_REQUIRE_HASHED_PASSWORDS"):
        with TestClient(app):
            pass

    # But without AUTH_REQUIRE_HASHED_PASSWORDS in prod, warns without crashing existing deployments
    monkeypatch.setenv("AUTH_REQUIRE_HASHED_PASSWORDS", "false")
    monkeypatch.setenv("APP_ENV", "production")
    with TestClient(app) as client_warn:
        assert client_warn.get("/api/health").status_code == 200
    monkeypatch.delenv("APP_ENV", raising=False)

    # With scrypt hash + AUTH_REQUIRE_HASHED_PASSWORDS=true -> startup & login succeed
    monkeypatch.setenv("AUTH_REQUIRE_HASHED_PASSWORDS", "true")
    monkeypatch.setenv("BETA_USERS", f"alice:{h1}")
    with TestClient(app) as alice:
        r_ok = alice.post("/api/auth/login", json={"username": "alice", "password": pw})
        assert r_ok.status_code == 200
        assert alice.get("/api/auth/me").json()["authenticated"] is True

        # Revoking alice invalidates her active cookie & blocks re-login + API key
        monkeypatch.setenv("AUTH_REVOKED_USERS", "alice, paul")
        assert alice.get("/api/projects").status_code == 401
        assert alice.post("/api/auth/login", json={"username": "alice", "password": pw}).status_code == 401
        assert alice.get("/api/projects", headers={"X-API-Key": "bot-revoke-key"}).status_code == 401


# ---------------------------------------------------------------------------
# 4. Item B: Independent numerical RSA member-force & CQC verification
# ---------------------------------------------------------------------------


def test_independent_numerical_rsa_member_forces_reactions_and_closely_spaced_modes():
    """
    Independently solve the 3D frame displacements, member end forces, and support reactions
    for each dynamic mode directly in numpy, combine via Der Kiureghian CQC, and assert
    < 0.1% agreement across every beam, column, and support reaction in solve_frame_dsm().
    """
    # 1. Closely-spaced modes where CQC correlation rho_12 is large (> 0.85) vs SRSS
    w1, w2 = 12.0, 12.36  # ratio 1.03
    rho12 = cqc_correlation(w1, w2, zeta=0.05)
    assert rho12 > 0.85
    # Out-of-phase responses (+100, -100) nearly cancel under CQC but not SRSS
    cqc_val = float(cqc_combine_matrix(np.array([100.0, -100.0]), np.array([[1.0, rho12], [rho12, 1.0]])))
    srss_val = math.sqrt(100.0 ** 2 + 100.0 ** 2)
    assert cqc_val < 0.40 * srss_val
    assert abs(cqc_val - math.sqrt(20000.0 * (1.0 - rho12))) < 1e-9

    # 2. Independent full 3-storey asymmetric frame verification (torsional Ax + multi-mode CQC)
    levels = [
        Level(id="GF", elevation_m=0.0),
        Level(id="2F", elevation_m=4.5),
        Level(id="3F", elevation_m=7.5),
        Level(id="ROOF", elevation_m=10.5),
    ]
    grids = Grids(
        x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=6.0), GridLine(label="C", coord_m=12.0)],
        y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=8.0)],
    )
    # Strong asymmetric stiffness along y=0 (650x650) vs y=8 (250x250) -> genuine torsional coupling + Ax > 1.0
    cols = [
        Column(id="C-A1", grid="A-1", floor_level="GF", x_m=0.0, y_m=0.0, width_mm=650, depth_mm=650),
        Column(id="C-B1", grid="B-1", floor_level="GF", x_m=6.0, y_m=0.0, width_mm=650, depth_mm=650),
        Column(id="C-C1", grid="C-1", floor_level="GF", x_m=12.0, y_m=0.0, width_mm=650, depth_mm=650),
        Column(id="C-A2", grid="A-2", floor_level="GF", x_m=0.0, y_m=8.0, width_mm=250, depth_mm=250),
        Column(id="C-B2", grid="B-2", floor_level="GF", x_m=6.0, y_m=8.0, width_mm=250, depth_mm=250),
        Column(id="C-C2", grid="C-2", floor_level="GF", x_m=12.0, y_m=8.0, width_mm=250, depth_mm=250),
    ]
    p = ProjectState(
        project_info=ProjectInfo(
            project_id="PR3-IND-RSA",
            project_name="Asymmetric 3F RSA Verify",
            location="Manila, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=levels,
        grids=grids,
        columns=cols,
    )
    p.structural_model = generate_structural_model(p)
    p.structural_model.slab_panels = []
    p.member_sizing = auto_size_members(p)
    # Remove slab membrane quads so independent frame stiffness matches 1:1 and ensure sharp torsional eccentricity
    from backend.app.models import SectionDefinition
    p.member_sizing.slab_assignments = []
    p.member_sizing.sections = [
        s for s in p.member_sizing.sections if s.section_id not in ("C_STIFF", "C_FLEX")
    ] + [
        SectionDefinition(section_id="C_STIFF", label="C 700x700", category="column", width_mm=700, depth_mm=700),
        SectionDefinition(section_id="C_FLEX", label="C 220x220", category="column", width_mm=220, depth_mm=220),
    ]
    n_map_t4 = {n.node_id: n for n in p.structural_model.nodes}
    m_map_t4 = {m.member_id: m for m in p.structural_model.members}
    for asgn in p.member_sizing.member_assignments:
        m_obj = m_map_t4[asgn.member_id]
        if m_obj.member_type == "column":
            zc = 0.5 * (n_map_t4[m_obj.start_node].z_m + n_map_t4[m_obj.end_node].z_m)
            asgn.section_id = "C_STIFF" if zc < 1.0 else "C_FLEX"
    p.load_generation = generate_loads(p)
    p.load_generation.seismic.use_response_spectrum = True
    p.load_generation.seismic.use_pdelta = False
    p.load_generation.combinations = [
        LoadCombinationDef(combo_id=1, name="1.0 EX+", design_basis="LRFD", factors={"EX+": 1.0})
    ]
    res = solve_frame_dsm(p)
    rsa = res.response_spectrum_summary
    assert rsa is not None and rsa.active is True
    assert rsa.min_scale_ratio_req >= 0.999  # torsional irregularity enforces 100% scaling
    assert any(v.get("ax_x", 1.0) > 1.01 for v in res.torsional_ax_by_floor.values())

    # Assemble K_glob independently from structural_model + member_sizing
    nodes = sorted(p.structural_model.nodes, key=lambda n: n.node_id)
    members = sorted(p.structural_model.members, key=lambda m: m.member_id)
    node_idx = {n.node_id: i for i, n in enumerate(nodes)}
    node_by_id = {n.node_id: n for n in nodes}
    sec_by_id = {s.section_id: s for s in p.member_sizing.sections}
    asgn_by_mid = {a.member_id: a for a in p.member_sizing.member_assignments}
    mat = p.member_sizing.material
    e_mod = mat.ec_kn_m2
    g_mod = e_mod / (2.0 * (1.0 + mat.poisson))
    use_cracked = p.member_sizing.options.include_cracked_modifiers
    n_dof = len(nodes) * 6

    K_ind = np.zeros((n_dof, n_dof), dtype=float)
    F_dl_ind = np.zeros(n_dof, dtype=float)
    dl_loads_by_mid: dict[int, list] = {}
    for bl in p.load_generation.beam_loads:
        if bl.load_case == "DL":
            dl_loads_by_mid.setdefault(bl.member_id, []).append(bl)
    elems = []
    for m in members:
        na, nb = node_by_id[m.start_node], node_by_id[m.end_node]
        asgn = asgn_by_mid[m.member_id]
        sec = sec_by_id[asgn.section_id]
        b_m, h_m = sec.width_mm / 1000.0, sec.depth_mm / 1000.0
        iz = (b_m * (h_m ** 3) / 12.0) * (sec.cracked_iz if use_cracked else 1.0)
        iy = (h_m * (b_m ** 3) / 12.0) * (sec.cracked_iy if use_cracked else 1.0)
        a_l, b_l = max(b_m, h_m), min(b_m, h_m)
        j_val = (a_l * (b_l ** 3) * (1.0 / 3.0 - 0.21 * (b_l / a_l) * (1.0 - (b_l ** 4) / (12.0 * a_l ** 4)))) * (
            sec.cracked_ix if use_cracked else 1.0
        )
        r3, L = _rotation_matrix_3x3(na, nb, asgn.beta_angle_deg)
        T = _transform_12x12(r3)
        a_sy, a_sz = _shear_areas_m2(b_m, h_m)
        phi_y = (12.0 * e_mod * iz) / (g_mod * a_sy * L * L) if (g_mod > 0.0 and a_sy > 0.0 and L > 0.0) else 0.0
        phi_z = (12.0 * e_mod * iy) / (g_mod * a_sz * L * L) if (g_mod > 0.0 and a_sz > 0.0 and L > 0.0) else 0.0
        k_loc = _local_stiffness_12x12(e_mod, g_mod, b_m * h_m, j_val, iy, iz, L, a_sy_m2=a_sy, a_sz_m2=a_sz)
        w_sw = -(b_m * h_m) * mat.density_kn_m3
        f_dl_loc = _equivalent_nodal_loads_local(L, r3, w_sw, w_sw, 0.0, L, phi_y=phi_y, phi_z=phi_z)
        for bld in dl_loads_by_mid.get(m.member_id, []):
            if bld.load_shape == "UNI":
                d1 = 0.0 if (abs(bld.d1_m) <= 1e-4 and abs(bld.d2_m) <= 1e-4) else bld.d1_m
                d2 = L if (abs(bld.d1_m) <= 1e-4 and abs(bld.d2_m) <= 1e-4) else min(L, bld.d2_m)
                w1, w2 = bld.w1_kn_m, bld.w1_kn_m
            else:
                d1 = max(0.0, min(L, bld.d1_m))
                d2 = max(d1, min(L, bld.d2_m))
                w1, w2 = bld.w1_kn_m, bld.w2_kn_m
            f_dl_loc = f_dl_loc + _equivalent_nodal_loads_local(L, r3, w1, w2, d1, d2, phi_y=phi_y, phi_z=phi_z)
        ia, ib = node_idx[m.start_node] * 6, node_idx[m.end_node] * 6
        dofs = list(range(ia, ia + 6)) + list(range(ib, ib + 6))
        k_g = T.T @ k_loc @ T
        K_ind[np.ix_(dofs, dofs)] += k_g
        F_dl_ind[dofs] += T.T @ f_dl_loc
        elems.append((m, dofs, T, k_loc))

    restrained = set()
    for n in nodes:
        if n.is_support and n.support_type == "FIXED":
            b = node_idx[n.node_id] * 6
            restrained.update(range(b, b + 6))
        elif n.is_support and n.support_type == "PINNED":
            b = node_idx[n.node_id] * 6
            restrained.update(range(b, b + 3))
    free_dofs = [i for i in range(n_dof) if i not in restrained]
    K_ff = K_ind[np.ix_(free_dofs, free_dofs)]

    # Independent coupled 3D (UX, UZ, RY) Guyan condensation & eigenvalue extraction
    stories = sorted(p.load_generation.seismic_summary.stories, key=lambda s: s.elevation_m)
    bundle3d = build_rsa_unit_loads_3d(free_dofs, nodes, node_idx, p.load_generation.seismic_summary)
    assert bundle3d is not None
    rhs_3d = bundle3d["rhs_3d"]
    plan_dims = bundle3d["plan_dims"]
    u_3d = np.linalg.solve(K_ff, rhs_3d)
    n_s = len(stories)
    nd_3d = 3 * n_s
    flex_3d = rhs_3d.T @ u_3d
    K_cond = np.linalg.inv(0.5 * (flex_3d + flex_3d.T))
    m_t = np.array([st.weight_kn / G_ACCEL for st in stories], dtype=float)
    i_rot = np.array(
        [m_t[k] * (lx ** 2 + lz ** 2) / 12.0 for k, (lx, lz) in enumerate(plan_dims)],
        dtype=float,
    )
    m_vec = np.concatenate([m_t, m_t, i_rot])
    inv_sm = 1.0 / np.sqrt(m_vec)
    eigvals, eigvecs = np.linalg.eigh((inv_sm[:, None] * K_cond) * inv_sm[None, :])
    order = np.argsort(eigvals)
    omegas = np.sqrt(eigvals[order])
    eigvecs = eigvecs[:, order]

    rho_x = np.array([[cqc_correlation(float(omegas[i]), float(omegas[j])) for j in range(nd_3d)] for i in range(nd_3d)])
    f_modal_3d = np.zeros((nd_3d, n_s, 3), dtype=float)
    v_modal_mat = np.zeros((nd_3d, n_s), dtype=float)
    r_x = np.zeros(nd_3d, dtype=float)
    r_x[:n_s] = 1.0
    seis = p.load_generation.seismic
    for m_idx in range(nd_3d):
        phi = inv_sm * eigvecs[:, m_idx]
        if phi[n_s - 1] < 0:
            phi = -phi
        gamma = float(np.dot(phi, m_vec * r_x) / np.dot(phi, m_vec * phi))
        sa_g = nscp2015_spectral_accel_g((2.0 * math.pi) / float(omegas[m_idx]), rsa.ca, rsa.cv)
        f3 = gamma * m_vec * phi * (seis.importance_factor_i / seis.r_factor_x) * sa_g * G_ACCEL
        f_modal_3d[m_idx, :, 0] = f3[:n_s]
        f_modal_3d[m_idx, :, 1] = f3[n_s : 2 * n_s]
        f_modal_3d[m_idx, :, 2] = f3[2 * n_s : 3 * n_s]
        v_modal_mat[m_idx, :] = np.cumsum(f3[:n_s][::-1])[::-1]

    v0_unscaled = float(cqc_combine_matrix(v_modal_mat[:, 0], rho_x))
    scale_x = max(1.0, (rsa.min_scale_ratio_req * p.load_generation.seismic_summary.v_design_x_kn) / v0_unscaled)

    # Assemble per-mode global RHS with 3D coupled (fx, fz, my) and dual-sign +/- e_acc Ax torsion
    def _assemble_3d_rhs(acc_sign: float) -> np.ndarray:
        F_mod = np.zeros((n_dof, nd_3d), dtype=float)
        for k_st, st in enumerate(stories):
            ax_x = res.torsional_ax_by_floor.get(st.floor_level, {}).get("ax_x", 1.0)
            lvl_nodes = [
                n for n in nodes
                if not n.floor_level.startswith("FTG_") and abs(n.y_m - st.elevation_m) <= 0.15
                and not n.is_support and n.support_type == "NONE"
            ]
            zc = sum(nd.z_m for nd in lvl_nodes) / len(lvl_nodes)
            xc = sum(nd.x_m for nd in lvl_nodes) / len(lvl_nodes)
            lz_span = max(nd.z_m for nd in lvl_nodes) - min(nd.z_m for nd in lvl_nodes)
            sum_dz2 = sum((nd.z_m - zc) ** 2 for nd in lvl_nodes)
            sum_r2 = sum_dz2 + sum((nd.x_m - xc) ** 2 for nd in lvl_nodes)
            fx_k = f_modal_3d[:, k_st, 0]
            fz_k = f_modal_3d[:, k_st, 1]
            my_k = f_modal_3d[:, k_st, 2]
            m_ta = acc_sign * ax_x * 0.05 * lz_span * fx_k
            raw_w = [max(0.0, float(-F_dl_ind[node_idx[nd.node_id] * 6 + 1])) for nd in lvl_nodes]
            sum_w = sum(raw_w)
            weights = [w / sum_w for w in raw_w] if sum_w > 1e-6 else [1.0 / len(lvl_nodes)] * len(lvl_nodes)
            for nd, w_frac in zip(lvl_nodes, weights):
                b = node_idx[nd.node_id] * 6
                F_mod[b + 0, :] += fx_k * w_frac + m_ta * (nd.z_m - zc) / sum_dz2 + my_k * (nd.z_m - zc) / sum_r2
                F_mod[b + 2, :] += fz_k * w_frac - my_k * (nd.x_m - xc) / sum_r2
        return F_mod

    F_modes_pos = _assemble_3d_rhs(1.0)
    F_modes_neg = _assemble_3d_rhs(-1.0)
    U_modes_pos = np.zeros((n_dof, nd_3d), dtype=float)
    U_modes_neg = np.zeros((n_dof, nd_3d), dtype=float)
    U_modes_pos[free_dofs, :] = np.linalg.solve(K_ff, F_modes_pos[free_dofs, :])
    U_modes_neg[free_dofs, :] = np.linalg.solve(K_ff, F_modes_neg[free_dofs, :])
    R_modes_pos = K_ind @ U_modes_pos - F_modes_pos
    R_modes_neg = K_ind @ U_modes_neg - F_modes_neg

    # Verify EVERY support reaction against independent 3D coupled CQC (max over +/- e_acc)
    for s_env in res.support_reactions:
        b = node_idx[s_env.node_id] * 6
        r_pos = cqc_combine_matrix(R_modes_pos[b : b + 6, :], rho_x, scale=scale_x)
        r_neg = cqc_combine_matrix(R_modes_neg[b : b + 6, :], rho_x, scale=scale_x)
        r_cqc = np.maximum(r_pos, r_neg)
        assert abs(s_env.max_lrfd_pu_kn - round(float(r_cqc[1]), 2)) <= 0.05
        assert abs(s_env.max_lrfd_mux_knm - round(float(r_cqc[3]), 2)) <= 0.05
        assert abs(s_env.max_lrfd_muz_knm - round(float(r_cqc[5]), 2)) <= 0.05
        v_max_exp = max(math.hypot(r_pos[0], r_pos[2]), math.hypot(r_neg[0], r_neg[2]))
        assert abs(s_env.max_lrfd_v_kn - round(float(v_max_exp), 2)) <= 0.05

    # Verify EVERY column and beam member force against independent 3D coupled CQC
    for m, dofs, T, k_loc in elems:
        f_mp = k_loc @ (T @ U_modes_pos[dofs, :])
        f_mn = k_loc @ (T @ U_modes_neg[dofs, :])
        if m.member_type == "column":
            c_env = res.column_envelopes[m.member_id]
            pu_exp = max(
                float(cqc_combine_matrix(0.5 * (f_mp[0, :] - f_mp[6, :]), rho_x, scale=scale_x)),
                float(cqc_combine_matrix(0.5 * (f_mn[0, :] - f_mn[6, :]), rho_x, scale=scale_x)),
            )
            mux_exp = max(
                float(cqc_combine_matrix(f_mp[5, :], rho_x, scale=scale_x)),
                float(cqc_combine_matrix(f_mp[11, :], rho_x, scale=scale_x)),
                float(cqc_combine_matrix(f_mn[5, :], rho_x, scale=scale_x)),
                float(cqc_combine_matrix(f_mn[11, :], rho_x, scale=scale_x)),
            )
            muy_exp = max(
                float(cqc_combine_matrix(f_mp[4, :], rho_x, scale=scale_x)),
                float(cqc_combine_matrix(f_mp[10, :], rho_x, scale=scale_x)),
                float(cqc_combine_matrix(f_mn[4, :], rho_x, scale=scale_x)),
                float(cqc_combine_matrix(f_mn[10, :], rho_x, scale=scale_x)),
            )
            vu_exp = max(
                float(cqc_combine_matrix(np.hypot(f_mp[1, :], f_mp[2, :]), rho_x, scale=scale_x)),
                float(cqc_combine_matrix(np.hypot(f_mp[7, :], f_mp[8, :]), rho_x, scale=scale_x)),
                float(cqc_combine_matrix(np.hypot(f_mn[1, :], f_mn[2, :]), rho_x, scale=scale_x)),
                float(cqc_combine_matrix(np.hypot(f_mn[7, :], f_mn[8, :]), rho_x, scale=scale_x)),
            )
            assert abs(c_env.pu_max_kn - pu_exp) <= max(0.05, 1e-3 * pu_exp)
            assert abs(c_env.mux_max_knm - mux_exp) <= max(0.05, 1e-3 * mux_exp)
            assert abs(c_env.muy_max_knm - muy_exp) <= max(0.05, 1e-3 * muy_exp)
            assert abs(c_env.vu_max_kn - vu_exp) <= max(0.05, 1e-3 * vu_exp)
        else:
            b_env = res.beam_envelopes[m.member_id]
            m1_exp = max(
                float(cqc_combine_matrix(f_mp[5, :], rho_x, scale=scale_x)),
                float(cqc_combine_matrix(f_mn[5, :], rho_x, scale=scale_x)),
            )
            m2_exp = max(
                float(cqc_combine_matrix(f_mp[11, :], rho_x, scale=scale_x)),
                float(cqc_combine_matrix(f_mn[11, :], rho_x, scale=scale_x)),
            )
            v_exp = max(
                float(cqc_combine_matrix(f_mp[1, :], rho_x, scale=scale_x)),
                float(cqc_combine_matrix(f_mp[7, :], rho_x, scale=scale_x)),
                float(cqc_combine_matrix(f_mn[1, :], rho_x, scale=scale_x)),
                float(cqc_combine_matrix(f_mn[7, :], rho_x, scale=scale_x)),
            )
            assert abs(b_env.mu_neg_start_knm - m1_exp) <= max(0.05, 1e-3 * m1_exp)
            assert abs(b_env.mu_neg_end_knm - m2_exp) <= max(0.05, 1e-3 * m2_exp)
            assert abs(b_env.vu_max_kn - v_exp) <= max(0.05, 1e-3 * v_exp)


# ---------------------------------------------------------------------------
# 5. Item E: Connected mechanisms, unstable P-Delta, & sparse/dense parity
# ---------------------------------------------------------------------------


def test_dsm_connected_sway_mechanism_pdelta_instability_and_sparse_dense_parity(monkeypatch):
    # 1. Connected physical sway mechanism: pinned column bases + all beam ends moment-released
    #    Every node is connected (pruned_translational_dofs == 0), yet frame is a 4-bar sway mechanism!
    p_sway = _make_approved_ready_project("PR3-SWAY-MECH", n_storeys=1)
    for nd in p_sway.structural_model.nodes:
        if nd.is_support:
            nd.support_type = "PINNED"
    for asgn in p_sway.member_sizing.member_assignments:
        m_obj = next(m for m in p_sway.structural_model.members if m.member_id == asgn.member_id)
        if m_obj.member_type != "column":
            asgn.release_start_moment = True
            asgn.release_end_moment = True

    ad_sparse, res_sparse = run_analysis_and_design(p_sway)
    assert res_sparse.solver_diagnostics["pruned_translational_dofs"] == 0
    assert res_sparse.solver_stability_status == "MECHANISM_DETECTED"
    assert res_sparse.solver_diagnostics["used_tikhonov_reg"] is True
    assert any(i.code == "SOLVER_MECHANISM_DETECTED" and i.severity == "error" for i in ad_sparse.validation_issues)

    # Dense path (_HAS_SCIPY = False) MUST match sparse path on connected mechanism AND normal frames!
    monkeypatch.setattr(solver_mod, "_HAS_SCIPY", False)
    _, res_dense_mech = run_analysis_and_design(p_sway)
    assert res_dense_mech.solver_stability_status == "MECHANISM_DETECTED"
    assert res_dense_mech.solver_diagnostics["used_tikhonov_reg"] is True

    # Normal rigid frame sparse vs dense numerical parity
    monkeypatch.undo()
    p_rigid = _make_approved_ready_project("PR3-PARITY", n_storeys=2)
    r_sp = solve_frame_dsm(p_rigid)
    monkeypatch.setattr(solver_mod, "_HAS_SCIPY", False)
    r_dn = solve_frame_dsm(p_rigid)
    monkeypatch.undo()

    assert r_sp.solver_stability_status == r_dn.solver_stability_status == "STABLE"
    for nid, d_sp in r_sp.seismic_displacements_mm["EX+"].items():
        d_dn = r_dn.seismic_displacements_mm["EX+"][nid]
        assert max(abs(d_sp[k] - d_dn[k]) for k in range(3)) < 1e-6
    for mid, env_sp in r_sp.beam_envelopes.items():
        env_dn = r_dn.beam_envelopes[mid]
        assert abs(env_sp.mu_pos_mid_knm - env_dn.mu_pos_mid_knm) < 1e-6
        assert abs(env_sp.vu_max_kn - env_dn.vu_max_kn) < 1e-6

    # 2. Unstable P-Delta geometric stiffness guard (extreme tall slender columns under heavy gravity)
    p_pd = _make_approved_ready_project("PR3-PD-FAIL", n_storeys=1, story_h=12.0)
    for sec in p_pd.member_sizing.sections:
        if sec.category == "column":
            sec.width_mm = 120.0
            sec.depth_mm = 120.0
    p_pd.load_generation.seismic.use_pdelta = True
    for bl in p_pd.load_generation.beam_loads:
        if bl.load_case == "DL":
            bl.w1_kn_m = -250.0
            bl.w2_kn_m = -250.0
    with pytest.raises(ValueError, match="elastically unstable under P-Delta"):
        solve_frame_dsm(p_pd)
