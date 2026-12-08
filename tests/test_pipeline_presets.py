import json
from pathlib import Path

import pytest

from a1mini.config import Settings
from a1mini.gcode.packer import unpack_gcode_from_3mf
from a1mini.gcode.pipeline import JobPipeline
from a1mini.gcode.slicer import SlicerBridge, SlicerNotInstalledError, flatten_profile_json
from a1mini.models import BuildJobRequest, Preset
from a1mini.presets.store import PresetStore

BODY = "G90\nM83\nG1 X30 Y30 Z.2 F1200\nG1 X50 E1\n"


@pytest.fixture(autouse=True)
def isolate_settings(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("A1MINI_MODE", "mock")
    for key in ("HOST", "SERIAL", "ACCESS_CODE", "OUTPUT_DIR", "DATA_DIR", "SLICER_PATH"):
        monkeypatch.delenv(f"A1MINI_{key}", raising=False)


def settings_for(tmp_path):
    return Settings(
        _env_file=None, mode="mock", data_dir=tmp_path / "data", output_dir=tmp_path / "output"
    )


def test_settings_load_non_secret_overrides_and_mask_access_code(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    (data / "settings.json").write_text(
        json.dumps(
            {
                "host": "example.invalid",
                "access_code": "ignored",
                "mode": "mock",
            }
        )
    )
    settings = Settings(_env_file=None, data_dir=data, access_code="12345678")
    public = settings.to_public()
    assert public.mode == "mock"
    assert public.host == "example.invalid"
    assert public.access_code == "****5678"
    assert public.has_access_code
    assert "12345678" not in settings.model_dump_json()
    assert Settings(_env_file=None).to_public().has_access_code is False


def test_presets_are_complete_and_custom_presets_round_trip(tmp_path):
    store = PresetStore(tmp_path / "data")
    assert {item.id for item in store.list()} == {
        "pla_balanced_stock",
        "pla_fast_quiet",
        "petg_brick_strong",
        "pla_temp_tower_gradient",
        "fullcontrol_nonplanar",
        "tpu_gentle_direct",
    }
    store.save(Preset(id="custom", name="Custom"))
    assert PresetStore(tmp_path / "data").get("custom").name == "Custom"


def test_pipeline_packages_valid_input_and_persists_artifacts(tmp_path):
    pipeline = JobPipeline(settings_for(tmp_path))
    result = pipeline.build(
        BuildJobRequest(
            raw_gcode=BODY,
            preset_id="pla_balanced_stock",
            overrides={"thermal": {"nozzle_initial_layer_c": 215}},
        )
    )
    assert result.report.is_valid
    assert result.archive_path.is_file()
    assert result.archive_path.parent == tmp_path / "output" / result.job_id
    expected = {
        f"{result.job_id}.gcode.3mf",
        "plate_1.gcode",
        "report.json",
        "toolpath.json",
        "preview.png",
    }
    assert {item.name for item in result.archive_path.parent.iterdir()} == expected
    gcode = unpack_gcode_from_3mf(result.archive_path)
    assert "M109 S215" in gcode
    assert gcode.count("A1MINI_STOCK_START_BEGIN") == 1
    assert result.archive_path.with_name("plate_1.gcode").read_text() == gcode
    assert json.loads(result.archive_path.with_name("report.json").read_text())["is_valid"]


def test_pipeline_rewraps_prior_job_and_blocks_invalid_input(tmp_path):
    pipeline = JobPipeline(settings_for(tmp_path))
    result = pipeline.build(BuildJobRequest(raw_gcode=BODY))
    wrapped = pipeline.build(BuildJobRequest(gcode_3mf=result.archive_path))
    assert wrapped.report.is_valid
    assert unpack_gcode_from_3mf(wrapped.archive_path).count("A1MINI_STOCK_START_BEGIN") == 1
    invalid = pipeline.build(BuildJobRequest(raw_gcode=BODY + "M112\n"))
    assert not invalid.report.is_valid
    assert invalid.archive_path is None
    assert (invalid.output_dir / "report.json").is_file()


def test_direct_input_defaults_to_centering(tmp_path):
    pipeline = JobPipeline(settings_for(tmp_path))
    result = pipeline.build(BuildJobRequest(direct_gcode=BODY))
    assert result.report.is_valid
    assert result.analysis.bounding_box.x_min == 80
    assert result.analysis.bounding_box.x_max == 100


def test_profile_inheritance_flattens_and_detects_cycles(tmp_path):
    profiles = tmp_path / "profiles"
    profiles.mkdir()
    (profiles / "base.json").write_text('{"a":1,"b":2}')
    middle = profiles / "middle.json"
    middle.write_text('{"inherits":"base","b":3}')
    child = tmp_path / "child.json"
    child.write_text('{"inherits":"middle","c":4}')
    assert flatten_profile_json(child, [profiles]) == {"a": 1, "b": 3, "c": 4}
    middle.write_text('{"inherits":"child"}')
    with pytest.raises(ValueError, match="cycle"):
        flatten_profile_json(child, [profiles])


def test_slicer_missing_explicit_path_is_actionable(tmp_path):
    with pytest.raises(SlicerNotInstalledError, match="A1MINI_SLICER_PATH"):
        SlicerBridge(tmp_path / "no-slicer").discover()


def test_slicer_runs_cli_and_model_pipeline_uses_export(tmp_path):
    executable = tmp_path / "slicer"
    executable.write_text(
        "#!/bin/sh\n"
        'test "$2" = --load-settings || exit 2\n'
        'test -s "$3" || exit 3\n'
        'test "$4 $5 $6" = "--slice 0 --export-3mf" || exit 4\n'
        'test "$8" = --load-filaments || exit 5\n'
        'case "$(cat "$9")" in *\'"nozzle_temperature": ["213"]\'*) ;; *) exit 6 ;; esac\n'
        f'cp "{tmp_path / "fixture.3mf"}" "$7"\n'
    )
    executable.chmod(0o755)
    profile = tmp_path / "profile.json"
    profile.write_text('{"name":"test"}')
    filament = tmp_path / "filament.json"
    filament.write_text('{"nozzle_temperature":["190"]}')
    model = tmp_path / "input.stl"
    model.write_text("solid test\nendsolid test\n")
    pipeline = JobPipeline(settings_for(tmp_path), slicer=SlicerBridge(executable))
    fixture = pipeline.build(BuildJobRequest(raw_gcode=BODY))
    Path(tmp_path / "fixture.3mf").write_bytes(fixture.archive_path.read_bytes())
    job = pipeline.build(
        BuildJobRequest(
            model_stl=model,
            slicer_profiles=[profile],
            slicer_filament_profiles=[filament],
            overrides={"thermal": {"nozzle_c": 213}},
        )
    )
    assert job.report.is_valid
    assert job.archive_path.exists()


def test_pipeline_stock_end_presents_bed_after_body_coordinate_resets(tmp_path):
    from a1mini.gcode._motion import MotionState

    pipeline = JobPipeline(settings_for(tmp_path))
    result = pipeline.build(
        BuildJobRequest(
            raw_gcode="G90\nM83\nG1 X30 Y30 Z165 F1200\nG92 X0 Y0 Z0\nG1 X10 E1\n",
        )
    )
    assert result.report.is_valid
    state = MotionState()
    for line in result.gcode_path.read_text().splitlines():
        state.consume(line)
    assert state.position == pytest.approx((0, 175, 175))


def test_pipeline_replaces_bambu_slicer_lifecycle_and_keeps_body(tmp_path):
    from zipfile import ZipFile

    path = tmp_path / "slice.gcode.3mf"
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "Metadata/plate_1.gcode",
            "\n".join(
                [
                    "; HEADER_BLOCK_START",
                    "metadata",
                    "; HEADER_BLOCK_END",
                    "; EXECUTABLE_BLOCK_START",
                    "M104 S290",
                    "M83",
                    "G1 X-10 E10",
                    "; MACHINE_START_GCODE_END",
                    "; CHANGE_LAYER",
                    "G0 X30 Y30 Z.2 F1200",
                    "; FEATURE: Outer wall",
                    "G1 X40 E1",
                    "; MACHINE_END_GCODE_START",
                    "G1 X-10 E-5",
                    "M104 S0",
                    "; EXECUTABLE_BLOCK_END",
                ]
            ),
        )
    result = JobPipeline(settings_for(tmp_path)).build(BuildJobRequest(gcode_3mf=path))
    assert result.report.is_valid
    assert result.analysis.total_extruded_mm == 1
    assert result.analysis.max_nozzle_temp_c == 220


def test_pipeline_strips_bambu_skippable_timelapse_and_clump_blocks(tmp_path):
    from zipfile import ZipFile

    path = tmp_path / "bambu2.gcode.3mf"
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "Metadata/plate_1.gcode",
            "\n".join(
                [
                    "; HEADER_BLOCK_START",
                    "; HEADER_BLOCK_END",
                    "; EXECUTABLE_BLOCK_START",
                    "; MACHINE_START_GCODE_END",
                    "; CHANGE_LAYER",
                    "G0 X30 Y30 Z0.2 F1200",
                    "; FEATURE: Outer wall",
                    "G1 X40 E1",
                    "; SKIPPABLE_START",
                    "; SKIPTYPE: timelapse",
                    "G1 X-13.0 F3000 ; move to safe pos",
                    "; SKIPTYPE: head_wrap_detect",
                    "G0 X187 Y178 F20000",
                    "; SKIPPABLE_END",
                    "; MACHINE_END_GCODE_START",
                    "; EXECUTABLE_BLOCK_END",
                ]
            ),
        )
    result = JobPipeline(settings_for(tmp_path)).build(BuildJobRequest(gcode_3mf=path))
    assert result.report.is_valid
    assert result.report.errors == []
    assert result.analysis.total_extruded_mm == 1
    gcode_text = result.gcode_path.read_text(encoding="utf-8")
    assert "X-13" not in gcode_text
    assert "X187" not in gcode_text
