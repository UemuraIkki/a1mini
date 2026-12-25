"""JSON, multipart, WebSocket and JPEG APIs for the local controller."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import suppress
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import Field, JsonValue, SecretStr
from starlette.datastructures import UploadFile

from a1mini.config import Mode, PublicSettings, Settings
from a1mini.gcode.pipeline import JobPipeline
from a1mini.gcode.planar_trace import (
    PlanarTraceRequest,
    PlanarTraceStartRequest,
    TextPathsRequest,
    build_text_paths,
    compile_planar_xy_trace,
)
from a1mini.gcode.slicer import SlicerBridge, SlicerNotInstalledError
from a1mini.gcode.templates import generate_end_gcode, generate_start_gcode
from a1mini.gcode.text_print import TextPrintSpec, generate_text_print_gcode
from a1mini.jobs import (
    PrintOptions,
    SampleKind,
    build_request,
    generate_sample,
    list_jobs,
    list_processors,
    load_job,
    submit_print,
    validate_source,
)
from a1mini.models import (
    BedTemp,
    CalibrationConfig,
    CameraListResponse,
    Model,
    NozzleTemp,
    Preset,
    ProcessorStep,
    SpeedLevel,
    ThermalProfile,
)
from a1mini.presets.store import PresetStore
from a1mini.printer.discovery import discover_printers
from a1mini.printer.manager import PrinterManager

router = APIRouter(prefix="/api")
MAX_UPLOAD_BYTES = 128 * 1024 * 1024
NO_CACHE = {"Cache-Control": "no-store"}


def _manager(request: Request) -> PrinterManager:
    return request.app.state.printer_manager


Manager = Annotated[PrinterManager, Depends(_manager)]


class SettingsUpdate(Model):
    mode: Mode | None = None
    host: str | None = None
    serial: str | None = None
    slicer_path: str | None = None
    ams_enabled: bool | None = None
    access_code: SecretStr | None = None
    webcam_device: str | None = None
    webcam_resolution: str | None = None
    webcam_fps: int | None = Field(default=None, ge=1, le=30)
    webcam_rotation: Literal[0, 90, 180, 270] | None = None


class ConnectionTest(SettingsUpdate):
    slicer_path: None = None
    ams_enabled: None = None
    webcam_device: None = None
    webcam_resolution: None = None
    webcam_fps: None = None
    webcam_rotation: None = None


class BuildOptions(Model):
    preset_id: str = "pla_balanced_stock"
    calibration: dict[str, JsonValue] | None = None
    thermal: dict[str, JsonValue] | None = None
    processors: list[ProcessorStep] | None = None
    overrides: dict[str, JsonValue] | None = None
    sample_max_points: int = Field(default=40000, ge=0)
    ams_mapping: list[int] | None = None


class BuildInput(BuildOptions):
    file_path: Path | None = None
    gcode: str | list[str] | None = None
    raw_gcode: str | list[str] | None = None
    direct_gcode: str | list[str] | None = None
    gcode_3mf: Path | None = None
    model_stl: Path | None = None
    direct: bool = False
    plate: int = Field(default=1, ge=1)
    slicer_profiles: list[Path] = Field(default_factory=list)
    slicer_filament_profiles: list[Path] = Field(default_factory=list)
    slicer_search_dirs: list[Path] = Field(default_factory=list)


class ValidationInput(Model):
    gcode: str | None = None
    file_path: Path | None = None
    plate: int = Field(default=1, ge=1)


class SampleInput(BuildOptions):
    kind: SampleKind


class TextPrintInput(BuildOptions, TextPrintSpec):
    pass


class TemperatureInput(Model):
    nozzle_c: NozzleTemp | None = None
    bed_c: BedTemp | None = None


class SpeedInput(Model):
    speed_level: SpeedLevel


class LightInput(Model):
    on: bool


class GCodeInput(Model):
    line: str


class TemplateInput(Model):
    calibration: CalibrationConfig = Field(default_factory=CalibrationConfig)
    thermal: ThermalProfile = Field(default_factory=ThermalProfile)
    final_z: float = Field(default=0, ge=0, le=180)
    ams_enabled: bool = False
    xyz_absolute: bool = True
    extruder_absolute: bool = False


async def _body_and_file(request: Request, directory: Path) -> tuple[dict, Path | None]:
    content_type = request.headers.get("content-type", "").split(";", 1)[0].lower()
    if content_type != "multipart/form-data":
        values = await request.json()
        if not isinstance(values, dict):
            raise ValueError("Expected a JSON object")
        return values, None
    async with request.form(max_files=1, max_fields=24, max_part_size=MAX_UPLOAD_BYTES) as form:
        options = form.get("options")
        values = json.loads(options) if isinstance(options, str) else {}
        if not isinstance(values, dict):
            raise ValueError("Multipart options must contain a JSON object")
        for key, value in form.items():
            if isinstance(value, str) and key != "options":
                if key in {
                    "calibration",
                    "thermal",
                    "processors",
                    "overrides",
                    "plate",
                    "direct",
                    "sample_max_points",
                    "ams_mapping",
                    "slicer_profiles",
                    "slicer_filament_profiles",
                    "slicer_search_dirs",
                }:
                    value = json.loads(value)
                values[key] = value
        upload = form.get("file")
        if upload is None:
            return values, None
        if not isinstance(upload, UploadFile) or not upload.filename:
            raise ValueError("Expected a file upload in the file field")
        filename = Path(upload.filename.replace("\\", "/")).name
        if not filename.lower().endswith((".gcode", ".gcode.3mf", ".stl")):
            raise ValueError("Expected a .gcode, .gcode.3mf, or .stl upload")
        path = directory / filename
        if upload.size is not None and upload.size > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "Upload exceeds 128 MiB")
        with path.open("wb") as destination:
            remaining = MAX_UPLOAD_BYTES
            while chunk := await upload.read(1024 * 1024):
                remaining -= len(chunk)
                if remaining < 0:
                    raise HTTPException(413, "Upload exceeds 128 MiB")
                await run_in_threadpool(destination.write, chunk)
        return values, path


def _local_path(settings: Settings, path: Path) -> Path:
    path = path.resolve(strict=True)
    if any(
        path.is_relative_to(root.resolve()) for root in (settings.data_dir, settings.output_dir)
    ):
        return path
    raise ValueError(
        "JSON file paths must be inside the data or output directory. Upload other files."
    )


def _status(manager: PrinterManager):
    with manager.session() as (_, client):
        return client.get_status()


def _camera(manager: PrinterManager, source: str | None = None) -> bytes:
    return manager.capture_camera(source)


@router.get("/health")
def health():
    return {"status": "ok"}


@router.get("/status")
def status(manager: Manager):
    return _status(manager)


@router.websocket("/ws/status")
async def status_socket(websocket: WebSocket):
    from .app import is_local_origin

    origin = websocket.headers.get("origin")
    if origin and not is_local_origin(origin, websocket.headers.get("host", "")):
        await websocket.close(code=1008)
        return
    await websocket.accept()
    manager = websocket.app.state.printer_manager
    try:
        while True:
            status = await run_in_threadpool(_status, manager)
            await websocket.send_json(status.model_dump(mode="json"))
            with suppress(TimeoutError):
                async with asyncio.timeout(1):
                    while (await websocket.receive())["type"] != "websocket.disconnect":
                        pass
                    break
    except (WebSocketDisconnect, OSError):
        return


@router.get("/cameras")
def cameras(manager: Manager) -> CameraListResponse:
    return manager.list_cameras()


@router.get("/camera/frame")
def camera_frame(manager: Manager, source: str | None = None):
    try:
        frame = _camera(manager, source)
    except KeyError:
        raise HTTPException(404, "Unknown camera source") from None
    return Response(frame, media_type="image/jpeg", headers=NO_CACHE)


@router.get("/camera/stream")
async def camera_stream(request: Request, manager: Manager, source: str | None = None):
    if source in (None, "printer"):
        first = await run_in_threadpool(_camera, manager, source)

        async def poll_frames() -> AsyncIterator[bytes]:
            frame = first
            while not await request.is_disconnected():
                yield (
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(frame)).encode()
                    + b"\r\n\r\n"
                    + frame
                    + b"\r\n"
                )
                await asyncio.sleep(1)
                try:
                    frame = await run_in_threadpool(_camera, manager, source)
                except (ConnectionError, OSError, ValueError):
                    break

        return StreamingResponse(
            poll_frames(),
            media_type="multipart/x-mixed-replace; boundary=frame",
            headers=NO_CACHE,
        )

    settings = manager.settings
    try:
        stream = manager.webcam.get_stream(
            configured_device=settings.webcam_device,
            resolution=settings.webcam_resolution,
            fps=settings.webcam_fps,
            source=source,
            rotation=settings.webcam_rotation,
        )
    except KeyError:
        raise HTTPException(404, "Unknown camera source") from None

    stream.acquire_consumer()
    try:
        first_seq, first = await run_in_threadpool(stream.wait_next_frame, 0, 8.0)
    except BaseException:
        stream.release_consumer()
        raise

    async def live_frames() -> AsyncIterator[bytes]:
        seq = first_seq
        frame = first
        try:
            while not await request.is_disconnected():
                yield (
                    b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                    + str(len(frame)).encode()
                    + b"\r\n\r\n"
                    + frame
                    + b"\r\n"
                )
                try:
                    seq, frame = await run_in_threadpool(stream.wait_next_frame, seq, 5.0)
                except (ConnectionError, OSError, ValueError, TimeoutError):
                    break
        finally:
            stream.release_consumer()

    return StreamingResponse(
        live_frames(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers=NO_CACHE,
    )


@router.get("/settings")
def read_settings(manager: Manager) -> PublicSettings:
    return manager.settings.to_public()


@router.put("/settings")
def update_settings(updates: SettingsUpdate, manager: Manager) -> PublicSettings:
    return manager.save_settings(updates.model_dump(exclude_none=True)).to_public()


@router.post("/connection/test")
def connection_test(manager: Manager, overrides: ConnectionTest | None = None):
    overrides = overrides or ConnectionTest()
    return manager.test_connection(
        overrides.mode,
        host=overrides.host,
        serial=overrides.serial,
        access_code=overrides.access_code.get_secret_value()
        if overrides.access_code is not None
        else None,
    )


@router.get("/connection/discover")
def discover():
    return discover_printers()


@router.get("/presets")
def get_presets(manager: Manager):
    return PresetStore(manager.settings.data_dir).list()


@router.get("/presets/{preset_id}")
def get_preset(preset_id: str, manager: Manager):
    try:
        return PresetStore(manager.settings.data_dir).get(preset_id)
    except ValueError:
        raise HTTPException(404, "Unknown preset") from None


@router.post("/presets", status_code=201)
def create_preset(preset: Preset, manager: Manager):
    store = PresetStore(manager.settings.data_dir)
    with manager.print_lock:
        if any(existing.id == preset.id for existing in store.list()):
            raise HTTPException(409, "Preset already exists")
        store.save(preset)
    return preset


@router.put("/presets/{preset_id}")
def update_preset(preset_id: str, preset: Preset, manager: Manager):
    if preset.id != preset_id:
        raise ValueError("Preset ID must match the URL")
    with manager.print_lock:
        get_preset(preset_id, manager)
        PresetStore(manager.settings.data_dir).save(preset)
    return preset


@router.delete("/presets/{preset_id}", status_code=204)
def delete_preset(preset_id: str, manager: Manager):
    with manager.print_lock:
        PresetStore(manager.settings.data_dir).delete(preset_id)
    return Response(status_code=204)


@router.get("/processors")
def processors(manager: Manager):
    return list_processors(manager.settings)


def slicer_info(settings: Settings) -> dict:
    try:
        path = SlicerBridge(settings.slicer_path).discover()
    except SlicerNotInstalledError as exc:
        return {"available": False, "path": None, "detail": str(exc)}
    return {"available": True, "path": str(path)}


@router.get("/slicer/info")
def slicer(manager: Manager):
    return slicer_info(manager.settings)


@router.post("/jobs/validate")
async def validate(request: Request, manager: Manager):
    settings = manager.settings
    with TemporaryDirectory() as temporary:
        values, upload = await _body_and_file(request, Path(temporary))
        inputs = ValidationInput.model_validate(values)
        if upload is not None and inputs.file_path is not None:
            raise ValueError("Provide a file upload or JSON file_path")
        source = upload or (_local_path(settings, inputs.file_path) if inputs.file_path else None)
        return await run_in_threadpool(
            validate_source, settings, inputs.gcode, source, inputs.plate
        )


def _build(settings: Settings, inputs: BuildInput, upload: Path | None):
    options = inputs.model_dump()
    options["processors"] = inputs.processors
    gcode = options.pop("gcode")
    if gcode is not None:
        if options["raw_gcode"] is not None:
            raise ValueError("Provide gcode or raw_gcode")
        options["raw_gcode"] = gcode
    for key in ("file_path", "gcode_3mf", "model_stl"):
        if options[key] is not None:
            if upload is not None:
                raise ValueError("Provide a file upload or a local source")
            options[key] = _local_path(settings, options[key])
    for key in ("slicer_profiles", "slicer_filament_profiles", "slicer_search_dirs"):
        options[key] = [_local_path(settings, path) for path in options[key]]
    if upload is not None:
        options["file_path"] = upload
    return JobPipeline(settings).build(build_request(**options))


@router.post("/jobs/build")
async def build(request: Request, manager: Manager):
    with TemporaryDirectory() as temporary:
        values, upload = await _body_and_file(request, Path(temporary))
        inputs = BuildInput.model_validate(values)
        return await run_in_threadpool(_build, manager.settings, inputs, upload)


@router.post("/jobs/sample")
def sample(inputs: SampleInput, manager: Manager):
    settings = manager.settings
    _, lines = generate_sample(settings, inputs.kind)
    overrides = inputs.model_dump(exclude={"kind", "processors"})
    if inputs.kind == "fullcontrol_wave_vase" and "preset_id" not in inputs.model_fields_set:
        overrides["preset_id"] = "fullcontrol_nonplanar"
    return JobPipeline(settings).build(
        build_request(
            raw_gcode=lines,
            direct=inputs.kind == "fullcontrol_wave_vase",
            processors=inputs.processors,
            **overrides,
        )
    )


def _merge_dicts(base: dict, patch: dict) -> dict:
    merged = dict(base)
    for key, value in patch.items():
        if isinstance(merged.get(key), dict) and isinstance(value, dict):
            merged[key] = _merge_dicts(merged[key], value)
        else:
            merged[key] = value
    return merged


@router.post("/jobs/text")
def build_text_print(inputs: TextPrintInput, manager: Manager):
    settings = manager.settings
    selected = PresetStore(settings.data_dir).get(inputs.preset_id)
    overrides = dict(inputs.overrides or {})
    overrides.setdefault("layer_height_mm", inputs.layer_height_mm)
    req = build_request(
        raw_gcode=[],
        direct=False,
        preset_id=inputs.preset_id,
        calibration=inputs.calibration,
        thermal=inputs.thermal,
        processors=inputs.processors,
        overrides=overrides,
        sample_max_points=inputs.sample_max_points,
        ams_mapping=inputs.ams_mapping,
    )
    effective = Preset.model_validate(_merge_dicts(selected.model_dump(), req.overrides))
    spec = TextPrintSpec.model_validate(inputs.model_dump(include=set(TextPrintSpec.model_fields)))
    lines = generate_text_print_gcode(
        spec,
        filament_diameter_mm=effective.filament.diameter_mm,
        thermal=effective.thermal,
    )
    req.raw_gcode = lines
    return JobPipeline(settings).build(req)


@router.get("/jobs")
def get_jobs(manager: Manager, limit: Annotated[int, Field(ge=1, le=100)] = 30):
    return list_jobs(manager.settings, limit)


@router.get("/jobs/{job_id}")
def get_job(job_id: str, manager: Manager):
    return load_job(manager.settings, job_id)


@router.get("/jobs/{job_id}/toolpath")
def toolpath(job_id: str, manager: Manager):
    return FileResponse(get_job(job_id, manager).toolpath_path, media_type="application/json")


@router.get("/jobs/{job_id}/preview.png")
def preview(job_id: str, manager: Manager):
    return FileResponse(get_job(job_id, manager).preview_path, media_type="image/png")


@router.get("/jobs/{job_id}/download")
def download(job_id: str, manager: Manager):
    archive = get_job(job_id, manager).archive_path
    if archive is None:
        raise HTTPException(404, "Job has no print archive")
    return FileResponse(archive, media_type="model/3mf", filename=archive.name)


@router.post("/jobs/{job_id}/print")
def print_job(job_id: str, manager: Manager, options: PrintOptions | None = None):
    result = submit_print(manager, options or PrintOptions(), job_id=job_id)
    match result["status"]:
        case "confirmation_required":
            return JSONResponse(result, status_code=409)
        case "validation_failed":
            return JSONResponse(result, status_code=422)
    return result


@router.post("/control/pause")
def pause(manager: Manager):
    return manager.control("pause")


@router.post("/control/resume")
def resume(manager: Manager):
    return manager.control("resume")


@router.post("/control/stop")
def stop(manager: Manager):
    return manager.control("stop")


@router.post("/control/speed")
def set_speed(inputs: SpeedInput, manager: Manager):
    return manager.control("set_speed_level", inputs.speed_level)


@router.post("/control/light")
def set_light(inputs: LightInput, manager: Manager):
    return manager.control("set_chamber_light", inputs.on)


@router.post("/control/temperatures")
def set_temperatures(inputs: TemperatureInput, manager: Manager):
    return manager.control("set_temperatures", inputs.nozzle_c, inputs.bed_c)


@router.post("/control/gcode")
def send_gcode(inputs: GCodeInput, manager: Manager):
    return manager.control("send_gcode_line", inputs.line)


@router.get("/files")
def files(manager: Manager, path: str = "/"):
    with manager.session() as (_, client):
        return client.list_files(path)


@router.post("/templates/preview")
def templates(inputs: TemplateInput):
    start = generate_start_gcode(
        inputs.calibration,
        inputs.thermal,
        ams_enabled=inputs.ams_enabled,
        xyz_absolute=inputs.xyz_absolute,
        extruder_absolute=inputs.extruder_absolute,
    )
    end = generate_end_gcode(inputs.final_z, z_offset_mm=inputs.calibration.effective_z_offset_mm)
    return {"start_gcode": "\n".join(start) + "\n", "end_gcode": "\n".join(end) + "\n"}


@router.post("/motion/text-paths")
def motion_text_paths(inputs: TextPathsRequest):
    return build_text_paths(inputs)


@router.post("/motion/trace/preview")
def motion_trace_preview(inputs: PlanarTraceRequest):
    return compile_planar_xy_trace(inputs)


@router.post("/motion/trace/start")
def motion_trace_start(inputs: PlanarTraceStartRequest, manager: Manager):
    plan = compile_planar_xy_trace(inputs)
    if manager.settings.mode == "lan" and not inputs.confirm_safety_checked:
        return JSONResponse(
            {
                "status": "confirmation_required",
                "mode": "lan",
                "plan": plan.model_dump(mode="json"),
            },
            status_code=409,
        )
    try:
        return manager.trace_runner.start(manager, plan)
    except RuntimeError as exc:
        raise HTTPException(409, str(exc)) from None


@router.get("/motion/trace/status")
def motion_trace_status(manager: Manager):
    return manager.trace_runner.status()


@router.post("/motion/trace/stop")
def motion_trace_stop(manager: Manager):
    return manager.trace_runner.stop()
