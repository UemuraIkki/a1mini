import json
import subprocess
import sys
from pathlib import Path

from fastapi.testclient import TestClient

from a1mini.api.app import create_app
from a1mini.config import Settings

GCODE = "G90\nM83\nG0 X20 Y20 Z0.2 F1800\nG1 X40 E1 F900\n"


def test_api_settings_status_jobs_and_control(tmp_path):
    settings = Settings(
        _env_file=tmp_path / ".env",
        mode="mock",
        access_code="test-secret",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "output",
    )
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/settings").json()["access_code"] == "****cret"
        response = client.put("/api/settings", json={"mode": "mock", "access_code": "updated-test"})
        assert response.status_code == 200 and "updated-test" not in response.text
        with client.websocket_connect("/api/ws/status") as ws:
            assert ws.receive_json()["phase"] == "IDLE"
        assert client.get("/api/camera/frame").content.startswith(b"\xff\xd8")
        assert client.post("/api/connection/test", json={}).json()["mode"] == "mock"
        assert client.post("/api/jobs/validate", json={"gcode": GCODE}).json()["is_valid"]
        job = client.post("/api/jobs/build", files={"file": ("x.gcode", GCODE)}).json()
        assert job["report"]["is_valid"]
        sample = client.post("/api/jobs/sample", json={"kind": "temp_tower"}).json()
        url = f"/api/jobs/{sample['job_id']}"
        assert client.get(url).json()["job_id"] == sample["job_id"]
        assert len(client.get("/api/jobs").json()) == 2
        assert client.get(f"{url}/toolpath").json()
        assert client.get(f"{url}/preview.png").content.startswith(b"\x89PNG")
        assert client.get(f"{url}/download").content.startswith(b"PK")
        assert client.post(f"{url}/print", json={}).status_code == 409
        assert client.get("/api/files").json() == []
        assert (
            client.post(
                f"{url}/print",
                json={"confirm_safety_checked": "true"},
            ).status_code
            == 422
        )
        assert (
            client.post(
                f"{url}/print",
                json={"confirm_safety_checked": True},
            ).json()["status"]
            == "submitted"
        )
        assert client.post("/api/control/pause").json()["phase"] == "PAUSED"
        assert client.post("/api/control/resume").json()["phase"] == "PREHEATING"
        assert client.post("/api/control/temperatures", json={"bed_c": 81}).status_code == 422
        assert client.post("/api/control/gcode", json={"line": "M112"}).status_code == 422
        assert client.post("/api/control/speed", json={"speed_level": 1}).json()["speed_label"] == (
            "silent"
        )
        assert client.post("/api/control/light", json={"on": False}).json()["chamber_light"] is (
            False
        )
        assert client.post("/api/control/light", json={"on": True}).json()["chamber_light"] is True
        assert client.post("/api/control/stop").json()["phase"] == "CANCELLED"
        assert client.get("/api/status").json()["phase"] == "CANCELLED"


def test_installer_dry_run_preserves_config_then_apply_merges_temp_config(tmp_path):
    path = tmp_path / "mcp_config.json"
    content = '{"mcpServers":{"other":{"command":"dummy"}},"other_setting":true}'
    path.write_text(content)
    script = Path(__file__).resolve().parents[1] / "scripts/install_t3_mcp.py"
    result = subprocess.run(
        [sys.executable, str(script), "--dry-run", "--config", str(path)],
        check=True,
        capture_output=True,
        text=True,
    )
    assert "a1mini" in result.stdout
    assert path.read_text() == content
    subprocess.run(
        [sys.executable, str(script), "--apply", "--config", str(path)],
        check=True,
        capture_output=True,
    )
    data = json.loads(path.read_text())
    assert data["mcpServers"]["other"] == {"command": "dummy"}
    assert data["mcpServers"]["a1mini"]["args"][-3:] == ["run", "a1mini", "mcp"]
    assert data["other_setting"] is True


def test_installer_dry_run_accepts_empty_placeholder(tmp_path):
    path = tmp_path / "mcp_config.json"
    path.touch()
    script = Path(__file__).resolve().parents[1] / "scripts/install_t3_mcp.py"
    result = subprocess.run(
        [sys.executable, str(script), "--config", str(path)],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert "a1mini" in result.stdout
    assert path.stat().st_size == 0


def test_api_preset_discovery_recipes_and_spa(tmp_path, monkeypatch):
    from a1mini.api import routes

    settings = Settings(
        _env_file=None, mode="mock", data_dir=tmp_path / "data", output_dir=tmp_path / "output"
    )
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "index.html").write_text("<!doctype html><title>A1 mini</title>")
    (dist / "theme.css").write_text("body { color: black }")
    monkeypatch.setattr(
        routes,
        "discover_printers",
        lambda: [{"host": "127.0.0.1", "serial": "FAKE-PRINTER", "model": "N1"}],
    )
    with TestClient(create_app(settings, web_dist=dist)) as client:
        assert "A1 mini" in client.get("/recipes").text
        assert "color: black" in client.get("/theme.css").text
        assert client.get("/api/missing").status_code == 404
        assert client.get("/api/connection/discover").json()[0]["serial"] == "FAKE-PRINTER"
        assert "available" in client.get("/api/slicer/info").json()
        assert "thermal_gradient" in {item["name"] for item in client.get("/api/processors").json()}
        assert "pla_balanced_stock" in {item["id"] for item in client.get("/api/presets").json()}
        payload = {"id": "custom", "name": "Original"}
        assert client.post("/api/presets", json=payload).status_code == 201
        assert client.get("/api/presets/custom").json()["name"] == "Original"
        assert (
            client.put("/api/presets/custom", json={**payload, "name": "Updated"}).json()["name"]
            == "Updated"
        )
        assert client.delete("/api/presets/custom").status_code == 204
        assert client.get("/api/presets/custom").status_code == 404
        recipe = client.post(
            "/api/templates/preview",
            json={"calibration": {"bed_leveling": False}, "thermal": {"bed_initial_layer_c": 62}},
        ).json()
        assert "M190 S62\n" in recipe["start_gcode"]
        assert "\nG29\n" not in recipe["start_gcode"]
        assert "M104 S0\n" in recipe["end_gcode"]
        wave = client.post("/api/jobs/sample", json={"kind": "fullcontrol_wave_vase"}).json()
        assert wave["report"]["is_valid"] and wave["analysis"]["nonplanar_segment_count"] > 0
        assert (
            client.post("/api/control/stop", headers={"Origin": "https://foreign.test"}).status_code
            == 403
        )


def test_tailscale_and_local_origins(tmp_path):
    settings = Settings(
        _env_file=None,
        mode="mock",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "output",
    )
    with TestClient(create_app(settings)) as client:
        assert (
            client.post(
                "/api/connection/test",
                json={},
                headers={
                    "Host": "100.64.0.10:8420",
                    "Origin": "http://100.64.0.10:8420",
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/connection/test",
                json={},
                headers={
                    "Host": "a1bench.example.ts.net:8420",
                    "Origin": "http://a1bench.example.ts.net:8420",
                },
            ).status_code
            == 200
        )
        assert (
            client.post(
                "/api/control/stop",
                headers={
                    "Host": "100.64.0.10:8420",
                    "Origin": "http://100.64.0.99:8420",
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/control/stop",
                headers={
                    "Host": "evil.example:8420",
                    "Origin": "https://evil.example:8420",
                },
            ).status_code
            == 403
        )
        assert (
            client.post(
                "/api/control/stop",
                headers={
                    "Host": ".ts.net:8420",
                    "Origin": "http://.ts.net:8420",
                },
            ).status_code
            == 403
        )
        with client.websocket_connect(
            "/api/ws/status",
            headers={
                "Host": "100.64.0.10:8420",
                "Origin": "http://100.64.0.10:8420",
            },
        ) as ws:
            assert ws.receive_json()["phase"] == "IDLE"
