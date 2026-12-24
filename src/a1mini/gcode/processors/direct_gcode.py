"""Normalize direct/sliced G-code and generate small sample prints."""

import re
from math import cos, hypot, pi, sin, tau

from pydantic import Field

from a1mini.config import BUILD_VOLUME_X, BUILD_VOLUME_Y, BUILD_VOLUME_Z, MAX_NOZZLE_TEMP_C
from a1mini.models import Model

from .._motion import ARCS, AXES, LAYER, MotionState, Point, edit_words, format_number, read_command
from ..parser import parse_gcode
from ..templates import STOCK_END_BEGIN, STOCK_END_END, STOCK_START_BEGIN, STOCK_START_END
from . import GCodeProcessor, ProcessorContext

PREAMBLE_BLOCKS = frozenset(
    {
        "HEADER_BLOCK",
        "CONFIG_BLOCK",
        "THUMBNAIL_BLOCK",
        "MACHINE_START_GCODE",
        "START_GCODE",
    }
)
END_COMMENTS = frozenset(
    {
        "machine_end_gcode_start",
        "end_gcode_start",
        "end gcode",
        "end of print",
        "filament end gcode",
        "executable_block_end",
        "machine end gcode",
    }
)
START_COMMENTS = frozenset({"machine_start_gcode_end", "start_gcode_end", "end of start gcode"})


class DirectParams(Model):
    strip_existing_headers: bool = True
    center_on_bed: bool = True
    offset_x: float = Field(default=0, ge=-10000, le=10000)
    offset_y: float = Field(default=0, ge=-10000, le=10000)
    offset_z: float = Field(default=0, ge=-BUILD_VOLUME_Z, le=BUILD_VOLUME_Z)


def detect_body_modes(lines: list[str]) -> tuple[bool, bool]:
    """Find the XYZ and E modes in effect before the first actual move."""
    state = MotionState()
    for line in lines:
        event = state.consume(line)
        if event.is_spatial or "E" in event.words and event.command in ("G0", "G1", "G2", "G3"):
            return event.xyz_absolute, event.extruder_absolute
    return state.xyz_absolute, state.extruder_absolute


def unwrap_stock_sections(lines: list[str]) -> list[str]:
    markers = {
        STOCK_START_BEGIN,
        STOCK_START_END,
        STOCK_END_BEGIN,
        STOCK_END_END,
    }
    found = [(index, line.strip()) for index, line in enumerate(lines) if line.strip() in markers]
    if not found:
        return lines
    expected = [STOCK_START_BEGIN, STOCK_START_END, STOCK_END_BEGIN, STOCK_END_END]
    if [marker for _, marker in found] != expected:
        raise ValueError("Existing A1 mini stock sections have invalid markers")
    (start, _), (body, _), (end, _), (last, _) = found
    if any(read_command(line)[0] for line in (*lines[:start], *lines[last + 1 :])):
        raise ValueError("Executable G-code outside the existing A1 mini stock sections")
    xyz, extruder = detect_body_modes(lines[body + 1 : end])
    start_state = MotionState()
    for line in lines[start : body + 1]:
        start_state.consume(line)
    body_lines = lines[body + 1 : end]
    # Carry the exact modal state of the original wrapper into the unwrapped body.
    if (xyz, extruder) == (start_state.xyz_absolute, start_state.extruder_absolute):
        return body_lines
    return [
        "G90" if start_state.xyz_absolute else "G91",
        "M82" if start_state.extruder_absolute else "M83",
        *body_lines,
    ]


HEATER_COMMANDS = frozenset({"M104", "M109", "M140", "M190"})
STANDALONE_FLAG = re.compile(r"(?<=\s)M(?:\s+|$)")


def normalize_heater_line(line: str) -> str:
    """Drop newer Bambu Studio's bare flag word on heater transitions.

    Current Bambu Studio emits layer-two heater changes as ``M104 M S220``;
    the stray ``M`` has no heater meaning and fails the unambiguous-target
    safety check, so remove it while keeping every real parameter.
    """
    code, separator, comment = line.partition(";")
    command, _ = read_command(code)
    if command not in HEATER_COMMANDS or not STANDALONE_FLAG.search(code):
        return line
    normalized = STANDALONE_FLAG.sub("", code, count=1).rstrip()
    return f"{normalized} {separator}{comment}" if separator else normalized


def _comment(line: str) -> str:
    return line.strip().removeprefix(";").strip(" =:-").casefold()


def strip_foreign_headers(lines: list[str], *, sliced: bool = False) -> list[str]:
    """Remove delimited metadata and printer lifecycle G-code from imported files."""
    lines = unwrap_stock_sections(lines)
    filtered: list[str] = []
    blocks = PREAMBLE_BLOCKS | {"SKIPPABLE"} if sliced else PREAMBLE_BLOCKS
    active_block = ""
    for line in lines:
        comment = _comment(line).upper()
        if active_block:
            if comment == f"{active_block}_END":
                active_block = ""
            continue
        if comment.endswith("_START") and comment[:-6] in blocks:
            active_block = comment[:-6]
            continue
        filtered.append(normalize_heater_line(line))
    if active_block:
        raise ValueError(f"Unterminated {active_block} G-code block")

    first_layer = next(
        (i for i, line in enumerate(filtered) if LAYER.match(line.partition(";")[2])), None
    )
    start = next((i + 1 for i, line in enumerate(filtered) if _comment(line) in START_COMMENTS), 0)
    if sliced and start == 0 and first_layer is not None:
        start = first_layer
    stop = next(
        (i for i, line in enumerate(filtered[start:], start) if _comment(line) in END_COMMENTS),
        len(filtered),
    )
    state = MotionState()
    if start:
        for line in filtered[:start]:
            state.consume(line)
    body = filtered[start:stop]
    commands = [read_command(line) for line in body]
    first_motion = next(
        (i for i, (command, _) in enumerate(commands) if command in ("G0", "G1", *ARCS)), len(body)
    )
    terminal = len(body)
    for i in range(len(body) - 1, -1, -1):
        command, words = commands[i]
        if (
            command in ("G0", "G1", *ARCS)
            and "E" in words
            and any(axis in words for axis in "XYIJR")
        ):
            break
        if command in ("M18", "M84") or (
            command in ("M104", "M109", "M140", "M190") and words.get("S") == 0
        ):
            terminal = i
    retained = [
        line
        for i, line in enumerate(body[:terminal])
        if i >= first_motion or commands[i][0] not in {"G28", "G29", "G29.1", "G29.2"}
    ]
    if start:
        retained[:0] = [
            "G90" if state.xyz_absolute else "G91",
            "M82" if state.extruder_absolute else "M83",
        ]
    return retained


def _target_words(state: MotionState, target: Point, selected: str) -> dict[str, float]:
    origin = state.offset if state.xyz_absolute else state.position
    return {
        axis: target[index] - origin[index] for index, axis in enumerate(AXES) if axis in selected
    }


def _translate(lines: list[str], dx: float, dy: float, dz: float) -> list[str]:
    source, emitted = MotionState(), MotionState()
    output = []
    positioned = False
    for line in lines:
        event = source.consume(line)
        if event.is_spatial:
            # Move to the translated arc/print origin before the first deposition.
            if not positioned and (event.deposited_mm > 0 or event.arc is not None):
                start = event.start[0] + dx, event.start[1] + dy, event.start[2] + dz
                anchor = edit_words("G0 F9000", _target_words(emitted, start, AXES))
                output.append(anchor)
                emitted.consume(anchor)
            destination = event.end[0] + dx, event.end[1] + dy, event.end[2] + dz
            selected = "".join(
                axis
                for axis, wanted, actual in zip(AXES, destination, emitted.position, strict=True)
                if axis in event.words or abs(wanted - actual) > 0.0000005
            )
            line = edit_words(line, _target_words(emitted, destination, selected))
            if event.feedrate > 0 and event.feedrate != emitted.feedrate:
                line = edit_words(line, {"F": event.feedrate})
            positioned = True
        elif event.command == "G28":
            positioned = False
        output.append(line)
        emitted.consume(line)
    return output


class DirectGCodeProcessor(GCodeProcessor):
    name = "direct_gcode"
    label = "Direct G-code"
    description = "Remove foreign lifecycle blocks and position FullControl or other direct paths."
    param_schema = DirectParams.model_json_schema()

    def process(self, lines: list[str], ctx: ProcessorContext) -> list[str]:
        params = DirectParams.model_validate(ctx.params)
        if params.strip_existing_headers:
            lines = strip_foreign_headers(lines)
        dx, dy, dz = params.offset_x, params.offset_y, params.offset_z
        if params.center_on_bed:
            box = parse_gcode(lines, 0)[0].bounding_box
            if box:
                dx = (BUILD_VOLUME_X - box.x_min - box.x_max) / 2
                dy = (BUILD_VOLUME_Y - box.y_min - box.y_max) / 2
        return _translate(lines, dx, dy, dz) if (dx, dy, dz) != (0, 0, 0) else list(lines)


def generate_fullcontrol_wave_vase(
    *,
    layers: int = 25,
    points_per_layer: int = 96,
    radius_mm: float = 18.0,
    layer_height_mm: float = 0.24,
    wave_amplitude_mm: float = 1.2,
    waves: int = 5,
) -> list[str]:
    if layers < 2 or points_per_layer < 12 or waves < 1:
        raise ValueError("Choose at least two layers, 12 points per layer, and one wave")
    dimensions = (radius_mm, layer_height_mm, wave_amplitude_mm)
    if (
        not all(value >= 0 for value in dimensions)
        or not 0 < radius_mm <= 85
        or layer_height_mm <= 0
    ):
        raise ValueError("Vase dimensions must fit the A1 mini build volume")
    if max(layer_height_mm * (layers + 1), layer_height_mm * layers + wave_amplitude_mm) > 179:
        raise ValueError("Vase exceeds the A1 mini build height")
    lines = ["G90", "M83", f"G0 X{90 + radius_mm:.4f} Y90 Z{layer_height_mm:.4f} F3600"]
    extrusion = tau * radius_mm / points_per_layer * layer_height_mm * 0.45 / (pi * 0.875**2)
    for layer in range(layers):
        lines.extend([";LAYER_CHANGE", ";TYPE:Outer wall"])
        for point in range(1, points_per_layer + 1):
            fraction = point / points_per_layer
            angle = fraction * tau
            envelope = min(1, (layer + fraction) / 3)
            z = layer_height_mm * (layer + 1 + fraction) + (
                wave_amplitude_mm * envelope * (1 - cos(angle * waves)) / 2
            )
            x, y = 90 + radius_mm * cos(angle), 90 + radius_mm * sin(angle)
            lines.append(f"G1 X{x:.4f} Y{y:.4f} Z{z:.4f} E{extrusion:.6f} F900")
    return lines


def generate_temp_tower_sample(
    *,
    temperatures: tuple[float, ...] = (225, 220, 215, 210, 205),
    layers_per_band: int = 20,
    layer_height_mm: float = 0.2,
) -> list[str]:
    if not temperatures or any(not 0 <= temp <= MAX_NOZZLE_TEMP_C for temp in temperatures):
        raise ValueError("Provide nozzle temperatures within the A1 mini heater limit")
    if layers_per_band < 1 or not 0 < layer_height_mm * layers_per_band * len(temperatures) <= 179:
        raise ValueError("Temperature tower layers must fit the A1 mini build height")
    lines = ["G90", "M83", "G0 X75 Y82 F3600"]
    for band, temp in enumerate(temperatures):
        lines.append(f"M104 S{format_number(temp)}")
        for layer in range(layers_per_band):
            z = (band * layers_per_band + layer + 1) * layer_height_mm
            lines.extend([";LAYER_CHANGE", f"G0 Z{z:.4f} F600", ";TYPE:Outer wall"])
            last = (75, 82)
            for x, y in ((105, 82), (105, 98), (75, 98), last):
                e = hypot(x - last[0], y - last[1]) * layer_height_mm * 0.45 / (pi * 0.875**2)
                lines.append(f"G1 X{x} Y{y} E{e:.6f} F1000")
                last = (x, y)
    return lines
