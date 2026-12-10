"""Print a sacrificial plane under the sliced first layer to anchor supports."""

from math import hypot, pi

from pydantic import Field

from a1mini.config import BUILD_VOLUME_X, BUILD_VOLUME_Y
from a1mini.models import Model

from .._motion import Event, MotionState, Point, edit_words, format_number
from . import GCodeProcessor, ProcessorContext
from .direct_gcode import detect_body_modes

FILAMENT_AREA_MM2 = pi * 0.875**2
PRIME_FEATURES = frozenset({"custom"})


class RaftParams(Model):
    margin_mm: float = Field(default=2.0, ge=0, le=20)
    raft_layers: int = Field(default=2, ge=1, le=4)
    base_spacing_mm: float = Field(default=1.2, ge=0.3, le=3)
    interface_spacing_mm: float = Field(default=0.6, ge=0.2, le=2)
    line_width_mm: float = Field(default=0.5, ge=0.2, le=1.2)
    feedrate: float = Field(default=1800, ge=60, le=12000)


def _first_layer_footprint(events: list[Event]) -> list[Point]:
    printed = [event for event in events if event.deposited_mm > 0]
    if not printed:
        raise ValueError("Raft requires a body with first-layer extrusions")
    first_z = min(event.end[2] for event in printed)
    layer = [event for event in printed if abs(event.end[2] - first_z) <= 0.01]
    anchored = [
        event for event in layer if (event.feature_type or "").casefold() not in PRIME_FEATURES
    ]
    points: list[Point] = []
    for event in anchored or layer:
        points.extend(event.points())
    if not points:
        raise ValueError("Raft requires a body with first-layer extrusions")
    return points


def _raft_rows(
    rect: tuple[float, float, float, float],
    spacing: float,
    width: float,
    *,
    along_x: bool,
) -> list[tuple[float, float, float, float]]:
    x0, y0, x1, y1 = rect
    rows: list[tuple[float, float, float, float]] = []
    if along_x:
        start, stop = y0 + width / 2, y1 - width / 2
        span = (x0 + width / 2, x1 - width / 2)
    else:
        start, stop = x0 + width / 2, x1 - width / 2
        span = (y0 + width / 2, y1 - width / 2)
    offset = start
    while offset <= stop + 1e-9:
        if along_x:
            rows.append((span[0], offset, span[1], offset))
        else:
            rows.append((offset, span[0], offset, span[1]))
        offset += spacing
    return rows


def _emit_layer(
    lines: list[str],
    rows: list[tuple[float, float, float, float]],
    *,
    z: float,
    width: float,
    height: float,
    feedrate: float,
) -> None:
    e_per_mm = width * height / FILAMENT_AREA_MM2
    lines.append(f"G1 Z{format_number(z)} F600")
    x, y = rows[0][0], rows[0][1]
    lines.append(f"G0 X{format_number(x)} Y{format_number(y)} F9000")
    for index, row in enumerate(rows):
        start_x, start_y, end_x, end_y = row
        if index % 2:
            start_x, start_y, end_x, end_y = end_x, end_y, start_x, start_y
        if (x, y) != (start_x, start_y):
            # Serpentine step between adjacent rows: a short extruding link.
            step = hypot(start_x - x, start_y - y)
            lines.append(
                f"G1 X{format_number(start_x)} Y{format_number(start_y)} "
                f"E{format_number(step * e_per_mm)} F{format_number(feedrate)}"
            )
        length = hypot(end_x - start_x, end_y - start_y)
        lines.append(
            f"G1 X{format_number(end_x)} Y{format_number(end_y)} "
            f"E{format_number(length * e_per_mm)} F{format_number(feedrate)}"
        )
        x, y = end_x, end_y


class RaftBaseProcessor(GCodeProcessor):
    name = "raft_base"
    label = "Support raft plane"
    description = (
        "Print sacrificial base and interface layers under the sliced first layer "
        "and lift the body, so tree supports and parts anchor to a plane."
    )
    param_schema = RaftParams.model_json_schema()

    def process(self, lines: list[str], ctx: ProcessorContext) -> list[str]:
        params = RaftParams.model_validate(ctx.params)
        xyz_absolute, extruder_absolute = detect_body_modes(lines)
        if not xyz_absolute:
            raise ValueError("Raft requires absolute XYZ positioning (G90) in the body")
        if extruder_absolute:
            raise ValueError("Raft requires relative extrusion (M83) in the body")
        state = MotionState()
        events = [state.consume(line, number) for number, line in enumerate(lines)]
        points = _first_layer_footprint(events)
        xs = [point[0] for point in points]
        ys = [point[1] for point in points]
        rect = (
            max(0.0, min(xs) - params.margin_mm),
            max(0.0, min(ys) - params.margin_mm),
            min(float(BUILD_VOLUME_X), max(xs) + params.margin_mm),
            min(float(BUILD_VOLUME_Y), max(ys) + params.margin_mm),
        )
        height = ctx.layer_height_mm
        shift = params.raft_layers * height
        if rect[2] <= rect[0] or rect[3] <= rect[1]:
            raise ValueError("Raft footprint is empty after margin clamping")

        raft: list[str] = [";RAFT:BEGIN", "G90", "M83"]
        for index in range(params.raft_layers):
            spacing = (
                params.interface_spacing_mm
                if index == params.raft_layers - 1
                else params.base_spacing_mm
            )
            rows = _raft_rows(rect, spacing, params.line_width_mm, along_x=index % 2 == 0)
            if not rows:
                raise ValueError("Raft rows are empty for the computed footprint")
            raft.append(f";RAFT: layer {index + 1}")
            _emit_layer(
                raft,
                rows,
                z=(index + 1) * height,
                width=params.line_width_mm,
                height=height,
                feedrate=params.feedrate,
            )
        raft.append(";RAFT:END")

        body: list[str] = []
        for event, line in zip(events, lines, strict=True):
            if "Z" in event.words:
                if event.command not in ("G0", "G1", "G2", "G3"):
                    raise ValueError("Raft cannot lift a body that sets Z without a move")
                if not event.xyz_absolute:
                    raise ValueError("Raft requires absolute XYZ positioning (G90) in the body")
                body.append(edit_words(line, {"Z": event.words["Z"] + shift}))
            else:
                body.append(line)
        return [*raft, *body]
