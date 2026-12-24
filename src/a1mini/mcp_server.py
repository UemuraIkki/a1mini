"""MCP tools for operating the local A1 mini controller."""

from collections.abc import Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from ftplib import Error as FTPError
from functools import wraps
from io import BytesIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal

from mcp.server.mcpserver import Image, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, TextContent
from PIL import Image as PillowImage
from pydantic import Field, JsonValue, StrictBool

from .config import Mode
from .gcode.parser import parse_gcode
from .gcode.pipeline import JobPipeline
from .jobs import (
    PrintOptions,
    SampleKind,
    build_request,
    generate_sample,
    submit_print,
    validate_source,
)
from .jobs import (
    list_processors as describe_processors,
)
from .models import (
    BedTemp,
    BuildJobResult,
    ConnectionDiagnostics,
    NozzleTemp,
    Preset,
    PrinterStatus,
    ProcessorStep,
    SDFileEntry,
    SpeedLevel,
    ValidationReport,
)
from .presets.store import PresetStore
from .printer.manager import PrinterManager

Plate = Annotated[int, Field(ge=1)]
CameraMetadata = dict[str, str | int]


def _tool_errors[**P, T](function: Callable[P, T]) -> Callable[P, T]:
    @wraps(function)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> T:
        try:
            return function(*args, **kwargs)
        except FileNotFoundError:
            raise ToolError("The requested file or job was not found") from None
        except (OSError, FTPError, EOFError):
            raise ToolError("The printer or local service is unavailable") from None
        except ValueError as exc:
            raise ToolError(str(exc)) from None

    return wrapped


def create_mcp_server(*, manager: PrinterManager | None = None) -> MCPServer:
    printer = manager if manager is not None else PrinterManager.shared()

    @asynccontextmanager
    async def lifespan(server: MCPServer):
        try:
            yield None
        finally:
            printer.close()

    server = MCPServer(
        "a1mini-controller",
        lifespan=lifespan,
        instructions=(
            "Before submitting a print, read status and validate the job. Use the default "
            "upload_and_print dry run, show its summary, and wait for explicit user approval."
        ),
    )

    @server.tool()
    @_tool_errors
    def get_printer_status() -> PrinterStatus:
        """Read the current mode, telemetry, and print phase."""
        with printer.session() as (_, client):
            return client.get_status()

    @server.tool()
    @_tool_errors
    def test_connection(override_mode: Mode | None = None) -> ConnectionDiagnostics:
        """Run read-only diagnostics for the current printer or the requested mode."""
        return printer.test_connection(override_mode)

    @server.tool(structured_output=False)
    @_tool_errors
    def capture_camera(return_image: bool = False, source: str = "printer") -> CallToolResult:
        """Save the latest JPEG from the printer or USB webcam and return its metadata."""
        settings = printer.settings
        try:
            frame = printer.capture_camera(source)
        except KeyError:
            raise ToolError("Unknown camera source") from None
        with PillowImage.open(BytesIO(frame)) as jpeg:
            width, height = jpeg.size
        path = settings.output_dir / "camera" / "latest.jpg"
        path.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
            staged = Path(temp.name)
            try:
                temp.write(frame)
                temp.close()
                staged.replace(path)
            finally:
                staged.unlink(missing_ok=True)
        metadata: CameraMetadata = {
            "path": str(path.resolve()),
            "width": width,
            "height": height,
            "timestamp": datetime.now(UTC).isoformat(),
        }
        content = [
            TextContent(
                type="text",
                text=(f"{metadata['path']} ({width} × {height}, {metadata['timestamp']})"),
            )
        ]
        if return_image:
            content.append(Image(data=frame, format="jpeg").to_image_content())
        return CallToolResult(content=content, structured_content=metadata)

    @server.tool()
    @_tool_errors
    def list_presets() -> list[Preset]:
        """List built-in and user print presets."""
        return PresetStore(printer.settings.data_dir).list()

    @server.tool()
    @_tool_errors
    def get_preset(preset_id: str) -> Preset:
        """Read one preset by ID."""
        return PresetStore(printer.settings.data_dir).get(preset_id)

    @server.tool()
    @_tool_errors
    def save_preset(preset: Preset) -> Preset:
        """Create or replace a user preset with the given ID."""
        PresetStore(printer.settings.data_dir).save(preset)
        return preset

    @server.tool()
    @_tool_errors
    def list_processors() -> list[dict]:
        """List G-code processors and their parameter schemas."""
        return describe_processors(printer.settings)

    @server.tool()
    @_tool_errors
    def generate_sample_gcode(kind: SampleKind) -> dict[str, JsonValue]:
        """Generate a local sample file and return its toolpath analysis."""
        path, lines = generate_sample(printer.settings, kind)
        analysis, _ = parse_gcode(lines, sample_max_points=0)
        return {"path": str(path.resolve()), "analysis": analysis.model_dump(mode="json")}

    @server.tool()
    @_tool_errors
    def validate_gcode(
        gcode: str | None = None,
        file_path: Path | None = None,
        plate: Plate = 1,
    ) -> ValidationReport:
        """Validate inline G-code, a .gcode file, or a plate in a .gcode.3mf file."""
        return validate_source(printer.settings, gcode, file_path, plate)

    @server.tool()
    @_tool_errors
    def build_gcode_3mf(
        gcode: str | list[str] | None = None,
        file_path: Path | None = None,
        preset_id: str = "pla_balanced_stock",
        direct: bool = False,
        calibration: dict[str, JsonValue] | None = None,
        thermal: dict[str, JsonValue] | None = None,
        processors: list[ProcessorStep] | None = None,
        plate: Plate = 1,
        overrides: dict[str, JsonValue] | None = None,
    ) -> BuildJobResult:
        """Build a local job with preview, validation report, and printable archive if valid."""
        request = build_request(
            file_path=file_path,
            raw_gcode=gcode,
            direct=direct,
            preset_id=preset_id,
            calibration=calibration,
            thermal=thermal,
            processors=processors,
            plate=plate,
            overrides=overrides,
        )
        return JobPipeline(printer.settings).build(request)

    @server.tool()
    @_tool_errors
    def upload_and_print(
        job_id: str | None = None,
        archive_path: Path | None = None,
        calibration: dict[str, JsonValue] | None = None,
        confirm_safety_checked: StrictBool = False,
        use_ams: bool | None = None,
        timelapse: bool = False,
        plate: Plate = 1,
    ) -> dict[str, JsonValue]:
        """Revalidate the selected plate and return a dry run unless explicitly confirmed."""
        options = PrintOptions(
            calibration=calibration,
            confirm_safety_checked=confirm_safety_checked,
            use_ams=use_ams,
            timelapse=timelapse,
            plate=plate,
        )
        return submit_print(printer, options, job_id=job_id, archive_path=archive_path)

    @server.tool()
    @_tool_errors
    def control_print(
        action: Literal["pause", "resume", "stop", "set_speed"],
        speed_level: SpeedLevel | None = None,
    ) -> PrinterStatus:
        """Pause, resume, stop, or set speed to silent, standard, sport, or ludicrous."""
        if action == "set_speed":
            if speed_level is None:
                raise ToolError("Setting speed requires speed_level from 1 to 4")
            return printer.control("set_speed_level", speed_level)
        return printer.control(action)

    @server.tool()
    @_tool_errors
    def set_temperatures(
        nozzle_c: NozzleTemp | None = None,
        bed_c: BedTemp | None = None,
    ) -> PrinterStatus:
        """Set one or both heater targets within 0–300 °C nozzle and 0–80 °C bed."""
        return printer.control("set_temperatures", nozzle_c, bed_c)

    @server.tool()
    @_tool_errors
    def list_sd_files(path: str = "/") -> list[SDFileEntry]:
        """List files and directories on the printer's SD card."""
        with printer.session() as (_, client):
            return client.list_files(path)

    return server
