"""Shared build, preview, job lookup, and print confirmation operations."""

import json
import re
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from typing import Literal
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from pydantic import Field, JsonValue, StrictBool

from .config import Settings
from .gcode.packer import STOCK_SETTINGS_MEMBER, pack_gcode_to_3mf
from .gcode.parser import parse_gcode
from .gcode.pipeline import JobPipeline, assemble_gcode
from .gcode.processors.direct_gcode import (
    generate_fullcontrol_wave_vase,
    generate_temp_tower_sample,
    unwrap_stock_sections,
)
from .gcode.validator import validate_gcode
from .models import (
    BuildJobRequest,
    BuildJobResult,
    CalibrationConfig,
    GCodeAnalysis,
    Model,
    ProcessorStep,
    StockSettings,
    ValidationIssue,
    ValidationReport,
)
from .printer.base import print_filename
from .printer.manager import PrinterManager

SampleKind = Literal["fullcontrol_wave_vase", "temp_tower"]
JOB_ID = re.compile(r"[0-9a-f]{32}")
MAX_PLATE_BYTES = 128 * 1024 * 1024


def build_request(
    *,
    file_path: Path | None = None,
    raw_gcode: str | list[str] | None = None,
    direct_gcode: str | list[str] | None = None,
    direct: bool = False,
    calibration: dict[str, JsonValue] | None = None,
    thermal: dict[str, JsonValue] | None = None,
    processors: list[ProcessorStep] | None = None,
    overrides: dict[str, JsonValue] | None = None,
    **options,
) -> BuildJobRequest:
    if file_path is not None:
        if (
            raw_gcode is not None
            or direct_gcode is not None
            or any(options.get(key) is not None for key in ("model_stl", "gcode_3mf"))
        ):
            raise ValueError("Provide exactly one build source")
        name = file_path.name.lower()
        if name.endswith(".gcode.3mf"):
            options["gcode_3mf"] = file_path
        elif name.endswith(".stl"):
            options["model_stl"] = file_path
        elif name.endswith(".gcode"):
            raw_gcode = file_path.read_text(encoding="utf-8-sig")
        else:
            raise ValueError("Expected a .gcode, .gcode.3mf, or .stl file")
    if direct and direct_gcode is None:
        if raw_gcode is None:
            raise ValueError("Direct mode requires a .gcode file or inline G-code")
        raw_gcode, direct_gcode = None, raw_gcode
    patch = dict(overrides or {})
    for key, value in (("calibration", calibration), ("thermal", thermal)):
        if value is not None:
            previous = patch.get(key, {})
            if not isinstance(previous, dict):
                raise ValueError(f"{key} overrides must be an object")
            patch[key] = {**previous, **value}
    if processors is not None:
        patch["processors"] = [step.model_dump() for step in processors]
    return BuildJobRequest(
        raw_gcode=raw_gcode,
        direct_gcode=direct_gcode,
        overrides=patch,
        **options,
    )


def generate_sample(settings: Settings, kind: SampleKind) -> tuple[Path, list[str]]:
    generator = {
        "fullcontrol_wave_vase": generate_fullcontrol_wave_vase,
        "temp_tower": generate_temp_tower_sample,
    }[kind]
    lines = generator()
    folder = settings.output_dir / "samples"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{kind}-{uuid4().hex[:12]}.gcode"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path, lines


def load_job(settings: Settings, job_id: str) -> BuildJobResult:
    if not JOB_ID.fullmatch(job_id):
        raise FileNotFoundError("Unknown job")
    root = settings.output_dir / job_id
    archive = root / f"{job_id}.gcode.3mf"
    paths = {
        "output_dir": root,
        "archive_path": archive if archive.is_file() else None,
        "gcode_path": root / "plate_1.gcode",
        "report_path": root / "report.json",
        "toolpath_path": root / "toolpath.json",
        "preview_path": root / "preview.png",
    }
    if not paths["report_path"].is_file():
        raise FileNotFoundError("Unknown job")
    report = json.loads(paths["report_path"].read_text(encoding="utf-8"))
    job = {"preset_id": "unknown", **report.pop("job", {})}
    return BuildJobResult(
        **paths,
        job_id=job_id,
        **job,
        analysis=GCodeAnalysis.model_validate(report.pop("analysis")),
        report=ValidationReport.model_validate(report),
    )


def list_jobs(settings: Settings, limit: int = 30) -> list[BuildJobResult]:
    roots = [
        path
        for path in settings.output_dir.glob("*")
        if JOB_ID.fullmatch(path.name) and (path / "report.json").is_file()
    ]
    roots.sort(key=lambda path: (path / "report.json").stat().st_mtime_ns, reverse=True)
    return [load_job(settings, path.name) for path in roots[:limit]]


def read_validation_source(gcode: str | None, file_path: Path | None, plate: int = 1) -> list[str]:
    if (gcode is None) == (file_path is None):
        raise ValueError("Provide exactly one of gcode or file_path")
    if file_path is not None:
        if file_path.name.lower().endswith(".gcode.3mf"):
            return _archive_plate(file_path, plate)[0]
        if file_path.suffix.lower() != ".gcode":
            raise ValueError("Expected a .gcode or .gcode.3mf file")
        gcode = file_path.read_text(encoding="utf-8-sig")
    return gcode.splitlines()


def _archive_plate(path: Path, plate: int) -> tuple[list[str], StockSettings | None]:
    member = f"Metadata/plate_{plate}.gcode"
    try:
        with ZipFile(path) as archive:
            entries = [info for info in archive.infolist() if info.filename == member]
            if len(entries) != 1:
                raise ValueError(f"Archive must contain exactly one {member}")
            if entries[0].file_size > MAX_PLATE_BYTES:
                raise ValueError("Archived G-code exceeds the size limit")
            contents = archive.read(entries[0]).decode("utf-8-sig").replace("\r\n", "\n")
            configs = [
                info for info in archive.infolist() if info.filename == STOCK_SETTINGS_MEMBER
            ]
            if len(configs) > 1 or (configs and configs[0].file_size > 64 * 1024):
                raise ValueError("Archive stock settings are ambiguous or too large")
            stock = StockSettings.model_validate_json(archive.read(configs[0])) if configs else None
    except (BadZipFile, UnicodeError, RuntimeError, NotImplementedError):
        raise ValueError("Cannot read the archived G-code") from None
    if re.search(r"[\x00-\x08\x0b-\x1f\x7f]", contents):
        raise ValueError("Archived G-code contains unsupported control characters")
    return contents.removesuffix("\n").split("\n"), stock


class PrintOptions(Model):
    calibration: dict[str, JsonValue] | None = None
    confirm_safety_checked: StrictBool = False
    use_ams: bool | None = None
    timelapse: bool = False
    plate: int = Field(default=1, strict=True, ge=1)


def _matching_job(settings: Settings, path: Path) -> BuildJobResult | None:
    root = path.parent
    if (
        root.parent != settings.output_dir.resolve()
        or not JOB_ID.fullmatch(root.name)
        or path.name != f"{root.name}.gcode.3mf"
        or not (root / "report.json").is_file()
    ):
        return None
    return load_job(settings, root.name)


def submit_print(
    manager: PrinterManager,
    options: PrintOptions,
    *,
    job_id: str | None = None,
    archive_path: Path | None = None,
) -> dict:
    if (job_id is None) == (archive_path is None):
        raise ValueError("Provide exactly one of job_id or archive_path")
    with manager.print_lock, manager.session() as (settings, client), TemporaryDirectory() as temp:
        with manager.command_lock:
            stop_generation = manager.stop_generation
        job = load_job(settings, job_id) if job_id is not None else None
        source = job.archive_path if job is not None else archive_path.resolve(strict=True)
        if source is None:
            raise ValueError("Job has no validated print archive")
        if job is None:
            job = _matching_job(settings, source)
        remote = print_filename(source.name)
        snapshot = Path(temp) / remote
        copyfile(source, snapshot)
        lines, stock = _archive_plate(snapshot, options.plate)
        preset = job.effective_preset if job is not None else None
        stock_ams = (
            job.stock_ams_enabled
            if preset is not None
            else (stock.ams_enabled if stock is not None else settings.ams_enabled)
        )
        if preset is None and stock is not None:
            preset = stock.to_preset()
        base = preset.calibration if preset is not None else CalibrationConfig()
        calibration = CalibrationConfig.model_validate(
            {**base.model_dump(), **options.calibration} if options.calibration else base
        )
        updates = set(options.calibration or {})
        if preset is None and updates - {
            "vibration_calibration",
            "bed_leveling",
            "flow_dynamics_calibration",
            "fast_start",
        }:
            raise ValueError(
                "Embedded calibration overrides require a job built by this controller"
            )
        ams = options.use_ams if options.use_ams is not None else stock_ams
        matches_stock = False
        trusted = False
        regenerate = False
        if preset is not None:
            body = unwrap_stock_sections(lines)
            matches_stock = lines == assemble_gcode(body, preset, ams_enabled=stock_ams)
            trusted = matches_stock and StockSettings.from_preset(preset, stock_ams) is not None
            regenerate = matches_stock and (calibration != base or ams != stock_ams)
            if regenerate:
                if options.plate != 1:
                    raise ValueError("Embedded calibration overrides require the built plate 1")
                effective = preset.model_copy(update={"calibration": calibration})
                lines = assemble_gcode(body, effective, ams_enabled=ams)
        report = validate_gcode(
            lines,
            trusted_stock=trusted,
            allow_nonplanar=preset.allow_nonplanar if preset else True,
        )
        if preset is not None and not matches_stock:
            report.errors.append(
                ValidationIssue(
                    severity="error",
                    code="stock_mismatch",
                    message="The archive does not match the job's generated stock sections",
                )
            )
            report.is_valid = False
        analysis, layers = parse_gcode(
            lines,
            sample_max_points=40000 if regenerate else 0,
            **({"filament": preset.filament} if preset is not None else {}),
        )
        active = {
            **calibration.model_dump(),
            "vibration_calibration": calibration.vibration_calibration
            and not calibration.fast_start,
        }
        confirmed = options.confirm_safety_checked is True
        summary = {
            "status": "confirmation_required" if not confirmed else "validation_failed",
            "job_id": job.job_id if job is not None else None,
            "archive_path": str(source.resolve()),
            "filename": remote,
            "mode": settings.mode,
            "plate": options.plate,
            "max_nozzle_temp_c": analysis.max_nozzle_temp_c,
            "max_bed_temp_c": analysis.max_bed_temp_c,
            "bounding_box": analysis.bounding_box.model_dump() if analysis.bounding_box else None,
            "estimated_print_time_s": analysis.estimated_print_time_s,
            "active_calibrations": active,
            "use_ams": ams,
            "timelapse": options.timelapse,
            "embedded_stock_settings": matches_stock,
            "report": report.model_dump(mode="json"),
        }
        if not confirmed:
            return {
                **summary,
                "instructions": (
                    "Review the summary and ask the user to explicitly approve this job before "
                    "calling again with confirm_safety_checked=true."
                    if report.is_valid
                    else "Correct the validation errors before asking for approval."
                ),
            }
        if report.errors or not report.is_valid:
            return summary
        status = client.get_status()
        if not status.connected or status.phase == "UNKNOWN":
            raise ConnectionError("No current printer phase is available")
        if status.phase not in {"IDLE", "FINISH", "CANCELLED", "FAILED"}:
            raise ValueError("A print is already active")
        if regenerate:
            pack_gcode_to_3mf(
                lines,
                snapshot,
                analysis=analysis,
                layers=layers,
                filament=preset.filament,
                stock_settings=StockSettings.from_preset(effective, ams),
            )
        client.upload_file(snapshot, remote)
        with manager.command_lock:
            if stop_generation != manager.stop_generation:
                return {**summary, "status": "cancelled"}
            client.start_print(remote, calibration, ams, options.timelapse, options.plate)
        return {**summary, "status": "submitted"}


def list_processors(settings: Settings) -> list[dict]:
    return [
        {
            "name": processor.name,
            "label": processor.label,
            "description": processor.description,
            "param_schema": processor.param_schema,
        }
        for processor in JobPipeline(settings).processors.list()
    ]


def validate_source(
    settings: Settings,
    gcode: str | None,
    file_path: Path | None,
    plate: int = 1,
) -> ValidationReport:
    if file_path is None or gcode is not None or not file_path.name.lower().endswith(".gcode.3mf"):
        return validate_gcode(
            read_validation_source(gcode, file_path, plate),
            trusted_stock=False,
        )
    lines, stock = _archive_plate(file_path, plate)
    job = _matching_job(settings, file_path.resolve())
    preset = job.effective_preset if job else None
    if preset is not None:
        stock = StockSettings.from_preset(preset, job.stock_ams_enabled)
    trusted = stock is not None and lines == assemble_gcode(
        unwrap_stock_sections(lines),
        stock.to_preset(),
        ams_enabled=stock.ams_enabled,
    )
    return validate_gcode(
        lines,
        trusted_stock=trusted,
        allow_nonplanar=stock.allow_nonplanar if stock else True,
    )
