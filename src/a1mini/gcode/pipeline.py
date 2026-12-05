"""Build validated print jobs and publish their local artifacts together."""

import json
from collections.abc import Mapping
from itertools import chain
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

from a1mini.config import Settings
from a1mini.models import BuildJobRequest, BuildJobResult, Preset, ProcessorStep, StockSettings
from a1mini.presets.store import PresetStore

from ._motion import MotionState
from .packer import pack_gcode_to_3mf, render_preview, unpack_gcode_from_3mf
from .parser import parse_gcode
from .processors import ProcessorContext, ProcessorRegistry
from .processors.direct_gcode import detect_body_modes, strip_foreign_headers, unwrap_stock_sections
from .slicer import SlicerBridge
from .templates import STOCK_MARKERS, generate_end_gcode, generate_start_gcode
from .validator import validate_gcode


def _merge(base: dict, overrides: Mapping) -> dict:
    result = dict(base)
    for key, value in overrides.items():
        original = result.get(key)
        result[key] = (
            _merge(original, value)
            if isinstance(original, dict)
            and isinstance(
                value,
                Mapping,
            )
            else value
        )
    return result


def _lines(gcode: str | list[str]) -> list[str]:
    if isinstance(gcode, str):
        return gcode.splitlines()
    return [line for chunk in gcode for line in chunk.splitlines()]


def assemble_gcode(body: list[str], preset: Preset, *, ams_enabled: bool) -> list[str]:
    """Wrap an already processed G-code body using the effective preset."""
    xyz, extruder = detect_body_modes(body)
    start = generate_start_gcode(
        preset.calibration,
        preset.thermal,
        xyz_absolute=xyz,
        extruder_absolute=extruder,
        ams_enabled=ams_enabled,
        template=preset.start_template,
    )
    state = MotionState()
    for line in chain(start, body):
        state.consume(line)
    end = generate_end_gcode(
        state.position[2],
        template=preset.end_template,
        z_offset_mm=state.bed_z_offset,
        xy_origin_reset=state.position[:2] if any(state.offset[:2]) else None,
    )
    return [*start, *body, *end]


class JobPipeline:
    def __init__(
        self,
        settings: Settings,
        *,
        slicer: SlicerBridge | None = None,
        presets: PresetStore | None = None,
        processors: ProcessorRegistry | None = None,
    ) -> None:
        self.settings = settings
        self.slicer = slicer or SlicerBridge(settings.slicer_path)
        self.presets = presets or PresetStore(settings.data_dir)
        self.processors = processors or ProcessorRegistry()
        if processors is None:
            self.processors.load_plugins(settings.data_dir / "user_processors")

    def _source(self, request: BuildJobRequest, preset: Preset, stage: Path) -> list[str]:
        if request.raw_gcode is not None:
            return unwrap_stock_sections(_lines(request.raw_gcode))
        if request.direct_gcode is not None:
            return unwrap_stock_sections(_lines(request.direct_gcode))
        if request.gcode_3mf is not None:
            lines = unpack_gcode_from_3mf(request.gcode_3mf, request.plate).splitlines()
        else:
            assert request.model_stl is not None
            sliced_path = self.slicer.slice_to_3mf(
                request.model_stl,
                stage / "slicer-output.3mf",
                profiles=request.slicer_profiles,
                filament_profiles=request.slicer_filament_profiles,
                search_dirs=request.slicer_search_dirs,
                material=preset.filament.material,
                thermal=preset.thermal,
                layer_height_mm=preset.layer_height_mm,
            )
            lines = unpack_gcode_from_3mf(sliced_path, request.plate).splitlines()
            sliced_path.unlink()
        if any(line.strip() in STOCK_MARKERS for line in lines):
            return unwrap_stock_sections(lines)
        return strip_foreign_headers(lines, sliced=True)

    def _process(
        self,
        body: list[str],
        preset: Preset,
        *,
        is_direct: bool,
    ) -> list[str]:
        steps = preset.processors
        if is_direct and not any(step.name == "direct_gcode" for step in steps):
            steps = [ProcessorStep(name="direct_gcode"), *steps]
        for step in steps:
            if not step.enabled:
                continue
            processor = self.processors.get(step.name)
            body = _lines(
                processor.process(
                    body,
                    ProcessorContext(params=step.params, layer_height_mm=preset.layer_height_mm),
                )
            )
        if any(line.strip() in STOCK_MARKERS for line in body):
            raise ValueError("A processor inserted reserved A1 mini stock markers")
        return body

    def build(self, request: BuildJobRequest) -> BuildJobResult:
        selected = self.presets.get(request.preset_id)
        preset = Preset.model_validate(_merge(selected.model_dump(), request.overrides))
        job_id = uuid4().hex
        root = self.settings.output_dir
        root.mkdir(parents=True, exist_ok=True)
        destination = root / job_id
        archive = f"{job_id}.gcode.3mf"
        with TemporaryDirectory(prefix=".build-", dir=root) as temporary:
            stage = Path(temporary)
            body = self._source(request, preset, stage)
            body = self._process(body, preset, is_direct=request.direct_gcode is not None)
            ams_enabled = preset.ams_enabled or self.settings.ams_enabled
            lines = assemble_gcode(body, preset, ams_enabled=ams_enabled)
            analysis, layers = parse_gcode(
                lines, request.sample_max_points, filament=preset.filament
            )
            stock = StockSettings.from_preset(preset, ams_enabled)
            report = validate_gcode(
                lines,
                allow_nonplanar=preset.allow_nonplanar,
                trusted_stock=stock is not None,
            )
            preview = render_preview(layers)
            (stage / "preview.png").write_bytes(preview)
            (stage / "plate_1.gcode").write_bytes(("\n".join(lines) + "\n").encode())
            ams_mapping = (
                request.ams_mapping if request.ams_mapping is not None else preset.ams_mapping
            )
            report_data = {
                **report.model_dump(),
                "analysis": analysis.model_dump(),
                "job": {
                    "preset_id": preset.id,
                    "effective_preset": preset.model_dump(),
                    "stock_ams_enabled": ams_enabled,
                    "ams_mapping": ams_mapping,
                },
            }
            (stage / "report.json").write_text(
                json.dumps(report_data, indent=2) + "\n", encoding="utf-8"
            )
            (stage / "toolpath.json").write_text(
                json.dumps([layer.model_dump() for layer in layers], separators=(",", ":")) + "\n",
                encoding="utf-8",
            )
            if report.is_valid:
                pack_gcode_to_3mf(
                    lines,
                    stage / archive,
                    analysis=analysis,
                    layers=layers,
                    filament=preset.filament,
                    preview_png=preview,
                    stock_settings=stock,
                )
            result = BuildJobResult(
                job_id=job_id,
                preset_id=preset.id,
                output_dir=destination,
                archive_path=destination / archive if report.is_valid else None,
                gcode_path=destination / "plate_1.gcode",
                report_path=destination / "report.json",
                toolpath_path=destination / "toolpath.json",
                preview_path=destination / "preview.png",
                report=report,
                analysis=analysis,
                ams_mapping=ams_mapping,
                effective_preset=preset,
                stock_ams_enabled=ams_enabled,
            )
            stage.rename(destination)
        return result
