import errno
import json
import os
from pathlib import Path
import stat
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient

from backend.app import storage
from backend.app.main import _static_file_response, app


def test_health_and_dynamic_data_dir_override(tmp_path, monkeypatch):
    """
    Verify:
      1. DATA_DIR env override dynamically redirects get_data_dir() at runtime.
      2. Startup lifespan / writes initialize subdirectories on a fresh empty volume.
      3. GET /api/health returns 200 with status='ok' and the active data_dir.
      4. Saving and listing a project persists strictly inside the temp DATA_DIR.
    """
    fresh_vol = tmp_path / "railway_vol"
    assert not fresh_vol.exists()
    monkeypatch.setenv("DATA_DIR", str(fresh_vol))

    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200, health.text
        body = health.json()
        assert body["status"] == "ok"
        assert "data_dir" not in body
        assert storage.get_data_dir().resolve() == fresh_vol.resolve()
        assert (fresh_vol / "projects").is_dir()
        assert (fresh_vol / "imports").is_dir()
        assert (fresh_vol / "exports").is_dir()

        payload = {
            "project_info": {
                "project_id": "CLOUD-01",
                "project_name": "Cloud Volume Test",
                "location": "Manila",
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
        r_save = client.post("/api/projects", json=payload)
        assert r_save.status_code == 200, r_save.text
        assert (fresh_vol / "projects" / "CLOUD-01.json").is_file()

        r_list = client.get("/api/projects")
        assert r_list.status_code == 200
        assert any(p["project_id"] == "CLOUD-01" for p in r_list.json())


def test_api_nonexistent_returns_404_json_not_index_html(tmp_path, monkeypatch):
    """
    Verify /api/nonexistent always returns 404 JSON even when frontend/dist is built and mounted.
    """
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "vol2"))
    with TestClient(app) as client:
        r_missing = client.get("/api/nonexistent")
        assert r_missing.status_code == 404
        assert "application/json" in (r_missing.headers.get("content-type") or "")
        assert "detail" in r_missing.json()

        r_missing_nested = client.get("/api/does/not/exist")
        assert r_missing_nested.status_code == 404
        assert "application/json" in (r_missing_nested.headers.get("content-type") or "")


def test_pwa_static_file_response_headers(tmp_path):
    """Verify manifest.webmanifest and sw.js receive spec-compliant MIME type and cache headers."""
    manifest_file = tmp_path / "manifest.webmanifest"
    manifest_file.write_text('{"short_name": "StructFlow"}', encoding="utf-8")
    sw_file = tmp_path / "sw.js"
    sw_file.write_text("self.addEventListener('fetch', () => {});", encoding="utf-8")
    icon_file = tmp_path / "icon-192.png"
    icon_file.write_bytes(b"\x89PNG\r\n\x1a\n")

    resp_manifest = _static_file_response(manifest_file)
    assert resp_manifest.media_type == "application/manifest+json"

    resp_sw = _static_file_response(sw_file)
    assert resp_sw.media_type == "application/javascript"
    assert resp_sw.headers.get("cache-control") == "no-cache"

    resp_icon = _static_file_response(icon_file)
    assert Path(resp_icon.path) == icon_file


def test_docker_entrypoint_and_dockerfile_drop_privileges_with_lf():
    """BE-NEW-02: Container fixes /app/data ownership at boot then drops to appuser via LF-only entrypoint."""
    entrypoint_path = ROOT / "docker-entrypoint.sh"
    assert entrypoint_path.is_file()
    raw = entrypoint_path.read_bytes()
    assert b"\r" not in raw, "docker-entrypoint.sh must use LF-only line endings"

    script = raw.decode("utf-8")
    assert "id -u" in script
    assert "DATA_DIR" in script
    assert 'exec gosu appuser "$@"' in script

    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert "gosu" in dockerfile
    assert "/app/docker-entrypoint.sh" in dockerfile
    assert 'ENTRYPOINT ["/app/docker-entrypoint.sh"]' in dockerfile
    assert "\nUSER appuser" not in dockerfile


def test_docker_entrypoint_warns_on_mkdir_and_chown_failure(tmp_path):
    """V4-BE-04: docker-entrypoint.sh must warn to stderr on mkdir/chown failure instead of silent suppression."""
    entrypoint_path = ROOT / "docker-entrypoint.sh"
    script = entrypoint_path.read_text(encoding="utf-8")

    assert "2>/dev/null" not in script
    assert "|| true" not in script
    assert ">&2" in script
    assert "mkdir -p" in script
    assert "chown -R appuser:appuser" in script

    if os.name == "posix":
        syntax = subprocess.run(
            ["/bin/sh", "-n", str(entrypoint_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        assert syntax.returncode == 0, syntax.stderr

        # Simulate root execution where mkdir fails, then where chown fails.
        stub_bin = tmp_path / "stub_bin"
        stub_bin.mkdir()
        for name, body in {
            "id": "#!/bin/sh\necho 0\n",
            "gosu": '#!/bin/sh\nshift\nexec "$@"\n',
        }.items():
            p = stub_bin / name
            p.write_text(body, encoding="utf-8")
            p.chmod(p.stat().st_mode | stat.S_IXUSR)

        # Case 1: mkdir fails
        mkdir_stub = stub_bin / "mkdir"
        mkdir_stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        mkdir_stub.chmod(mkdir_stub.stat().st_mode | stat.S_IXUSR)

        env = os.environ.copy()
        env["PATH"] = f"{stub_bin}:{env.get('PATH', '')}"
        env["DATA_DIR"] = str(tmp_path / "missing_dir")
        res_mkdir = subprocess.run(
            ["/bin/sh", str(entrypoint_path), "/bin/sh", "-c", "exit 0"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert res_mkdir.returncode == 0
        assert "WARNING:" in res_mkdir.stderr
        assert "create data directory" in res_mkdir.stderr

        # Case 2: mkdir succeeds (existing writable dir), chown fails
        mkdir_stub.unlink()
        chown_stub = stub_bin / "chown"
        chown_stub.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        chown_stub.chmod(chown_stub.stat().st_mode | stat.S_IXUSR)

        writable_dir = tmp_path / "writable_dir"
        writable_dir.mkdir()
        env["DATA_DIR"] = str(writable_dir)
        res_chown = subprocess.run(
            ["/bin/sh", str(entrypoint_path), "/bin/sh", "-c", "exit 0"],
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert res_chown.returncode == 0
        assert "WARNING:" in res_chown.stderr
        assert "chown" in res_chown.stderr


def test_dockerfile_quotes_env_vars_and_enforces_single_worker():
    """V4-BE-04 & V4-BE-06: Dockerfile CMD quotes env expansions and sets explicit --workers 1."""
    dockerfile_lines = (ROOT / "Dockerfile").read_text(encoding="utf-8").splitlines()
    cmd_lines = [line.strip() for line in dockerfile_lines if line.strip().startswith("CMD ")]
    assert len(cmd_lines) == 1

    cmd_args = json.loads(cmd_lines[0][4:].strip())
    assert cmd_args[0] == "sh"
    assert cmd_args[1] == "-c"
    shell_cmd = cmd_args[2]

    assert '--port "${PORT:-8000}"' in shell_cmd
    assert '--forwarded-allow-ips="${FORWARDED_ALLOW_IPS:-127.0.0.1}"' in shell_cmd
    assert "--workers 1" in shell_cmd


def test_unlink_with_retry_posix_permission_error_fails_fast(monkeypatch):
    """V4-BE-05: POSIX PermissionError (EACCES/EPERM) raises immediately without sleep or gc.collect."""
    monkeypatch.setattr(storage.os, "name", "posix")
    sleep_calls = []
    gc_calls = []
    monkeypatch.setattr(storage.time, "sleep", lambda s: sleep_calls.append(s))
    monkeypatch.setattr(storage.gc, "collect", lambda: gc_calls.append(1))

    class _FakePath:
        def __init__(self):
            self.calls = 0

        def unlink(self):
            self.calls += 1
            raise PermissionError(errno.EACCES, "Permission denied")

    target = _FakePath()
    with pytest.raises(PermissionError):
        storage._unlink_with_retry(target, attempts=6)

    assert target.calls == 1
    assert sleep_calls == []
    assert gc_calls == []


@pytest.mark.parametrize(
    "os_name,exc_factory",
    [
        ("nt", lambda: PermissionError(errno.EACCES, "Access is denied")),
        ("posix", lambda: _make_winerror_oserror(5)),
        ("posix", lambda: _make_winerror_oserror(32)),
    ],
)
def test_unlink_with_retry_retries_on_windows_or_winerror(monkeypatch, os_name, exc_factory):
    """V4-BE-05: _unlink_with_retry still retries when os.name == 'nt' or winerror in (5, 32)."""
    monkeypatch.setattr(storage.os, "name", os_name)
    sleep_calls = []
    gc_calls = []
    monkeypatch.setattr(storage.time, "sleep", lambda s: sleep_calls.append(s))
    monkeypatch.setattr(storage.gc, "collect", lambda: gc_calls.append(1))

    class _FlakyPath:
        def __init__(self):
            self.calls = 0

        def unlink(self):
            self.calls += 1
            if self.calls == 1:
                raise exc_factory()

    target = _FlakyPath()
    storage._unlink_with_retry(target, attempts=6)

    assert target.calls == 2
    assert len(sleep_calls) == 1
    assert len(gc_calls) == 1


def _make_winerror_oserror(winerror_code: int) -> OSError:
    exc = OSError("Windows file lock")
    exc.winerror = winerror_code
    return exc


def test_security_headers_csp_hsts_and_force_https_redirect(monkeypatch):
    """Pre-launch #4 & Bonus: CSP, Permissions-Policy, conditional HSTS, and opt-in FORCE_HTTPS redirect."""
    monkeypatch.delenv("FORCE_HTTPS", raising=False)
    with TestClient(app) as client:
        # Local HTTP request: CSP + Permissions-Policy present, HSTS omitted on plain HTTP
        res_http = client.get("/api/health")
        assert res_http.status_code == 200
        assert res_http.headers["X-Content-Type-Options"] == "nosniff"
        assert res_http.headers["X-Frame-Options"] == "DENY"
        assert res_http.headers["Referrer-Policy"] == "strict-origin-when-cross-origin"
        assert "default-src 'self'" in res_http.headers["Content-Security-Policy"]
        assert "frame-ancestors 'none'" in res_http.headers["Content-Security-Policy"]
        assert "frame-src 'self' blob:" in res_http.headers["Content-Security-Policy"]
        assert "camera=()" in res_http.headers["Permissions-Policy"]
        assert "Strict-Transport-Security" not in res_http.headers

        # Untrusted X-Forwarded-Proto from non-proxy client ("testclient") must NOT spoof HSTS
        res_spoofed = client.get("/api/health", headers={"X-Forwarded-Proto": "https"})
        assert res_spoofed.status_code == 200
        assert "Strict-Transport-Security" not in res_spoofed.headers

    # True HTTPS request emits HSTS
    with TestClient(app, base_url="https://testserver") as https_client:
        res_https = https_client.get("/api/health")
        assert res_https.status_code == 200
        assert "max-age=31536000" in res_https.headers["Strict-Transport-Security"]

    # Opt-in FORCE_HTTPS redirects non-health HTTP requests to HTTPS with 308, keeping /api/health open
    monkeypatch.setenv("FORCE_HTTPS", "true")
    with TestClient(app, follow_redirects=False) as client:
        assert client.get("/api/health").status_code == 200
        redir = client.get("/api/auth/me")
        assert redir.status_code == 308
        assert redir.headers["location"].startswith("https://")
    with TestClient(app, base_url="https://testserver", follow_redirects=False) as https_client:
        ok_https = https_client.get("/api/auth/me")
        assert ok_https.status_code == 200
        assert "max-age=31536000" in ok_https.headers["Strict-Transport-Security"]


def test_cors_middleware_uses_explicit_methods_and_headers():
    """Pre-launch Bonus: CORSMiddleware must use explicit allowlists instead of wildcard methods/headers."""
    cors_mw = [m for m in app.user_middleware if m.cls.__name__ == "CORSMiddleware"]
    assert len(cors_mw) == 1
    opts = cors_mw[0].kwargs
    assert "*" not in opts["allow_methods"]
    assert "*" not in opts["allow_headers"]
    assert "GET" in opts["allow_methods"] and "POST" in opts["allow_methods"]
    assert "Content-Type" in opts["allow_headers"]
    assert "X-Deliverable-Status" in opts["expose_headers"]


def test_prelaunch_seo_social_robots_and_sitemap_assets():
    """Pre-launch #6, #7, #9 & Bonus: verify index.html metadata, robots.txt, sitemap.xml, and og-preview.png."""
    index_html = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
    assert 'name="description"' in index_html
    assert 'rel="canonical"' in index_html
    assert 'property="og:image"' in index_html
    assert 'name="twitter:card"' in index_html

    robots = (ROOT / "frontend" / "public" / "robots.txt").read_text(encoding="utf-8")
    assert "Disallow: /api/" in robots
    assert "Sitemap:" in robots

    sitemap = (ROOT / "frontend" / "public" / "sitemap.xml").read_text(encoding="utf-8")
    assert "<urlset" in sitemap
    assert "/privacy" in sitemap
    assert "/terms" in sitemap

    og_png = ROOT / "frontend" / "public" / "og-preview.png"
    assert og_png.is_file() and og_png.stat().st_size > 1000


def test_csp_analytics_origin_allowlist_and_injection_rejection(monkeypatch):
    """Pre-launch #19: ANALYTICS_ORIGIN safely extends script-src/connect-src and rejects malformed values."""
    monkeypatch.delenv("ANALYTICS_ORIGIN", raising=False)
    with TestClient(app) as client:
        csp_default = client.get("/api/health").headers["Content-Security-Policy"]
        assert "script-src 'self';" in csp_default
        assert "connect-src 'self';" in csp_default

    monkeypatch.setenv("ANALYTICS_ORIGIN", "https://plausible.io/")
    with TestClient(app) as client:
        csp_allowed = client.get("/api/health").headers["Content-Security-Policy"]
        assert "script-src 'self' https://plausible.io;" in csp_allowed
        assert "connect-src 'self' https://plausible.io;" in csp_allowed

    for bad_origin in (
        "https://evil.com; object-src *",
        "javascript:alert(1)",
        "https://plausible.io/js/script.js",
        "https://plausible.io?foo=bar",
        "https://plausible.io:99999",
        "https://plausible.io#frag",
        "https://plausible..io",
        "https://plausible.io:0",
    ):
        monkeypatch.setenv("ANALYTICS_ORIGIN", bad_origin)
        with TestClient(app) as client:
            csp_rejected = client.get("/api/health").headers["Content-Security-Policy"]
            assert "script-src 'self';" in csp_rejected
            assert "connect-src 'self';" in csp_rejected


def test_frontend_dynamic_meta_description_canonical_and_robots_hooks():
    """Pre-launch #6 & Bonus Canonical: App.jsx updates description, canonical link, and 404 noindex."""
    app_jsx = (ROOT / "frontend" / "src" / "App.jsx").read_text(encoding="utf-8")
    assert 'meta[name="description"]' in app_jsx
    assert 'link[rel="canonical"]' in app_jsx
    assert 'meta[name="robots"]' in app_jsx
    assert "noindex, nofollow" in app_jsx


def test_spa_catch_all_supports_head_requests():
    """P2: SPA catch-all supports HEAD so uptime monitors and scrapers get 200 instead of 405."""
    from backend.app.main import FRONTEND_DIST

    main_src = (ROOT / "backend" / "app" / "main.py").read_text(encoding="utf-8")
    assert '@app.api_route("/{full_path:path}", methods=["GET", "HEAD"]' in main_src
    assert 'full_path.startswith(".well-known/")' in main_src

    if FRONTEND_DIST.is_dir():
        with TestClient(app) as client:
            for path in ("/", "/privacy", "/terms"):
                resp = client.head(path)
                assert resp.status_code == 200, f"HEAD {path} returned {resp.status_code}"
            assert client.get("/privacy").status_code == 200
            for method in ("GET", "HEAD"):
                wk_resp = client.request(method, "/.well-known/assetlinks.json")
                assert wk_resp.status_code == 404, (
                    f"{method} /.well-known/assetlinks.json returned {wk_resp.status_code}"
                )

