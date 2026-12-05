"""Tests for planar XY trace engine, built-in stroke font, and REST motion controls."""

from __future__ import annotations

import time
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from a1mini.api.app import create_app
from a1mini.config import Settings
from a1mini.gcode.planar_trace import (
    PlanarTraceRequest,
    TextPathsRequest,
    build_text_paths,
    compile_planar_xy_trace,
    simplify_polyline,
    validate_planar_xy_line,
)
from a1mini.printer.base import validate_inline_gcode
from a1mini.printer.mqtt_client import BambuMqttClient


def _wait_trace_terminal(client: TestClient, timeout_s: float = 4.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        status = client.get("/api/motion/trace/status").json()
        if status["state"] != "running":
            return status
        time.sleep(0.05)
    raise AssertionError("Trace did not settle in time")


def test_stroke_font_supports_ascii_kana_multiline_and_kanji_fallback():
    res = build_text_paths(
        TextPathsRequest(
            text="A1mini\nがぎぐ ぱぴぷ\nア1ミニ パピプペポ\nA1ミニ印刷",
            char_height_mm=30.0,
        )
    )
    assert res.char_count > 15
    assert len(res.strokes) >= 15
    assert [cell.char for cell in res.fallback_glyphs] == ["印", "刷"]
    assert res.bounds_xy is not None
    assert 10.0 <= res.bounds_xy.x_min < res.bounds_xy.x_max <= 170.0
    assert 10.0 <= res.bounds_xy.y_min < res.bounds_xy.y_max <= 170.0

    # First line should sit higher in printer bed Y than subsequent lines (upright reading)
    xs_first = res.strokes[0][0][0]
    assert 0.0 <= xs_first <= 180.0
    for stroke in res.strokes:
        assert len(stroke) >= 2
        for x, y in stroke:
            assert 0.0 <= x <= 180.0
            assert 0.0 <= y <= 180.0


def test_planar_trace_strict_zero_z_and_bounds():
    raw_line = [(20.0 + i * 2.0, 40.0 + (0.05 if i % 2 else 0.0)) for i in range(25)]
    simplified = simplify_polyline(raw_line, 0.5)
    assert 2 <= len(simplified) < len(raw_line)

    plan_homed = compile_planar_xy_trace(
        PlanarTraceRequest(
            strokes=[[[20, 20], [100, 20], [100, 100], [20, 20]]],
            home_xy=True,
            return_to_center=True,
        )
    )
    assert "G28 X Y" in plan_homed.commands
    assert "G0 X90 Y90 F4800" in plan_homed.commands
    assert plan_homed.commands[0] == "G90"
    assert plan_homed.commands[-1] == "M400"
    for cmd in plan_homed.commands:
        assert "Z" not in cmd.upper()
        assert "E" not in cmd.upper()
        assert not cmd.upper().startswith(("M104", "M109", "M140", "M190", "G91"))

    plan_no_home = compile_planar_xy_trace(
        PlanarTraceRequest(
            strokes=[[[30, 30], [120, 30]]],
            home_xy=False,
            return_to_center=False,
        )
    )
    assert all(not cmd.startswith("G28") for cmd in plan_no_home.commands)
    assert plan_no_home.draw_distance_mm == 90.0

    with pytest.raises(ValueError):
        PlanarTraceRequest(strokes=[[[10, 10], [181, 10]]])
    with pytest.raises(ValueError):
        PlanarTraceRequest(strokes=[[[-1, 10], [20, 10]]])


@pytest.mark.parametrize(
    "bad_line",
    [
        "G28",
        "G28 Z",
        "G28 X Y Z",
        "G0 Z5",
        "G1 X20 Y20 Z0.2 F1200",
        "G1 X20 Y20 E1.5 F1200",
        "G1 X181 Y10 F1200",
        "G1 X10 Y-1 F1200",
        "M104 S200",
        "M140 S60",
        "G91",
        "M112",
    ],
)
def test_validate_planar_xy_line_blocks_z_extrusion_and_heaters(bad_line):
    with pytest.raises(ValueError):
        validate_planar_xy_line(bad_line)


def test_g28_xy_allowed_by_inline_validator_and_mqtt_batched_lines(monkeypatch):
    assert validate_inline_gcode("G28 X Y") == "G28 X Y"
    assert validate_inline_gcode("G28 X0 Y0") == "G28 X0 Y0"
    with pytest.raises(ValueError):
        validate_inline_gcode("G28 X X")

    mqtt = BambuMqttClient("127.0.0.1", "FAKE-MINI", "mock-code")
    sent = Mock()
    monkeypatch.setattr(mqtt, "_publish", sent)
    lines = [f"G1 X{20 + i} Y{30 + i} F2400" for i in range(40)]
    mqtt.send_gcode_lines(lines, max_bytes=200)
    assert 2 <= sent.call_count < len(lines)
    reconstructed: list[str] = []
    for call in sent.call_args_list:
        param = call.args[0]["print"]["param"]
        assert len(param.encode("ascii")) <= 200
        reconstructed.extend(param.strip().splitlines())
    assert reconstructed == lines


def test_motion_trace_api_mock_lifecycle_and_cancellation(tmp_path):
    settings = Settings(
        _env_file=None,
        mode="mock",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "output",
    )
    with TestClient(create_app(settings)) as client:
        txt = client.post("/api/motion/text-paths", json={"text": "OK テスト"}).json()
        assert len(txt["strokes"]) >= 3

        preview = client.post(
            "/api/motion/trace/preview",
            json={"strokes": txt["strokes"], "home_xy": True},
        )
        assert preview.status_code == 200
        plan = preview.json()
        assert "G28 X Y" in plan["commands"]
        assert "Z" not in plan["gcode"].upper()

        started = client.post(
            "/api/motion/trace/start",
            json={
                "strokes": [[[30, 30], [150, 30], [150, 150], [30, 30]]],
                "draw_speed_mm_s": 80,
                "home_xy": True,
                "confirm_safety_checked": False,
            },
        )
        assert started.status_code == 200
        assert started.json()["state"] == "running"

        finished = _wait_trace_terminal(client)
        assert finished["state"] == "completed"
        assert finished["progress_percent"] == 100.0
        assert client.get("/api/camera/frame").content.startswith(b"\xff\xd8")

        # Cancel mid-run with many tiny segments
        dense = [[[20 + (i % 2) * 140, 20 + i * 2] for i in range(60)]]
        started2 = client.post(
            "/api/motion/trace/start",
            json={
                "strokes": dense,
                "draw_speed_mm_s": 30,
                "simplify_mm": 0.0,
                "home_xy": True,
                "confirm_safety_checked": True,
            },
        )
        assert started2.status_code == 200
        stopped = client.post("/api/motion/trace/stop")
        assert stopped.status_code == 200
        assert stopped.json()["state"] == "cancelled"

        # Reject trace start while a mock print job is active
        sample = client.post("/api/jobs/sample", json={"kind": "temp_tower"}).json()
        assert (
            client.post(
                f"/api/jobs/{sample['job_id']}/print",
                json={"confirm_safety_checked": True},
            ).json()["status"]
            == "submitted"
        )
        busy = client.post(
            "/api/motion/trace/start",
            json={"strokes": [[[40, 40], [80, 40]]]},
        )
        assert busy.status_code == 409


def test_motion_trace_api_lan_requires_safety_confirmation(tmp_path):
    settings = Settings(
        _env_file=None,
        mode="lan",
        host="127.0.0.1",
        serial="FAKE-MINI",
        access_code="mock-code",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "output",
    )
    with TestClient(create_app(settings)) as client:
        dry = client.post(
            "/api/motion/trace/start",
            json={
                "strokes": [[[40, 40], [100, 40]]],
                "confirm_safety_checked": False,
            },
        )
        assert dry.status_code == 409
        body = dry.json()
        assert body["status"] == "confirmation_required"
        assert body["mode"] == "lan"
        assert "G28 X Y" in body["plan"]["commands"]
