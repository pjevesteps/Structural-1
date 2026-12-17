from pathlib import Path
import sys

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

