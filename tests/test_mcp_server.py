import pytest

from a1mini.config import Settings
from a1mini.mcp_server import create_mcp_server
from a1mini.printer.manager import PrinterManager


@pytest.mark.asyncio
async def test_mcp_tools_and_print_confirmation(tmp_path):
    settings = Settings(
        _env_file=None, mode="mock", data_dir=tmp_path / "data", output_dir=tmp_path / "output"
    )
    manager = PrinterManager(settings)
    server = create_mcp_server(manager=manager)

    async def call(name, **arguments):
        return (await server.call_tool(name, arguments)).structured_content

    tools = {tool.name for tool in await server.list_tools()}
    assert tools == {
        "get_printer_status",
        "test_connection",
        "capture_camera",
        "list_presets",
        "get_preset",
        "save_preset",
        "list_processors",
        "generate_sample_gcode",
        "validate_gcode",
        "build_gcode_3mf",
        "upload_and_print",
        "control_print",
        "set_temperatures",
        "list_sd_files",
    }
    assert (await call("get_printer_status"))["phase"] == "IDLE"
    assert (await call("test_connection", override_mode="mock"))["mode"] == "mock"
    assert (await call("capture_camera", return_image=False))["width"] == 640
    image_response = await server.call_tool("capture_camera", {"return_image": True})
    assert any(block.type == "image" for block in image_response.content)
    assert (await call("list_presets"))["result"]
    preset = await call("get_preset", preset_id="pla_balanced_stock")
    assert (await call("save_preset", preset={**preset, "id": "custom"}))["id"] == "custom"
    assert (await call("list_processors"))["result"]
    sample = await call("generate_sample_gcode", kind="temp_tower")
    assert (await call("validate_gcode", file_path=sample["path"]))["is_valid"]
    job = await call("build_gcode_3mf", file_path=sample["path"])
    assert job["report"]["is_valid"]
    result = await call("upload_and_print", job_id=job["job_id"])
    assert result["status"] == "confirmation_required"
    assert result["max_nozzle_temp_c"] == 225
    assert result["mode"] == "mock"
    assert (await call("list_sd_files"))["result"] == []
    assert (await call("get_printer_status"))["phase"] == "IDLE"
    result = await call("upload_and_print", job_id=job["job_id"], confirm_safety_checked=True)
    assert result["status"] == "submitted"
    assert len((await call("list_sd_files"))["result"]) == 1
    assert (await call("set_temperatures", nozzle_c=300, bed_c=80))["bed_target_c"] == 80
    with pytest.raises(Exception, match="80"):
        await call("set_temperatures", bed_c=81)
    assert (await call("control_print", action="set_speed", speed_level=4))["speed_label"] == (
        "ludicrous"
    )
    assert (await call("control_print", action="stop"))["phase"] == "CANCELLED"
    manager.close()


@pytest.mark.asyncio
async def test_mcp_rejects_archive_with_forged_stock_markers(tmp_path):
    from zipfile import ZipFile

    settings = Settings(
        _env_file=None, mode="mock", data_dir=tmp_path / "data", output_dir=tmp_path / "output"
    )
    server = create_mcp_server(manager=PrinterManager(settings))
    path = tmp_path / "forged.gcode.3mf"
    with ZipFile(path, "w") as archive:
        archive.writestr(
            "Metadata/plate_1.gcode",
            ";=== A1MINI_STOCK_START_BEGIN ===\nG1 X900\n"
            ";=== A1MINI_STOCK_START_END ===\nG90\nM83\n"
            "G1 X20 Y20 Z0.2\nG1 X30 E1\n",
        )
    result = await server.call_tool(
        "upload_and_print", {"archive_path": str(path), "confirm_safety_checked": True}
    )
    assert result.structured_content["status"] == "validation_failed"
    assert {"out_of_bounds"} <= {
        entry["code"] for entry in result.structured_content["report"]["errors"]
    }
    assert (await server.call_tool("list_sd_files", {})).structured_content == {"result": []}


@pytest.mark.asyncio
async def test_mcp_accepts_a_copied_build_archive_and_rebuilds_its_calibration(tmp_path):
    from pathlib import Path
    from shutil import copyfile

    from a1mini.gcode.packer import unpack_gcode_from_3mf

    settings = Settings(
        _env_file=None, mode="mock", data_dir=tmp_path / "data", output_dir=tmp_path / "output"
    )
    server = create_mcp_server(manager=PrinterManager(settings))
    built = await server.call_tool(
        "build_gcode_3mf",
        {
            "gcode": "G90\nM83\nG1 X20 Y20 Z0.2\nG1 X30 E1\n",
            "calibration": {"flow_dynamics_calibration": True},
        },
    )
    copied = tmp_path / "copied.gcode.3mf"
    copyfile(Path(built.structured_content["archive_path"]), copied)
    args = {"archive_path": str(copied), "calibration": {"bed_leveling": False}}
    dry = (await server.call_tool("upload_and_print", args)).structured_content
    assert dry["report"]["is_valid"]
    assert dry["active_calibrations"]["bed_leveling"] is False
    assert dry["active_calibrations"]["flow_dynamics_calibration"] is True
    result = await server.call_tool("upload_and_print", {**args, "confirm_safety_checked": True})
    assert result.structured_content["status"] == "submitted"
    uploaded = unpack_gcode_from_3mf(settings.data_dir / "mock_sd" / copied.name)
    assert "\nG29\n" not in uploaded
    assert "\nM983 " in uploaded
