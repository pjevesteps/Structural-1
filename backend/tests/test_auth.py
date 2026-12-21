from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient
from pydantic import ValidationError
import pytest
from starlette.requests import Request

from backend.app.auth import (
    SESSION_COOKIE_NAME,
    create_session_token,
    hash_password,
    is_hashed_passwords_required,
    is_secure_request,
    reset_login_rate_limiter,
    verify_session_token,
)
from backend.app.main import app
from backend.app.models import ProjectInfo, ProjectMaterialProperties


@pytest.fixture(autouse=True)
def _clean_rate_limiter():
    reset_login_rate_limiter()
    yield
    reset_login_rate_limiter()


def _sample_project(pid: str, name: str) -> dict:
    return {
        "project_info": {
            "project_id": pid,
            "project_name": name,
            "location": "Manila, Philippines",
            "design_code": "NSCP 2015",
            "materials": {
                "fc_mpa": 28.0,
                "fy_mpa": 415.0,
                "concrete_density_kn_m3": 23.54,
            },
        },
        "levels": [{"id": "BASE", "elevation_m": 0.0}],
        "columns": [],
    }


def test_auth_disabled_keeps_api_open_with_existing_data_dir_layout(tmp_path, monkeypatch):
    vol = tmp_path / "open_vol"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "false")

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json() == {"auth_enabled": False, "authenticated": False, "username": None, "role": "engineer"}
        assert "no-store" in (me.headers.get("cache-control") or "")

        r_save = client.post("/api/projects", json=_sample_project("LOCAL-01", "Local Open Project"))
        assert r_save.status_code == 200
        assert (vol / "projects" / "LOCAL-01.json").is_file()
        assert not (vol / "users").exists()

        r_list = client.get("/api/projects")
        assert r_list.status_code == 200
        assert any(p["project_id"] == "LOCAL-01" for p in r_list.json())


def test_auth_enabled_gates_api_and_isolates_per_user_storage(tmp_path, monkeypatch):
    vol = tmp_path / "beta_vol"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-secret-key-0123456789abcdef")
    monkeypatch.setenv("BETA_USERS", "Alice:alicepass, bob : bobpass, bad user:x, malformed")
    monkeypatch.setenv("AUTH_ROLES", "alice:engineer,paul:engineer")
    monkeypatch.setenv("BOT_API_KEY", "super-bot-key-xyz")
    monkeypatch.setenv("BOT_API_USER", "Paul")

    with TestClient(app, headers={"Origin": "http://testserver"}) as anon:
        # 1. Public routes remain accessible when AUTH_ENABLED=true
        h = anon.get("/api/health")
        assert h.status_code == 200
        me_anon = anon.get("/api/auth/me")
        assert me_anon.status_code == 200
        assert me_anon.json() == {"auth_enabled": True, "authenticated": False, "username": None, "role": None}
        assert "no-store" in (me_anon.headers.get("cache-control") or "")

        # OPTIONS preflight is never blocked with 401
        opt = anon.options(
            "/api/projects",
            headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "GET"},
        )
        assert opt.status_code != 401

        # Unauthenticated /api/projects returns 401 JSON
        r_unauth = anon.get("/api/projects")
        assert r_unauth.status_code == 401
        assert r_unauth.json()["detail"] == "Authentication required"

        # Bad login returns 401
        r_bad_login = anon.post("/api/auth/login", json={"username": "alice", "password": "wrong"})
        assert r_bad_login.status_code == 401

    # 2. Login as Alice (case-insensitive username) -> creates project under DATA_DIR/users/alice/
    with TestClient(app, headers={"Origin": "http://testserver"}) as alice_client:
        r_alice_login = alice_client.post(
            "/api/auth/login", json={"username": "ALICE", "password": "alicepass"}
        )
        assert r_alice_login.status_code == 200
        assert r_alice_login.json() == {"status": "ok", "username": "alice"}
        assert SESSION_COOKIE_NAME in alice_client.cookies

        me_alice = alice_client.get("/api/auth/me")
        assert me_alice.json() == {"auth_enabled": True, "authenticated": True, "username": "alice", "role": "engineer"}

        r_alice_save = alice_client.post(
            "/api/projects", json=_sample_project("ALICE-01", "Alice Tower")
        )
        assert r_alice_save.status_code == 200
        assert (vol / "users" / "alice" / "projects" / "ALICE-01.json").is_file()
        assert not (vol / "projects" / "ALICE-01.json").exists()

        # 3. Login as Bob -> cannot see or access Alice's project
        with TestClient(app, headers={"Origin": "http://testserver"}) as bob_client:
            r_bob_login = bob_client.post("/api/auth/login", json={"username": "bob", "password": "bobpass"})
            assert r_bob_login.status_code == 200

            bob_list = bob_client.get("/api/projects")
            assert bob_list.status_code == 200
            assert bob_list.json() == []
            assert bob_client.get("/api/projects/ALICE-01").status_code == 404

        # 4. Expired or tampered sao_session cookie rejected with 401
        expired_tok = create_session_token("alice", ttl_seconds=-10, now=time.time())
        with TestClient(app, headers={"Origin": "http://testserver"}) as exp_client:
            exp_client.cookies.set(SESSION_COOKIE_NAME, expired_tok)
            assert exp_client.get("/api/projects").status_code == 401

        valid_tok = create_session_token("alice")
        tampered_tok = valid_tok[:-4] + ("0000" if not valid_tok.endswith("0000") else "ffff")
        with TestClient(app, headers={"Origin": "http://testserver"}) as tamp_client:
            tamp_client.cookies.set(SESSION_COOKIE_NAME, tampered_tok)
            assert tamp_client.get("/api/projects").status_code == 401

        # 5. Valid X-API-Key authenticates as BOT_API_USER ('paul') without browser cookie
        with TestClient(app, headers={"Origin": "http://testserver"}) as bot_client:
            r_bot_me = bot_client.get("/api/auth/me", headers={"X-API-Key": "super-bot-key-xyz"})
            assert r_bot_me.status_code == 200
            assert r_bot_me.json() == {"auth_enabled": True, "authenticated": True, "username": "paul", "role": "engineer"}

            r_bot_save = bot_client.post(
                "/api/projects",
                headers={"X-API-Key": "super-bot-key-xyz"},
                json=_sample_project("BOT-01", "Bot Building"),
            )
            assert r_bot_save.status_code == 200
            assert (vol / "users" / "paul" / "projects" / "BOT-01.json").is_file()

        # Logout clears cookie
        r_out = alice_client.post("/api/auth/logout")
        assert r_out.status_code == 200
        assert alice_client.get("/api/projects").status_code == 401


def test_auth_enabled_unmapped_user_defaults_to_viewer_and_blocked_from_approval(tmp_path, monkeypatch):
    vol = tmp_path / "rbac_default_vol"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "test-secret-key-0123456789abcdef")
    monkeypatch.setenv("BETA_USERS", "carol:carolpass")
    monkeypatch.delenv("AUTH_ROLES", raising=False)

    with TestClient(app, headers={"Origin": "http://testserver"}) as carol_client:
        r_login = carol_client.post("/api/auth/login", json={"username": "carol", "password": "carolpass"})
        assert r_login.status_code == 200

        me = carol_client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json() == {"auth_enabled": True, "authenticated": True, "username": "carol", "role": "viewer"}

        r_save = carol_client.post("/api/projects", json=_sample_project("VIEWER-01", "Viewer Project"))
        assert r_save.status_code == 403
        assert "viewer" in r_save.json()["detail"].lower()

        r_approve = carol_client.post("/api/projects/VIEWER-01/design/approve")
        assert r_approve.status_code == 403
        assert "viewer" in r_approve.json()["detail"].lower()


def test_production_auth_fail_closed_startup(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "prod_vol"))
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("AUTH_ENABLED", "false")
    monkeypatch.delenv("AUTH_SECRET", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)

    with pytest.raises(RuntimeError, match="AUTH_ENABLED"):
        with TestClient(app, headers={"Origin": "http://testserver"}):
            pass

    # Missing AUTH_SECRET on Railway
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.setenv("RAILWAY_ENVIRONMENT", "production")
    monkeypatch.setenv("AUTH_ENABLED", "true")
    with pytest.raises(RuntimeError, match="AUTH_SECRET"):
        with TestClient(app, headers={"Origin": "http://testserver"}):
            pass

    # Short / weak AUTH_SECRET
    monkeypatch.setenv("AUTH_SECRET", "short-secret")
    with pytest.raises(RuntimeError, match="AUTH_SECRET"):
        with TestClient(app, headers={"Origin": "http://testserver"}):
            pass

    # Low-entropy placeholder secret
    monkeypatch.setenv("AUTH_SECRET", "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa")
    with pytest.raises(RuntimeError, match="AUTH_SECRET"):
        with TestClient(app, headers={"Origin": "http://testserver"}):
            pass

    # Strong persistent secret allows startup cleanly
    monkeypatch.setenv("AUTH_SECRET", "prod-persistent-secret-key-9876543210-alpha")
    monkeypatch.delenv("AUTH_REQUIRE_HASHED_PASSWORDS", raising=False)
    monkeypatch.delenv("BETA_USERS", raising=False)
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        assert client.get("/api/health").status_code == 200

    # Production defaults AUTH_REQUIRE_HASHED_PASSWORDS to True unless explicitly disabled
    assert is_hashed_passwords_required() is True
    monkeypatch.setenv("BETA_USERS", "alice:plaintext-legacy-pass")
    with pytest.raises(RuntimeError, match="AUTH_REQUIRE_HASHED_PASSWORDS"):
        with TestClient(app, headers={"Origin": "http://testserver"}):
            pass

    # Explicit opt-out allows legacy plaintext BETA_USERS
    monkeypatch.setenv("AUTH_REQUIRE_HASHED_PASSWORDS", "false")
    assert is_hashed_passwords_required() is False
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        assert client.get("/api/health").status_code == 200

    # With scrypt-hashed BETA_USERS, production startup succeeds with default setting
    monkeypatch.delenv("AUTH_REQUIRE_HASHED_PASSWORDS", raising=False)
    monkeypatch.setenv("BETA_USERS", f"alice:{hash_password('prod-strong-pass-123')}")
    assert is_hashed_passwords_required() is True
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        assert client.get("/api/health").status_code == 200

    # Local/non-production environments keep AUTH_REQUIRE_HASHED_PASSWORDS defaulting to False
    monkeypatch.delenv("APP_ENV", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT", raising=False)
    monkeypatch.delenv("RAILWAY_ENVIRONMENT_NAME", raising=False)
    assert is_hashed_passwords_required() is False


def test_csrf_protection_blocks_cross_origin_cookie_mutations(tmp_path, monkeypatch):
    vol = tmp_path / "csrf_vol"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "csrf-test-secret-key-0123456789abcdef")
    monkeypatch.setenv("BETA_USERS", "alice:alicepass")
    monkeypatch.setenv("AUTH_ROLES", "alice:engineer,paul:engineer")
    monkeypatch.setenv("BOT_API_KEY", "bot-api-key-csrf")
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:5173")

    with TestClient(app) as alice:
        assert alice.post("/api/auth/login", headers={"Origin": "http://testserver"}, json={"username": "alice", "password": "alicepass"}).status_code == 200

        # Cross-origin Origin rejected
        r_bad_origin = alice.post(
            "/api/projects",
            headers={"Origin": "https://evil.example"},
            json=_sample_project("CSRF-1", "Blocked Origin"),
        )
        assert r_bad_origin.status_code == 403
        assert "csrf" in r_bad_origin.json()["detail"].lower()

        # Null Origin rejected
        assert (
            alice.post(
                "/api/projects",
                headers={"Origin": "null"},
                json=_sample_project("CSRF-2", "Null Origin"),
            ).status_code
            == 403
        )

        # Cross-origin Referer without Origin rejected
        assert (
            alice.post(
                "/api/projects",
                headers={"Referer": "https://evil.example/form.html"},
                json=_sample_project("CSRF-3", "Bad Referer"),
            ).status_code
            == 403
        )

        # Sec-Fetch-Site: cross-site rejected even without Origin/Referer
        assert (
            alice.post(
                "/api/projects",
                headers={"Sec-Fetch-Site": "cross-site"},
                json=_sample_project("CSRF-4", "Cross Site"),
            ).status_code
            == 403
        )

        # Logout also blocks cross-origin cookie CSRF
        assert alice.post("/api/auth/logout", headers={"Origin": "https://evil.example"}).status_code == 403

        # Allowed CORS dev origin succeeds
        assert (
            alice.post(
                "/api/projects",
                headers={"Origin": "http://localhost:5173"},
                json=_sample_project("CSRF-OK-1", "Allowed Dev"),
            ).status_code
            == 200
        )

        # Forwarded HTTPS proxy origin matching self-origin succeeds (when peer is a trusted proxy)
        monkeypatch.setenv("TRUSTED_PROXY_IPS", "testclient")
        assert (
            alice.post(
                "/api/projects",
                headers={
                    "X-Forwarded-Proto": "https",
                    "X-Forwarded-Host": "aseo.up.railway.app",
                    "Origin": "https://aseo.up.railway.app",
                },
                json=_sample_project("CSRF-OK-2", "Proxy Same Origin"),
            ).status_code
            == 200
        )

    # Machine-to-machine X-API-Key requests are exempt from browser CSRF origin checks
    with TestClient(app, headers={"Origin": "http://testserver"}) as bot:
        r_bot = bot.post(
            "/api/projects",
            headers={"X-API-Key": "bot-api-key-csrf", "Origin": "https://external-agent.local"},
            json=_sample_project("CSRF-BOT", "Bot OK"),
        )
        assert r_bot.status_code == 200


def test_login_rate_limiting_blocks_after_threshold(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "rate_vol"))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "rate-limit-secret-key-0123456789abcdef")
    monkeypatch.setenv("BETA_USERS", "alice:alicepass")
    monkeypatch.setenv("LOGIN_RATE_LIMIT_MAX", "3")
    monkeypatch.setenv("LOGIN_RATE_LIMIT_WINDOW_SEC", "60")
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "testclient")

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        attacker_hdr = {"X-Forwarded-For": "203.0.113.10"}
        for _ in range(3):
            r = client.post(
                "/api/auth/login",
                headers=attacker_hdr,
                json={"username": "alice", "password": "wrong"},
            )
            assert r.status_code == 401

        # 4th attempt is throttled even with valid password
        r_blocked = client.post(
            "/api/auth/login",
            headers=attacker_hdr,
            json={"username": "alice", "password": "alicepass"},
        )
        assert r_blocked.status_code == 429
        assert int(r_blocked.headers["retry-after"]) >= 1

        # Another IP can still log in cleanly and clears its own failure counter
        other_hdr = {"X-Forwarded-For": "198.51.100.25"}
        assert (
            client.post(
                "/api/auth/login",
                headers=other_hdr,
                json={"username": "alice", "password": "wrong"},
            ).status_code
            == 401
        )
        assert (
            client.post(
                "/api/auth/login",
                headers=other_hdr,
                json={"username": "alice", "password": "alicepass"},
            ).status_code
            == 200
        )


def test_multi_user_isolation_protects_same_project_id_and_delete(tmp_path, monkeypatch):
    vol = tmp_path / "multi_vol"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "multi-user-secret-key-0123456789abcdef")
    monkeypatch.setenv("BETA_USERS", "alice:alicepass,bob:bobpass")
    monkeypatch.setenv("AUTH_ROLES", "alice:engineer,bob:engineer")

    with TestClient(app, headers={"Origin": "http://testserver"}) as alice, TestClient(app, headers={"Origin": "http://testserver"}) as bob:
        assert alice.post("/api/auth/login", json={"username": "alice", "password": "alicepass"}).status_code == 200
        assert bob.post("/api/auth/login", json={"username": "bob", "password": "bobpass"}).status_code == 200

        assert alice.post("/api/projects", json=_sample_project("SHARED-ID", "Alice Original")).status_code == 200

        # Bob cannot read or delete Alice's project
        assert bob.get("/api/projects/SHARED-ID").status_code == 404
        assert bob.delete("/api/projects/SHARED-ID").status_code == 404

        # Bob saving SHARED-ID only writes to Bob's namespace and leaves Alice's untouched
        assert bob.post("/api/projects", json=_sample_project("SHARED-ID", "Bob Separate")).status_code == 200
        assert alice.get("/api/projects/SHARED-ID").json()["project_info"]["project_name"] == "Alice Original"
        assert bob.get("/api/projects/SHARED-ID").json()["project_info"]["project_name"] == "Bob Separate"


def test_project_save_invalidates_stale_approval_on_engineering_input_change(tmp_path, monkeypatch):
    from backend.app import storage
    from backend.app.design.auto_resolve import AutoResolveRequest, run_auto_resolve
    from backend.app.geometry.generator import generate_structural_model
    from backend.app.loads.engine import generate_loads
    from backend.app.models import Column, GridLine, Grids, Level, ProjectInfo, ProjectMaterialProperties, ProjectState
    from backend.app.sizing.engine import auto_size_members
    from backend.app.design.rc_design import run_analysis_and_design

    monkeypatch.setattr(storage, "DATA_DIR", tmp_path / "fp_vol" / "projects")
    monkeypatch.setenv("AUTH_ENABLED", "false")

    levels = [Level(id="GF", elevation_m=0.0), Level(id="2F", elevation_m=3.2)]
    grids = Grids(
        x_grids=[GridLine(label="A", coord_m=0.0), GridLine(label="B", coord_m=4.5)],
        y_grids=[GridLine(label="1", coord_m=0.0), GridLine(label="2", coord_m=4.0)],
    )
    cols = [
        Column(id="C-A1", grid="A-1", floor_level="GF", x_m=0.0, y_m=0.0, width_mm=400, depth_mm=400),
        Column(id="C-B1", grid="B-1", floor_level="GF", x_m=4.5, y_m=0.0, width_mm=400, depth_mm=400),
        Column(id="C-A2", grid="A-2", floor_level="GF", x_m=0.0, y_m=4.0, width_mm=400, depth_mm=400),
        Column(id="C-B2", grid="B-2", floor_level="GF", x_m=4.5, y_m=4.0, width_mm=400, depth_mm=400),
    ]
    p = ProjectState(
        project_info=ProjectInfo(
            project_id="LOCAL-FP",
            project_name="Fingerprint Building",
            location="Manila, Philippines",
            design_code="NSCP 2015",
            materials=ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=23.54),
        ),
        levels=levels,
        grids=grids,
        columns=cols,
    )
    p.structural_model = generate_structural_model(p)
    p.member_sizing = auto_size_members(p)
    p.load_generation = generate_loads(p)
    p.analysis_design, _ = run_analysis_and_design(p)
    res = run_auto_resolve(p, AutoResolveRequest(max_iterations=6))
    assert res.converged is True
    storage.save_project(p)

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        # New project spoofing engineer_approved=True is stripped on creation
        spoofed = _sample_project("SPOOF-APP", "Spoofed Project")
        spoofed["analysis_design"] = {"engineer_approved": True}
        assert client.post("/api/projects", json=spoofed).status_code == 200
        assert client.get("/api/projects/SPOOF-APP").json()["analysis_design"]["engineer_approved"] is False

        # Approve clean project
        app_resp = client.post(
            "/api/projects/LOCAL-FP/design/approve",
            json={"allow_unverified_override": True, "override_reason": "Unit test approval fingerprint check"},
        )
        assert app_resp.status_code == 200, app_resp.text
        approved_ad = app_resp.json()
        assert approved_ad["engineer_approved"] is True
        fp = approved_ad["approved_input_fingerprint"]
        assert isinstance(fp, str) and len(fp) == 64

        # Non-engineering metadata edit preserves approval
        proj_json = client.get("/api/projects/LOCAL-FP").json()
        proj_json["project_info"]["project_name"] = "Fingerprint Building Renamed"
        proj_json["project_info"]["location"] = "Cebu City"
        assert client.post("/api/projects", json=proj_json).status_code == 200
        after_meta = client.get("/api/projects/LOCAL-FP").json()["analysis_design"]
        assert after_meta["engineer_approved"] is True
        assert after_meta["approved_input_fingerprint"] == fp

        # Engineering input change invalidates approval cleanly
        proj_changed = client.get("/api/projects/LOCAL-FP").json()
        proj_changed["analysis_design"]["params"]["soil_bearing_qa_kpa"] = 275.0
        assert client.post("/api/projects", json=proj_changed).status_code == 200
        after_eng = client.get("/api/projects/LOCAL-FP").json()["analysis_design"]
        assert after_eng["engineer_approved"] is False
        assert after_eng["approved_at"] is None
        assert after_eng["approved_input_fingerprint"] is None


def test_spoofed_xff_cannot_bypass_login_rate_limit(tmp_path, monkeypatch):
    """BE-01: Untrusted peer cannot spoof X-Forwarded-For to bypass login throttling."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "spoof_rl"))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "spoof-rl-secret-key-0123456789abcdef")
    monkeypatch.setenv("BETA_USERS", "alice:alicepass")
    monkeypatch.setenv("LOGIN_RATE_LIMIT_MAX", "2")
    monkeypatch.setenv("LOGIN_RATE_LIMIT_WINDOW_SEC", "60")
    monkeypatch.delenv("TRUSTED_PROXY_IPS", raising=False)

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        for i in range(2):
            r = client.post(
                "/api/auth/login",
                headers={"X-Forwarded-For": f"203.0.113.{10 + i}"},
                json={"username": "alice", "password": "wrong"},
            )
            assert r.status_code == 401
        r3 = client.post(
            "/api/auth/login",
            headers={"X-Forwarded-For": "198.51.100.99"},
            json={"username": "alice", "password": "alicepass"},
        )
        assert r3.status_code == 429


def test_cookie_mutation_without_origin_or_referer_rejected(tmp_path, monkeypatch):
    """BE-02: Cookie-authenticated state mutation without Origin or Referer fails closed with 403."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "csrf_fail_closed"))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "csrf-secret-key-0123456789abcdef01234")
    monkeypatch.setenv("BETA_USERS", "alice:alicepass")
    monkeypatch.setenv("AUTH_ROLES", "alice:engineer")

    with TestClient(app) as client:
        login = client.post(
            "/api/auth/login",
            headers={"Origin": "http://testserver"},
            json={"username": "alice", "password": "alicepass"},
        )
        assert login.status_code == 200
        # Omit Origin and Referer completely -> 403
        resp = client.post("/api/projects", json=_sample_project("CSRF-BLOCK", "No Origin"))
        assert resp.status_code == 403


def test_nan_or_inf_project_payload_rejected_422(tmp_path, monkeypatch):
    """BE-04: Non-finite floats in ProjectState sub-models are rejected with 422."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "nan_test"))
    monkeypatch.setenv("AUTH_ENABLED", "false")
    with TestClient(app) as client:
        raw_json = '{"project_info":{"project_id":"NAN-1","project_name":"NaN Test","location":"Manila","design_code":"NSCP 2015","materials":{"fc_mpa":NaN,"fy_mpa":415.0}},"levels":[],"grids":{"x_grids":[],"y_grids":[]},"columns":[]}'
        resp = client.post("/api/projects", content=raw_json, headers={"Content-Type": "application/json"})
        assert resp.status_code == 422


def test_project_info_rejects_invalid_project_id(tmp_path, monkeypatch):
    """BE-07: ProjectInfo validator rejects invalid path chars, whitespace, and reserved OS names cleanly with 422."""
    mats = ProjectMaterialProperties(fc_mpa=28.0, fy_mpa=415.0, concrete_density_kn_m3=24.0)
    for bad_id in ("../evil", "bad id", "a/b", "CON", "nul", "COM1", "lpt9", "bad.id"):
        with pytest.raises(ValidationError):
            ProjectInfo(project_id=bad_id, project_name="Invalid ID", materials=mats)

    ok = ProjectInfo(project_id="VALID_PROJ-01", project_name="Valid ID", materials=mats)
    assert ok.project_id == "VALID_PROJ-01"

    # Also verify FastAPI 422 handler serializes ValueError in exc.errors() via _sanitize_for_json cleanly
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "pid_val"))
    monkeypatch.setenv("AUTH_ENABLED", "false")
    with TestClient(app) as client:
        resp = client.post("/api/projects", json=_sample_project("CON", "Reserved Name"))
        assert resp.status_code == 422
        assert "detail" in resp.json()


def test_logout_revokes_session_token_across_restart(tmp_path, monkeypatch):
    """BE-03: Logging out persists token jti revocation in DATA_DIR and blocks replay even across client restarts."""
    vol = tmp_path / "logout_revoke"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "logout-revocation-secret-key-0123456789")
    monkeypatch.setenv("BETA_USERS", "alice:alicepass")
    monkeypatch.setenv("AUTH_ROLES", "alice:engineer")

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        login = client.post("/api/auth/login", json={"username": "alice", "password": "alicepass"})
        assert login.status_code == 200
        captured_token = client.cookies.get(SESSION_COOKIE_NAME)
        assert captured_token and len(captured_token.split("|")) == 4

        assert client.get("/api/auth/me").json()["authenticated"] is True
        assert client.get("/api/projects").status_code == 200

        logout = client.post("/api/auth/logout")
        assert logout.status_code == 200

    # Token is rejected by verify_session_token and persisted in revoked_tokens.json
    assert verify_session_token(captured_token) is None
    assert (vol / "revoked_tokens.json").is_file()

    # Replaying captured session cookie on a new TestClient fails closed
    with TestClient(app) as replay_client:
        replay_client.cookies.set(SESSION_COOKIE_NAME, captured_token)
        me = replay_client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["authenticated"] is False
        assert replay_client.get("/api/projects").status_code == 401


def test_is_secure_request_requires_trusted_proxy_for_xfp(monkeypatch):
    """BE-11: is_secure_request ignores X-Forwarded-Proto from untrusted peers."""
    def _make_req(scheme: str, client_host: str, xfp: str | None) -> Request:
        headers = [(b"host", b"example.com")]
        if xfp is not None:
            headers.append((b"x-forwarded-proto", xfp.encode("latin-1")))
        scope = {
            "type": "http",
            "method": "GET",
            "scheme": scheme,
            "server": ("example.com", 443 if scheme == "https" else 80),
            "path": "/api/health",
            "headers": headers,
            "client": (client_host, 12345),
        }
        return Request(scope)

    monkeypatch.setenv("TRUSTED_PROXY_IPS", "100.64.0.0/10")
    assert is_secure_request(_make_req("http", "203.0.113.5", "https")) is False
    assert is_secure_request(_make_req("http", "100.64.0.10", "https")) is True
    assert is_secure_request(_make_req("https", "203.0.113.5", None)) is True


def test_corrupt_revocation_store_fails_closed_and_ignores_bool_exp(tmp_path, monkeypatch):
    """BE-NEW-01/BE-NEW-03: Corrupt revoked_tokens.json preserves prior in-memory revocations and rejects bool exp."""
    from backend.app import storage
    from backend.app.auth import _load_revoked_jtis

    vol = tmp_path / "corrupt_revoke"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "corrupt-revocation-secret-key-0123456789")
    monkeypatch.setenv("BETA_USERS", "alice:alicepass,bob:bobpass")
    monkeypatch.setenv("AUTH_ROLES", "alice:engineer,bob:engineer")

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        r1 = client.post("/api/auth/login", json={"username": "alice", "password": "alicepass"})
        assert r1.status_code == 200
        token1 = client.cookies.get(SESSION_COOKIE_NAME)
        assert token1
        assert client.post("/api/auth/logout").status_code == 200

    # Corrupt revoked_tokens.json on disk; prior in-memory revocation for token1 must stay active
    revoked_path = vol / "revoked_tokens.json"
    assert revoked_path.is_file()
    revoked_path.write_text("{corrupt-json", encoding="utf-8")

    assert verify_session_token(token1) is None
    with TestClient(app) as replay_client:
        replay_client.cookies.set(SESSION_COOKIE_NAME, token1)
        assert replay_client.get("/api/projects").status_code == 401

    # Subsequent logout must rewrite revoked_tokens.json preserving both token1 and token2
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        r2 = client.post("/api/auth/login", json={"username": "bob", "password": "bobpass"})
        assert r2.status_code == 200
        token2 = client.cookies.get(SESSION_COOKIE_NAME)
        assert token2
        assert client.post("/api/auth/logout").status_code == 200

    assert verify_session_token(token1) is None
    assert verify_session_token(token2) is None
    with TestClient(app) as replay_client:
        replay_client.cookies.set(SESSION_COOKIE_NAME, token1)
        assert replay_client.get("/api/projects").status_code == 401
        replay_client.cookies.set(SESSION_COOKIE_NAME, token2)
        assert replay_client.get("/api/projects").status_code == 401

    # Boolean exp values (e.g. true == 1) must be ignored via type(exp) is int
    bool_vol = tmp_path / "bool_revoke"
    bool_vol.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DATA_DIR", str(bool_vol))
    (bool_vol / "revoked_tokens.json").write_text('{"bool_jti": true}', encoding="utf-8")
    assert _load_revoked_jtis(0.0) == {}

    # If atomic_write_text fails during logout, auth_logout still clears cookie (200) and blocks token in memory
    fail_vol = tmp_path / "disk_fail_revoke"
    monkeypatch.setenv("DATA_DIR", str(fail_vol))
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        r3 = client.post("/api/auth/login", json={"username": "alice", "password": "alicepass"})
        assert r3.status_code == 200
        token3 = client.cookies.get(SESSION_COOKIE_NAME)
        assert token3

        def _boom(*_args, **_kwargs):
            raise OSError("read-only disk")

        monkeypatch.setattr(storage, "atomic_write_text", _boom)
        logout_resp = client.post("/api/auth/logout")
        assert logout_resp.status_code == 200
        assert verify_session_token(token3) is None


def test_cold_start_corrupt_or_unreadable_revocation_store_fails_closed_until_repaired(tmp_path, monkeypatch):
    """V4-BE-01: Cold-start corrupt/non-dict/unreadable revoked_tokens.json fails closed with 401 until repaired."""
    from backend.app.auth import _PENDING_REVOCATIONS, _REVOCATION_CACHE

    vol = tmp_path / "cold_start_corrupt"
    vol.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "cold-start-corrupt-secret-0123456789abcd")
    monkeypatch.setenv("BETA_USERS", "alice:alicepass")
    monkeypatch.setenv("AUTH_ROLES", "alice:engineer")

    token = create_session_token("alice")
    revoked_path = vol / "revoked_tokens.json"
    cache_key = revoked_path.resolve()

    # 1. Corrupt JSON on cold start -> fail closed (401)
    _REVOCATION_CACHE.pop(cache_key, None)
    _PENDING_REVOCATIONS.pop(cache_key, None)
    revoked_path.write_text("{corrupt-json", encoding="utf-8")
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, token)
        assert client.get("/api/projects").status_code == 401
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json()["authenticated"] is False

    # 2. Non-dict JSON on cold start -> fail closed (401)
    _REVOCATION_CACHE.pop(cache_key, None)
    _PENDING_REVOCATIONS.pop(cache_key, None)
    revoked_path.write_text('["not", "a", "dict"]', encoding="utf-8")
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, token)
        assert client.get("/api/projects").status_code == 401

    # 3. Unreadable file (e.g. stat() OSError) on cold start -> fail closed (401)
    _REVOCATION_CACHE.pop(cache_key, None)
    _PENDING_REVOCATIONS.pop(cache_key, None)
    real_stat = Path.stat

    def _failing_stat(self, *args, **kwargs):
        if str(self) in (str(revoked_path), str(cache_key)):
            raise PermissionError("simulated stat permission denied")
        return real_stat(self, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", _failing_stat)
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, token)
        assert client.get("/api/projects").status_code == 401
    monkeypatch.setattr(Path, "stat", real_stat)

    # 4. Unreadable file (read_text() OSError) on cold start -> fail closed (401)
    _REVOCATION_CACHE.pop(cache_key, None)
    _PENDING_REVOCATIONS.pop(cache_key, None)
    real_read_text = Path.read_text

    def _failing_read_text(self, *args, **kwargs):
        if self.resolve() == cache_key:
            raise PermissionError("simulated read permission denied")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _failing_read_text)
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, token)
        assert client.get("/api/projects").status_code == 401
    monkeypatch.setattr(Path, "read_text", real_read_text)

    # 5. Repairing revoked_tokens.json to a valid JSON dict restores authentication (200)
    revoked_path.write_text("{}", encoding="utf-8")
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, token)
        assert client.get("/api/projects").status_code == 200
        assert client.get("/api/auth/me").json()["authenticated"] is True


def test_fresh_nonexistent_revocation_store_allows_valid_authenticated_tokens(tmp_path, monkeypatch):
    """V4-BE-01: Fresh volume without revoked_tokens.json allows valid cookie-authenticated tokens."""
    from backend.app.auth import _PENDING_REVOCATIONS, _REVOCATION_CACHE

    vol = tmp_path / "fresh_empty_vol"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "fresh-empty-vol-secret-0123456789abcdef")
    monkeypatch.setenv("BETA_USERS", "alice:alicepass")
    monkeypatch.setenv("AUTH_ROLES", "alice:engineer")

    revoked_path = vol / "revoked_tokens.json"
    cache_key = revoked_path.resolve()
    _REVOCATION_CACHE.pop(cache_key, None)
    _PENDING_REVOCATIONS.pop(cache_key, None)
    assert not revoked_path.exists()

    token = create_session_token("alice")
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, token)
        assert client.get("/api/projects").status_code == 200
        me = client.get("/api/auth/me")
        assert me.status_code == 200
        assert me.json() == {"auth_enabled": True, "authenticated": True, "username": "alice", "role": "engineer"}
    assert not revoked_path.exists()


def test_revocation_stat_sig_detects_same_size_atomic_replacement(tmp_path, monkeypatch):
    """V4-BE-02: stat_sig includes st_ino and st_ctime_ns to detect same-size atomic replacement with identical mtime."""
    import json
    import os
    from backend.app.auth import _PENDING_REVOCATIONS, _REVOCATION_CACHE

    vol = tmp_path / "same_size_replace"
    vol.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "same-size-replace-secret-0123456789abcd")
    monkeypatch.setenv("BETA_USERS", "alice:alicepass")
    monkeypatch.setenv("AUTH_ROLES", "alice:engineer")

    token = create_session_token("alice")
    jti = token.split("|")[2]
    dummy_jti = "0" * len(jti)
    assert dummy_jti != jti
    future_exp = int(time.time()) + 3600

    revoked_path = vol / "revoked_tokens.json"
    cache_key = revoked_path.resolve()
    _REVOCATION_CACHE.pop(cache_key, None)
    _PENDING_REVOCATIONS.pop(cache_key, None)

    initial_payload = json.dumps({dummy_jti: future_exp}, sort_keys=True)
    replacement_payload = json.dumps({jti: future_exp}, sort_keys=True)
    assert len(initial_payload) == len(replacement_payload)

    revoked_path.write_text(initial_payload, encoding="utf-8")
    orig_st = revoked_path.stat()

    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, token)
        assert client.get("/api/projects").status_code == 200

    cached_entry = _REVOCATION_CACHE.get(cache_key)
    assert cached_entry is not None
    cached_sig = cached_entry[0]
    assert cached_sig == (orig_st.st_mtime_ns, orig_st.st_ctime_ns, orig_st.st_size, orig_st.st_ino)

    # Atomically replace with a new inode containing the exact same byte size and mtime_ns
    tmp_file = vol / "revoked_tokens.json.tmp"
    tmp_file.write_text(replacement_payload, encoding="utf-8")
    os.utime(tmp_file, ns=(orig_st.st_atime_ns, orig_st.st_mtime_ns))
    os.replace(tmp_file, revoked_path)

    new_st = revoked_path.stat()
    assert new_st.st_size == orig_st.st_size
    assert new_st.st_mtime_ns == orig_st.st_mtime_ns
    assert (new_st.st_ino != orig_st.st_ino) or (new_st.st_ctime_ns != orig_st.st_ctime_ns)

    # Cache must detect the atomic replacement and immediately reject the newly revoked token
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, token)
        assert client.get("/api/projects").status_code == 401


def test_pending_revocations_survive_transient_write_failure_without_bypassing_cache(tmp_path, monkeypatch):
    """V4-BE-03: Pending in-memory revocations stay enforced after write failure without pinning stat_sig = None."""
    import json
    from backend.app import storage
    from backend.app.auth import _PENDING_REVOCATIONS, _REVOCATION_CACHE

    vol = tmp_path / "pending_revoke_cache"
    monkeypatch.setenv("DATA_DIR", str(vol))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "pending-revoke-cache-secret-0123456789")
    monkeypatch.setenv("BETA_USERS", "alice:alicepass,bob:bobpass")
    monkeypatch.setenv("AUTH_ROLES", "alice:engineer,bob:engineer")

    revoked_path = vol / "revoked_tokens.json"
    cache_key = revoked_path.resolve()
    _REVOCATION_CACHE.pop(cache_key, None)
    _PENDING_REVOCATIONS.pop(cache_key, None)

    # 1. Baseline logout succeeds and populates disk snapshot + 4-tuple stat_sig in _REVOCATION_CACHE
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        assert client.post("/api/auth/login", json={"username": "alice", "password": "alicepass"}).status_code == 200
        token1 = client.cookies.get(SESSION_COOKIE_NAME)
        assert token1
        assert client.post("/api/auth/logout").status_code == 200

    assert cache_key in _REVOCATION_CACHE
    sig_after_first = _REVOCATION_CACHE[cache_key][0]
    assert sig_after_first is not None and len(sig_after_first) == 4
    assert cache_key not in _PENDING_REVOCATIONS

    # 2. Transient disk write failure during second logout keeps stat_sig intact and tracks pending revocation
    real_atomic_write = storage.atomic_write_text

    def _transient_fail(*_args, **_kwargs):
        raise OSError("transient read-only disk")

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        assert client.post("/api/auth/login", json={"username": "bob", "password": "bobpass"}).status_code == 200
        token2 = client.cookies.get(SESSION_COOKIE_NAME)
        assert token2
        monkeypatch.setattr(storage, "atomic_write_text", _transient_fail)
        assert client.post("/api/auth/logout").status_code == 200

    assert _REVOCATION_CACHE[cache_key][0] == sig_after_first
    jti1 = token1.split("|")[2]
    jti2 = token2.split("|")[2]
    assert jti2 in _PENDING_REVOCATIONS.get(cache_key, {})

    # 3. Authenticated checks enforce both disk and pending revocations WITHOUT re-reading disk
    token3 = create_session_token("alice")
    jti3 = token3.split("|")[2]
    disk_reads = 0
    real_read_text = Path.read_text

    def _counting_read_text(self, *args, **kwargs):
        nonlocal disk_reads
        if self.resolve() == cache_key:
            disk_reads += 1
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _counting_read_text)
    with TestClient(app) as client:
        client.cookies.set(SESSION_COOKIE_NAME, token1)
        assert client.get("/api/projects").status_code == 401
        client.cookies.set(SESSION_COOKIE_NAME, token2)
        assert client.get("/api/projects").status_code == 401
        client.cookies.set(SESSION_COOKIE_NAME, token3)
        assert client.get("/api/projects").status_code == 200
        assert client.get("/api/projects").status_code == 200
    assert disk_reads == 0
    monkeypatch.setattr(Path, "read_text", real_read_text)

    # 4. Once disk recovers, next logout merges and flushes all pending revocations to disk cleanly
    monkeypatch.setattr(storage, "atomic_write_text", real_atomic_write)
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        client.cookies.set(SESSION_COOKIE_NAME, token3)
        assert client.post("/api/auth/logout").status_code == 200

    assert cache_key not in _PENDING_REVOCATIONS
    on_disk = json.loads(revoked_path.read_text(encoding="utf-8"))
    assert {jti1, jti2, jti3}.issubset(on_disk.keys())

    # Simulate cold restart: all 3 tokens remain rejected from disk
    _REVOCATION_CACHE.pop(cache_key, None)
    with TestClient(app) as client:
        for tok in (token1, token2, token3):
            client.cookies.set(SESSION_COOKIE_NAME, tok)
            assert client.get("/api/projects").status_code == 401


def test_login_rate_limit_blocks_rotating_ip_credential_stuffing_per_username(tmp_path, monkeypatch):
    """P1: Secondary per-username bucket throttles rotating-IP brute force without locking out other users."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "user_rl"))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "rotating-ip-rate-limit-secret-0123456789")
    monkeypatch.setenv("BETA_USERS", "alice:alicepass,bob:bobpass")
    monkeypatch.setenv("AUTH_ROLES", "alice:engineer,bob:engineer")
    monkeypatch.setenv("TRUSTED_PROXY_IPS", "testclient")
    monkeypatch.setenv("LOGIN_RATE_LIMIT_MAX", "5")
    monkeypatch.setenv("LOGIN_USER_RATE_LIMIT_MAX", "15")

    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        # 15 failed attempts for alice from 15 distinct IPs all return 401 (none hits IP limit)
        for i in range(1, 16):
            resp = client.post(
                "/api/auth/login",
                json={"username": "alice", "password": "wrong"},
                headers={"X-Forwarded-For": f"198.51.100.{i}"},
            )
            assert resp.status_code == 401

        # 16th attempt for alice from a fresh IP hits per-username limit (429)
        blocked = client.post(
            "/api/auth/login",
            json={"username": "ALICE", "password": "alicepass"},
            headers={"X-Forwarded-For": "198.51.100.200"},
        )
        assert blocked.status_code == 429
        assert int(blocked.headers.get("Retry-After", "0")) >= 1

        # Unrelated user bob from the exact same IP is still allowed to sign in (200)
        bob_ok = client.post(
            "/api/auth/login",
            json={"username": "bob", "password": "bobpass"},
            headers={"X-Forwarded-For": "198.51.100.200"},
        )
        assert bob_ok.status_code == 200


def test_verification_run_requires_admin_and_single_flight_lock(tmp_path, monkeypatch):
    """P1: POST /api/verification/run is admin-only when auth is enabled and returns 409 if already running."""
    import importlib

    vv_router = importlib.import_module("backend.app.verification.router")

    monkeypatch.setenv("DATA_DIR", str(tmp_path / "vv_rbac"))
    monkeypatch.setenv("AUTH_ENABLED", "true")
    monkeypatch.setenv("AUTH_SECRET", "verification-admin-secret-0123456789abcd")
    monkeypatch.setenv("BETA_USERS", "eng:engpass,adm:admpass")
    monkeypatch.setenv("AUTH_ROLES", "eng:engineer,adm:admin")

    monkeypatch.setattr(
        vv_router,
        "run_verification_suite",
        lambda persist=True: {"run_id": "VV-STUB", "release_gate": "VERIFIED_RELEASE"},
    )
    monkeypatch.setattr(
        vv_router,
        "get_verification_status",
        lambda: {"release_gate": "VERIFIED_RELEASE", "latest_run": None},
    )

    eng_token = create_session_token("eng")
    adm_token = create_session_token("adm")
    with TestClient(app, headers={"Origin": "http://testserver"}) as client:
        client.cookies.set(SESSION_COOKIE_NAME, eng_token)
        assert client.post("/api/verification/run").status_code == 403

        client.cookies.set(SESSION_COOKIE_NAME, adm_token)
        assert client.post("/api/verification/run").status_code == 200

        # Simulate concurrent run holding the non-blocking lock -> HTTP 409 Conflict
        assert vv_router._VERIFICATION_RUN_LOCK.acquire(blocking=False)
        try:
            assert client.post("/api/verification/run").status_code == 409
        finally:
            vv_router._VERIFICATION_RUN_LOCK.release()

