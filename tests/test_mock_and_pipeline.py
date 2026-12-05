import json
from io import BytesIO
from stat import S_IMODE

from PIL import Image

from a1mini.config import Settings
from a1mini.gcode.pipeline import JobPipeline
from a1mini.models import BuildJobRequest, CalibrationConfig
from a1mini.printer.mock_client import MockPrinterClient

GCODE = "G90\nM83\nG0 X20 Y20 Z0.2 F1800\nG1 X40 E1 F900\n"


def test_settings_save_uses_canonical_lan_and_keeps_secret_out_of_json(tmp_path):
    dotenv = tmp_path / ".env"
    dotenv.write_text("A1MINI_DATA_DIR=./data\nA1MINI_ACCESS_CODE=old-example\n")
    settings = Settings(_env_file=dotenv, mode="mock", data_dir=tmp_path)
    updated = settings.save_settings({"mode": "live", "access_code": "new-example"})
    assert updated.mode == "lan"
    assert updated.to_public().access_code == "****mple"
    assert S_IMODE(dotenv.stat().st_mode) == 0o600
    assert "A1MINI_DATA_DIR=./data" in dotenv.read_text()
    assert json.loads((tmp_path / "settings.json").read_text())["mode"] == "lan"
    assert "access_code" not in (tmp_path / "settings.json").read_text()
    assert Settings(_env_file=dotenv, data_dir=tmp_path).access_code.get_secret_value() == (
        "new-example"
    )


def test_mock_pipeline_runs_all_phases_and_captures_jpeg(tmp_path):
    settings = Settings(
        _env_file=None, mode="mock", data_dir=tmp_path / "data", output_dir=tmp_path / "output"
    )
    job = JobPipeline(settings).build(BuildJobRequest(raw_gcode=GCODE))
    assert job.report.is_valid and job.archive_path
    client = MockPrinterClient(settings)
    assert client.get_status().phase == "IDLE"
    client.upload_file(job.archive_path, "test.gcode.3mf")
    client.start_print("test.gcode.3mf", CalibrationConfig(flow_dynamics_calibration=True))
    for phase, seconds in (
        ("PREHEATING", 8),
        ("VIBRATION_CALIBRATION", 5),
        ("BED_LEVELING", 5),
        ("FLOW_CALIBRATION", 4),
    ):
        assert client.get_status().phase == phase
        client.advance(seconds)
    assert client.get_status().phase == "PRINTING"
    client.pause()
    progress = client.get_status().progress_percent
    client.advance(500)
    assert client.get_status().phase == "PAUSED"
    assert client.get_status().progress_percent == progress
    client.resume()
    client.advance(500)
    assert client.get_status().phase == "FINISH"
    assert client.get_status().progress_percent == 100
    with Image.open(BytesIO(client.capture_camera())) as image:
        assert (image.format, image.size) == ("JPEG", (640, 360))
        image.load()


def test_build_rejects_ambiguous_heater_targets_before_packaging(tmp_path):
    settings = Settings(
        _env_file=None, mode="mock", data_dir=tmp_path / "data", output_dir=tmp_path / "output"
    )
    result = JobPipeline(settings).build(BuildJobRequest(raw_gcode=GCODE + "M104 S310 S220\n"))
    assert not result.report.is_valid
    assert result.archive_path is None
