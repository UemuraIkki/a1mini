"""Tests for 3D-printable arbitrary text generation, JobPipeline packing, and REST endpoints."""

from __future__ import annotations

import json
from io import BytesIO
from zipfile import ZipFile

import pytest
from fastapi.testclient import TestClient

from a1mini.api.app import create_app
from a1mini.config import Settings
from a1mini.gcode.pipeline import JobPipeline
from a1mini.gcode.text_print import (
    SAFE_MAX_MM,
    SAFE_MIN_MM,
    TextPrintSpec,
    generate_text_print_gcode,
)
from a1mini.jobs import build_request
from a1mini.models import ThermalProfile


def _settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        mode="mock",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "output",
    )


def test_text_print_ascii_with_base_builds_valid_3mf(tmp_path):
    settings = _settings(tmp_path)
    spec = TextPrintSpec(
        text="A1mini",
        include_base=True,
        base_height_mm=0.8,
        text_height_mm=1.6,
        layer_height_mm=0.2,
        bold_passes=2,
    )
    lines = generate_text_print_gcode(spec)
    job = JobPipeline(settings).build(build_request(raw_gcode=lines, direct=False))

    assert job.report.is_valid is True
    assert job.report.errors == []
    assert job.report.warnings == []
    assert job.archive_path is not None and job.archive_path.is_file()
    assert job.analysis.nonplanar_segment_count == 0
    assert job.analysis.layer_count == 12  # 4 base + 8 text
    assert job.analysis.total_extruded_mm > 50.0
    assert job.analysis.bounding_box is not None
    assert job.analysis.bounding_box.x_min >= SAFE_MIN_MM - 0.01
    assert job.analysis.bounding_box.x_max <= SAFE_MAX_MM + 0.01
    assert job.analysis.bounding_box.y_min >= SAFE_MIN_MM - 0.01
    assert job.analysis.bounding_box.y_max <= SAFE_MAX_MM + 0.01
    assert job.analysis.bounding_box.z_min == pytest.approx(0.2, abs=0.01)
    # Top layer is 2.4 mm; Z-hop clearance (0.4 mm) raises peak envelope to 2.8 mm.
    assert job.analysis.bounding_box.z_max == pytest.approx(2.8, abs=0.01)
    layers = json.loads(job.toolpath_path.read_text(encoding="utf-8"))
    extrude_zs = [seg["z2"] for layer in layers for seg in layer["segments"] if seg["extruding"]]
    assert max(extrude_zs) == pytest.approx(2.4, abs=0.01)


@pytest.mark.parametrize("bold_passes", [1, 3])
def test_text_print_kana_multiline_no_base_and_bold_passes(tmp_path, bold_passes: int):
    settings = _settings(tmp_path)
    spec = TextPrintSpec(
        text="こんにちは\nテスト",
        include_base=False,
        text_height_mm=1.2,
        layer_height_mm=0.2,
        bold_passes=bold_passes,
    )
    lines = generate_text_print_gcode(spec)
    job = JobPipeline(settings).build(build_request(raw_gcode=lines, direct=False))

    assert job.report.is_valid is True
    assert job.report.errors == []
    assert job.report.warnings == []
    assert job.analysis.layer_count == 6
    assert job.analysis.nonplanar_segment_count == 0
    assert job.analysis.total_extruded_mm > 0.0


def test_text_print_kanji_with_extra_strokes_and_without(tmp_path):
    settings = _settings(tmp_path)
    contour = [[70.0, 80.0], [90.0, 80.0], [90.0, 100.0], [70.0, 100.0], [70.0, 80.0]]
    spec = TextPrintSpec(
        text="印刷",
        extra_strokes=[contour],
        include_base=True,
        base_padding_mm=6.0,
        base_height_mm=0.6,
        text_height_mm=0.8,
        layer_height_mm=0.2,
    )
    lines = generate_text_print_gcode(spec)
    job = JobPipeline(settings).build(build_request(raw_gcode=lines, direct=False))

    assert job.report.is_valid is True
    assert job.report.errors == []
    assert job.report.warnings == []
    assert job.analysis.layer_count == 7  # 3 base + 4 text
    assert job.analysis.bounding_box is not None
    assert job.analysis.bounding_box.x_min == pytest.approx(64.0, abs=0.2)
    assert job.analysis.bounding_box.x_max == pytest.approx(96.0, abs=0.2)
    assert job.analysis.bounding_box.y_min == pytest.approx(74.0, abs=0.2)
    assert job.analysis.bounding_box.y_max == pytest.approx(106.0, abs=0.2)

    with pytest.raises(ValueError, match="ストロークフォント未対応"):
        generate_text_print_gcode(TextPrintSpec(text="印刷"))


def test_text_print_empty_input_and_gcode_details():
    with pytest.raises(ValueError, match="入力"):
        generate_text_print_gcode(TextPrintSpec(text="   \n  "))

    thermal = ThermalProfile(
        nozzle_initial_layer_c=225,
        nozzle_c=215,
        bed_initial_layer_c=65,
        bed_c=60,
    )
    lines = generate_text_print_gcode(
        TextPrintSpec(
            text="A B",
            include_base=False,
            text_height_mm=0.6,
            layer_height_mm=0.2,
            bold_passes=1,
            retract_mm=0.8,
            z_hop_mm=0.4,
        ),
        thermal=thermal,
    )
    assert "M106 P1 S0" in lines
    assert "M106 P1 S255" in lines
    assert "M104 S215" in lines
    assert "M140 S60" in lines
    assert any(line.startswith("G1 E-0.8") for line in lines)
    assert any(line.startswith("G1 E0.8") for line in lines)

    for line in lines:
        if line.startswith("G1 "):
            has_xy = "X" in line or "Y" in line
            has_z = "Z" in line
            assert not (has_xy and has_z), f"Unexpected non-planar G1 line: {line}"


def test_api_jobs_text_end_to_end_and_safety_gate(tmp_path):
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        resp = client.post(
            "/api/jobs/text",
            json={
                "preset_id": "pla_balanced_stock",
                "text": "A1ミニ",
                "char_height_mm": 22,
                "letter_spacing_ratio": 0.25,
                "text_height_mm": 1.2,
                "layer_height_mm": 0.2,
                "bold_passes": 2,
                "include_base": True,
                "base_height_mm": 0.6,
                "base_padding_mm": 5.0,
            },
        )
        assert resp.status_code == 200
        job = resp.json()
        job_id = job["job_id"]
        assert job["report"]["is_valid"] is True
        assert job["archive_path"] is not None
        assert job["analysis"]["layer_count"] == 9  # 3 base + 6 text

        toolpath = client.get(f"/api/jobs/{job_id}/toolpath")
        assert toolpath.status_code == 200
        layers = toolpath.json()
        assert len(layers) == 9
        assert any(seg["extruding"] for seg in layers[0]["segments"])

        download = client.get(f"/api/jobs/{job_id}/download")
        assert download.status_code == 200
        assert "model/3mf" in download.headers["content-type"]
        with ZipFile(BytesIO(download.content)) as archive:
            assert "Metadata/plate_1.gcode" in archive.namelist()

        dry_run = client.post(f"/api/jobs/{job_id}/print", json={"confirm_safety_checked": False})
        assert dry_run.status_code == 409
        assert dry_run.json()["status"] == "confirmation_required"

        submitted = client.post(f"/api/jobs/{job_id}/print", json={"confirm_safety_checked": True})
        assert submitted.status_code == 200
        assert submitted.json()["status"] == "submitted"

        empty_resp = client.post("/api/jobs/text", json={"text": "   "})
        assert empty_resp.status_code == 422

        oob_resp = client.post(
            "/api/jobs/text",
            json={"text": "A", "extra_strokes": [[[200.0, 20.0], [30.0, 20.0]]]},
        )
        assert oob_resp.status_code == 422
