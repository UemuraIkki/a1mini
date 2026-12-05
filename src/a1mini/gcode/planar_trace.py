"""Planar XY trajectory compiler and strict Z-free safety validator."""

from __future__ import annotations

from collections.abc import Sequence
from math import hypot, isfinite

from pydantic import Field, StrictBool, field_validator

from a1mini.config import BUILD_VOLUME_X, BUILD_VOLUME_Y
from a1mini.gcode._motion import format_number, read_command
from a1mini.models import Model
from a1mini.printer.base import validate_inline_gcode

from .stroke_font import render_text_strokes

ALLOWED_PLANAR_COMMANDS = frozenset({"G90", "G28", "G0", "G1", "M400"})
MAX_STROKES = 300
MAX_TOTAL_POINTS = 800
MIN_SEGMENT_MM = 0.1
MIN_FEEDRATE = 300.0
MAX_FEEDRATE = 12000.0


class BoundsXY(Model):
    x_min: float
    x_max: float
    y_min: float
    y_max: float


class FallbackGlyph(Model):
    char: str = Field(min_length=1, max_length=4)
    x: float
    y: float
    width: float
    height: float


class TextPathsRequest(Model):
    text: str = Field(max_length=200)
    char_height_mm: float = Field(default=24.0, ge=4.0, le=120.0)
    letter_spacing_ratio: float = Field(default=0.22, ge=0.0, le=1.5)
    line_spacing_ratio: float = Field(default=1.45, ge=1.0, le=3.0)
    margin_mm: float = Field(default=12.0, ge=0.0, le=60.0)
    center_x: float = Field(default=90.0, ge=0.0, le=BUILD_VOLUME_X)
    center_y: float = Field(default=90.0, ge=0.0, le=BUILD_VOLUME_Y)
    auto_fit: bool = True


class TextPathsResponse(Model):
    strokes: list[list[list[float]]]
    fallback_glyphs: list[FallbackGlyph]
    bounds_xy: BoundsXY | None = None
    char_count: int


class PlanarTraceRequest(Model):
    strokes: list[list[list[float]]] = Field(min_length=1, max_length=MAX_STROKES)
    draw_speed_mm_s: float = Field(default=40.0, ge=5.0, le=200.0)
    travel_speed_mm_s: float = Field(default=80.0, ge=5.0, le=200.0)
    simplify_mm: float = Field(default=0.6, ge=0.0, le=5.0)
    home_xy: bool = True
    return_to_center: bool = False

    @field_validator("strokes")
    @classmethod
    def _validate_strokes(cls, strokes: list[list[list[float]]]) -> list[list[list[float]]]:
        if not strokes:
            raise ValueError("Provide at least one stroke")
        for s_idx, stroke in enumerate(strokes):
            if len(stroke) < 2:
                raise ValueError(f"Stroke {s_idx + 1} must have at least 2 points")
            for pt in stroke:
                if len(pt) != 2:
                    raise ValueError("Each stroke point must contain [x, y]")
                x, y = pt
                if not (isfinite(x) and isfinite(y)):
                    raise ValueError("Stroke coordinates must be finite")
                if not (0.0 <= x <= BUILD_VOLUME_X and 0.0 <= y <= BUILD_VOLUME_Y):
                    raise ValueError(
                        f"Point ({x}, {y}) exceeds A1 mini bed bounds "
                        f"[0..{BUILD_VOLUME_X}, 0..{BUILD_VOLUME_Y}]"
                    )
        return strokes


class PlanarTraceStartRequest(PlanarTraceRequest):
    confirm_safety_checked: StrictBool = False


class PlanarTracePlan(Model):
    stroke_count: int
    point_count: int
    command_count: int
    draw_distance_mm: float
    travel_distance_mm: float
    total_distance_mm: float
    estimated_duration_s: float
    bounds_xy: BoundsXY
    home_xy: bool
    return_to_center: bool
    commands: list[str]
    gcode: str
    strokes: list[list[list[float]]]


def _perpendicular_distance(
    pt: tuple[float, float], start: tuple[float, float], end: tuple[float, float]
) -> float:
    dx = end[0] - start[0]
    dy = end[1] - start[1]
    length = hypot(dx, dy)
    if length < 1e-9:
        return hypot(pt[0] - start[0], pt[1] - start[1])
    return abs(dy * pt[0] - dx * pt[1] + end[0] * start[1] - end[1] * start[0]) / length


def simplify_polyline(
    points: Sequence[tuple[float, float]], tolerance_mm: float
) -> list[tuple[float, float]]:
    """Reduce dense canvas stroke samples while preserving corners via Ramer-Douglas-Peucker."""
    pts = list(points)
    if len(pts) <= 2 or tolerance_mm <= 0.0:
        return pts

    keep = [False] * len(pts)
    keep[0] = True
    keep[-1] = True
    stack: list[tuple[int, int]] = [(0, len(pts) - 1)]

    while stack:
        start_idx, end_idx = stack.pop()
        if end_idx - start_idx <= 1:
            continue
        max_dist = -1.0
        max_idx = -1
        for idx in range(start_idx + 1, end_idx):
            dist = _perpendicular_distance(pts[idx], pts[start_idx], pts[end_idx])
            if dist > max_dist:
                max_dist = dist
                max_idx = idx
        if max_dist > tolerance_mm and max_idx != -1:
            keep[max_idx] = True
            stack.append((start_idx, max_idx))
            stack.append((max_idx, end_idx))

    return [pt for pt, flag in zip(pts, keep, strict=True) if flag]


def validate_planar_xy_line(line: str) -> str:
    """Enforce strictly Z-free, E-free, heater-free planar XY G-code lines."""
    code = validate_inline_gcode(line)
    command, words = read_command(code)
    if command not in ALLOWED_PLANAR_COMMANDS:
        raise ValueError(f"Command {command or code} is not allowed in planar XY trace mode")

    if command == "G28":
        tokens = code[len("G28") :].strip().upper().split()
        if not tokens:
            raise ValueError("Bare G28 probes Z; only 'G28 X Y' is permitted")
        if any(tok not in {"X", "Y", "X0", "Y0"} for tok in tokens):
            raise ValueError("G28 in planar mode permits X and Y only (no Z)")
        return code

    if command in {"G0", "G1"}:
        if "Z" in words or "E" in words:
            raise ValueError("Z and E axes are forbidden in planar XY trace mode")
        unsupported = set(words) - {"X", "Y", "F"}
        if unsupported:
            raise ValueError(f"Unsupported axis parameters in planar move: {sorted(unsupported)}")
        if "X" not in words and "Y" not in words:
            raise ValueError("Planar move must specify X and/or Y")
        if "X" in words and not (0.0 <= words["X"] <= BUILD_VOLUME_X):
            raise ValueError("X exceeds A1 mini bed bounds")
        if "Y" in words and not (0.0 <= words["Y"] <= BUILD_VOLUME_Y):
            raise ValueError("Y exceeds A1 mini bed bounds")
        if "F" in words and not (MIN_FEEDRATE <= words["F"] <= MAX_FEEDRATE):
            raise ValueError("Feedrate F must be between 300 and 12000 mm/min")
        return code

    if words:
        raise ValueError(f"{command} must not carry parameters in planar XY mode")
    return code


def compile_planar_xy_trace(request: PlanarTraceRequest) -> PlanarTracePlan:
    """Simplify strokes, compile strictly Z-free XY G-code, and compute trajectory metrics."""
    clean_strokes: list[list[list[float]]] = []
    total_points = 0

    for raw_stroke in request.strokes:
        pts = [(float(x), float(y)) for x, y in raw_stroke]
        simplified = simplify_polyline(pts, request.simplify_mm)
        deduped: list[tuple[float, float]] = [simplified[0]]
        for x, y in simplified[1:-1]:
            if hypot(x - deduped[-1][0], y - deduped[-1][1]) >= MIN_SEGMENT_MM:
                deduped.append((x, y))
        end_x, end_y = simplified[-1]
        if (
            hypot(end_x - deduped[-1][0], end_y - deduped[-1][1]) >= MIN_SEGMENT_MM
            or len(deduped) == 1
        ):
            deduped.append((end_x, end_y))

        # Clamp and round cleanly; reject completely degenerate single-point strokes.
        if len(deduped) < 2:
            continue
        rounded = [
            [round(min(BUILD_VOLUME_X, max(0.0, x)), 2), round(min(BUILD_VOLUME_Y, max(0.0, y)), 2)]
            for x, y in deduped
        ]
        clean_strokes.append(rounded)
        total_points += len(rounded)

    if not clean_strokes:
        raise ValueError("Strokes collapsed to zero movable segments; draw longer lines")
    if total_points > MAX_TOTAL_POINTS:
        raise ValueError(
            f"Too many trace points ({total_points} > {MAX_TOTAL_POINTS}); "
            "increase simplification or split into smaller runs"
        )

    draw_f = round(request.draw_speed_mm_s * 60.0, 1)
    travel_f = round(request.travel_speed_mm_s * 60.0, 1)

    commands: list[str] = ["G90"]
    if request.home_xy:
        commands.append("G28 X Y")
        cur_x, cur_y = 0.0, 0.0
    else:
        cur_x, cur_y = 90.0, 90.0

    travel_dist = 0.0
    draw_dist = 0.0

    for stroke in clean_strokes:
        x0, y0 = stroke[0]
        travel_dist += hypot(x0 - cur_x, y0 - cur_y)
        commands.append(f"G0 X{format_number(x0)} Y{format_number(y0)} F{format_number(travel_f)}")
        cur_x, cur_y = x0, y0

        for xi, yi in stroke[1:]:
            draw_dist += hypot(xi - cur_x, yi - cur_y)
            commands.append(
                f"G1 X{format_number(xi)} Y{format_number(yi)} F{format_number(draw_f)}"
            )
            cur_x, cur_y = xi, yi

    if request.return_to_center:
        travel_dist += hypot(90.0 - cur_x, 90.0 - cur_y)
        commands.append(f"G0 X90 Y90 F{format_number(travel_f)}")

    commands.append("M400")
    validated_commands = [validate_planar_xy_line(cmd) for cmd in commands]

    xs = [pt[0] for stroke in clean_strokes for pt in stroke]
    ys = [pt[1] for stroke in clean_strokes for pt in stroke]
    duration_s = (
        (2.5 if request.home_xy else 0.0)
        + travel_dist / request.travel_speed_mm_s
        + draw_dist / request.draw_speed_mm_s
    )

    return PlanarTracePlan(
        stroke_count=len(clean_strokes),
        point_count=total_points,
        command_count=len(validated_commands),
        draw_distance_mm=round(draw_dist, 2),
        travel_distance_mm=round(travel_dist, 2),
        total_distance_mm=round(draw_dist + travel_dist, 2),
        estimated_duration_s=round(duration_s, 1),
        bounds_xy=BoundsXY(
            x_min=round(min(xs), 2),
            x_max=round(max(xs), 2),
            y_min=round(min(ys), 2),
            y_max=round(max(ys), 2),
        ),
        home_xy=request.home_xy,
        return_to_center=request.return_to_center,
        commands=validated_commands,
        gcode="\n".join(validated_commands) + "\n",
        strokes=clean_strokes,
    )


def build_text_paths(request: TextPathsRequest) -> TextPathsResponse:
    """Compile text into single-stroke polylines and fallback glyph bounding boxes."""
    strokes, fallback_cells, bounds_dict, char_count = render_text_strokes(
        request.text,
        char_height_mm=request.char_height_mm,
        letter_spacing_ratio=request.letter_spacing_ratio,
        line_spacing_ratio=request.line_spacing_ratio,
        margin_mm=request.margin_mm,
        center_x=request.center_x,
        center_y=request.center_y,
        auto_fit=request.auto_fit,
    )
    return TextPathsResponse(
        strokes=strokes,
        fallback_glyphs=[
            FallbackGlyph(
                char=cell.char,
                x=cell.x,
                y=cell.y,
                width=cell.width,
                height=cell.height,
            )
            for cell in fallback_cells
        ],
        bounds_xy=BoundsXY(**bounds_dict) if bounds_dict is not None else None,
        char_count=char_count,
    )
