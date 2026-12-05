"""Parametric G-code generator for multi-layer 3D-printable text and nameplates."""

from __future__ import annotations

from collections.abc import Sequence
from math import hypot, isfinite, pi

from pydantic import Field, field_validator

from a1mini.config import BUILD_VOLUME_X, BUILD_VOLUME_Y
from a1mini.gcode._motion import format_number
from a1mini.models import Model, ThermalProfile

from .stroke_font import render_text_strokes

SAFE_MIN_MM = 6.0
SAFE_MAX_MM = 174.0
MAX_EXTRA_STROKES = 600
MIN_SEGMENT_MM = 0.05


def compute_text_print_margin(include_base: bool, base_padding_mm: float) -> float:
    """Compute bed margin so text plus optional base plaque fits inside SAFE_MIN..SAFE_MAX."""
    margin = (base_padding_mm + 7.0) if include_base else 10.0
    return min(55.0, max(10.0, margin))


class TextPrintSpec(Model):
    text: str = Field(default="", max_length=200)
    extra_strokes: list[list[list[float]]] = Field(
        default_factory=list, max_length=MAX_EXTRA_STROKES
    )
    char_height_mm: float = Field(default=24.0, ge=8.0, le=100.0)
    letter_spacing_ratio: float = Field(default=0.25, ge=0.0, le=1.5)
    line_spacing_ratio: float = Field(default=1.45, ge=1.0, le=3.0)
    text_height_mm: float = Field(default=1.6, ge=0.2, le=12.0)
    layer_height_mm: float = Field(default=0.2, ge=0.12, le=0.28)
    line_width_mm: float = Field(default=0.45, ge=0.35, le=0.8)
    bold_passes: int = Field(default=2, ge=1, le=3)
    include_base: bool = True
    base_height_mm: float = Field(default=0.8, ge=0.4, le=5.0)
    base_padding_mm: float = Field(default=6.0, ge=2.0, le=20.0)
    first_layer_speed_mm_s: float = Field(default=20.0, ge=5.0, le=60.0)
    print_speed_mm_s: float = Field(default=45.0, ge=10.0, le=150.0)
    travel_speed_mm_s: float = Field(default=120.0, ge=20.0, le=250.0)
    retract_mm: float = Field(default=0.8, ge=0.0, le=2.5)
    z_hop_mm: float = Field(default=0.4, ge=0.0, le=2.0)

    @field_validator("extra_strokes")
    @classmethod
    def _validate_extra_strokes(cls, strokes: list[list[list[float]]]) -> list[list[list[float]]]:
        for s_idx, stroke in enumerate(strokes):
            if len(stroke) < 2:
                raise ValueError(f"Extra stroke {s_idx + 1} must have at least 2 points")
            for pt in stroke:
                if len(pt) != 2:
                    raise ValueError("Each extra stroke point must contain [x, y]")
                x, y = pt
                if not (isfinite(x) and isfinite(y)):
                    raise ValueError("Extra stroke coordinates must be finite")
                if not (0.0 <= x <= BUILD_VOLUME_X and 0.0 <= y <= BUILD_VOLUME_Y):
                    raise ValueError(
                        f"Point ({x}, {y}) exceeds A1 mini bed bounds "
                        f"[0..{BUILD_VOLUME_X}, 0..{BUILD_VOLUME_Y}]"
                    )
        return strokes


def _clamp_xy(x: float, y: float) -> tuple[float, float]:
    return (
        min(SAFE_MAX_MM, max(SAFE_MIN_MM, float(x))),
        min(SAFE_MAX_MM, max(SAFE_MIN_MM, float(y))),
    )


def _clean_stroke(pts: Sequence[Sequence[float]]) -> list[tuple[float, float]]:
    if len(pts) < 2:
        return []
    cleaned: list[tuple[float, float]] = [_clamp_xy(pts[0][0], pts[0][1])]
    for x, y in pts[1:]:
        cx, cy = _clamp_xy(x, y)
        if hypot(cx - cleaned[-1][0], cy - cleaned[-1][1]) >= MIN_SEGMENT_MM:
            cleaned.append((cx, cy))
    return cleaned if len(cleaned) >= 2 else []


def _offset_polyline(
    points: list[tuple[float, float]], offset_mm: float
) -> list[tuple[float, float]]:
    if abs(offset_mm) < 1e-9 or len(points) < 2:
        return list(points)

    normals: list[tuple[float, float]] = []
    for idx in range(len(points) - 1):
        dx = points[idx + 1][0] - points[idx][0]
        dy = points[idx + 1][1] - points[idx][1]
        length = hypot(dx, dy)
        if length >= 1e-9:
            normals.append((-dy / length, dx / length))
        elif normals:
            normals.append(normals[-1])
        else:
            normals.append((0.0, 1.0))

    def miter_normal(n1: tuple[float, float], n2: tuple[float, float]) -> tuple[float, float]:
        bx = n1[0] + n2[0]
        by = n1[1] + n2[1]
        b_len = hypot(bx, by)
        if b_len < 1e-4:
            return n2
        ux, uy = bx / b_len, by / b_len
        dot = ux * n2[0] + uy * n2[1]
        scale = min(1.0 / max(dot, 0.25), 1.6)
        return (ux * scale, uy * scale)

    is_closed = len(normals) >= 2 and hypot(
        points[0][0] - points[-1][0], points[0][1] - points[-1][1]
    ) < 0.1

    shifted: list[tuple[float, float]] = []
    for idx, (px, py) in enumerate(points):
        if idx == 0:
            nx, ny = miter_normal(normals[-1], normals[0]) if is_closed else normals[0]
        elif idx == len(points) - 1:
            nx, ny = miter_normal(normals[-1], normals[0]) if is_closed else normals[-1]
        else:
            nx, ny = miter_normal(normals[idx - 1], normals[idx])
        shifted.append(_clamp_xy(px + nx * offset_mm, py + ny * offset_mm))

    if is_closed and len(shifted) >= 2:
        shifted[-1] = shifted[0]
    return shifted


def _expand_bold_strokes(
    strokes: list[list[tuple[float, float]]],
    bold_passes: int,
    line_width_mm: float,
) -> list[list[list[tuple[float, float]]]]:
    groups: list[list[list[tuple[float, float]]]] = []
    for stroke in strokes:
        if bold_passes == 1:
            passes = [stroke]
        elif bold_passes == 2:
            left = _offset_polyline(stroke, -0.45 * line_width_mm)
            right = list(reversed(_offset_polyline(stroke, 0.45 * line_width_mm)))
            passes = [left, right]
        else:
            left = list(reversed(_offset_polyline(stroke, -0.85 * line_width_mm)))
            right = _offset_polyline(stroke, 0.85 * line_width_mm)
            passes = [stroke, left, right]
        cleaned_passes = [_clean_stroke(p) for p in passes]
        valid = [p for p in cleaned_passes if p]
        if valid:
            groups.append(valid)
    return groups


def _order_stroke_groups(
    groups: list[list[list[tuple[float, float]]]],
    start_xy: tuple[float, float] = (10.0, 10.0),
) -> list[list[tuple[float, float]]]:
    remaining = list(groups)
    ordered: list[list[tuple[float, float]]] = []
    cur_x, cur_y = start_xy

    while remaining:
        best_idx = 0
        best_dist = float("inf")
        reverse_single = False

        for idx, group in enumerate(remaining):
            d_start = hypot(group[0][0][0] - cur_x, group[0][0][1] - cur_y)
            if d_start < best_dist:
                best_dist = d_start
                best_idx = idx
                reverse_single = False
            if len(group) == 1:
                d_end = hypot(group[0][-1][0] - cur_x, group[0][-1][1] - cur_y)
                if d_end < best_dist:
                    best_dist = d_end
                    best_idx = idx
                    reverse_single = True

        chosen = remaining.pop(best_idx)
        if reverse_single and len(chosen) == 1:
            path = list(reversed(chosen[0]))
            ordered.append(path)
            cur_x, cur_y = path[-1]
        else:
            ordered.extend(chosen)
            cur_x, cur_y = chosen[-1][-1]

    return ordered


def _chamfered_rect_loop(
    x0: float, y0: float, x1: float, y1: float, chamfer: float
) -> list[tuple[float, float]]:
    c = min(chamfer, (x1 - x0) * 0.15, (y1 - y0) * 0.15)
    if c < 0.2:
        return [(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)]
    return [
        (x0 + c, y0),
        (x1 - c, y0),
        (x1, y0 + c),
        (x1, y1 - c),
        (x1 - c, y1),
        (x0 + c, y1),
        (x0, y1 - c),
        (x0, y0 + c),
        (x0 + c, y0),
    ]


def _rectilinear_infill_path(
    x0: float,
    y0: float,
    x1: float,
    y1: float,
    step: float,
    *,
    horizontal: bool,
) -> list[tuple[float, float]]:
    span_x = x1 - x0
    span_y = y1 - y0
    if span_x < step or span_y < step:
        return []

    path: list[tuple[float, float]] = []
    if horizontal:
        count = max(2, int(span_y / step) + 1)
        for idx in range(count):
            y = y0 + (span_y * idx) / (count - 1)
            if idx % 2 == 0:
                path.extend([(x0, y), (x1, y)])
            else:
                path.extend([(x1, y), (x0, y)])
    else:
        count = max(2, int(span_x / step) + 1)
        for idx in range(count):
            x = x0 + (span_x * idx) / (count - 1)
            if idx % 2 == 0:
                path.extend([(x, y0), (x, y1)])
            else:
                path.extend([(x, y1), (x, y0)])
    return path


def generate_text_print_gcode(
    spec: TextPrintSpec,
    *,
    filament_diameter_mm: float = 1.75,
    thermal: ThermalProfile | None = None,
) -> list[str]:
    """Generate multi-layer body G-code for 3D-printed text with an optional nameplate base."""
    margin_mm = compute_text_print_margin(spec.include_base, spec.base_padding_mm)
    raw_font_strokes, fallback_cells, _, _ = render_text_strokes(
        spec.text,
        char_height_mm=spec.char_height_mm,
        letter_spacing_ratio=spec.letter_spacing_ratio,
        line_spacing_ratio=spec.line_spacing_ratio,
        margin_mm=margin_mm,
        auto_fit=True,
    )

    font_strokes = [cleaned for s in raw_font_strokes if (cleaned := _clean_stroke(s))]
    extra_strokes = [cleaned for s in spec.extra_strokes if (cleaned := _clean_stroke(s))]

    if not font_strokes and not extra_strokes:
        if fallback_cells:
            raise ValueError(
                "入力文字にストロークフォント未対応の文字のみが含まれています。"
                "Web UI から実行すると輪郭を自動抽出して3D印刷できます。"
            )
        raise ValueError("印刷する文字を入力してください。")

    groups = _expand_bold_strokes(font_strokes, spec.bold_passes, spec.line_width_mm)
    for extra in extra_strokes:
        groups.append([extra])

    all_points = [pt for group in groups for path in group for pt in path]
    if not all_points:
        raise ValueError("印刷可能なストロークが生成されませんでした。")

    ordered_text_paths = _order_stroke_groups(groups)

    base_layers = (
        max(1, round(spec.base_height_mm / spec.layer_height_mm)) if spec.include_base else 0
    )
    text_layers = max(1, round(spec.text_height_mm / spec.layer_height_mm))
    total_layers = base_layers + text_layers

    # Keep plaque at least 12x12 mm and inside safe printable bed bounds.
    bx0 = min(pt[0] for pt in all_points) - spec.base_padding_mm
    bx1 = max(pt[0] for pt in all_points) + spec.base_padding_mm
    by0 = min(pt[1] for pt in all_points) - spec.base_padding_mm
    by1 = max(pt[1] for pt in all_points) + spec.base_padding_mm
    if bx1 - bx0 < 12.0:
        mid_x = (bx0 + bx1) / 2.0
        bx0, bx1 = mid_x - 6.0, mid_x + 6.0
    if by1 - by0 < 12.0:
        mid_y = (by0 + by1) / 2.0
        by0, by1 = mid_y - 6.0, mid_y + 6.0
    bx0, by0 = _clamp_xy(bx0, by0)
    bx1, by1 = _clamp_xy(bx1, by1)

    filament_area = pi * (filament_diameter_mm / 2.0) ** 2
    e_per_mm_base = (spec.layer_height_mm * spec.line_width_mm) / filament_area
    travel_f = round(spec.travel_speed_mm_s * 60.0, 1)
    first_f = round(spec.first_layer_speed_mm_s * 60.0, 1)
    print_f = round(spec.print_speed_mm_s * 60.0, 1)

    lines: list[str] = ["G90", "M83", "M106 P1 S0"]

    cur_x = 10.0
    cur_y = 10.0
    cur_z = 5.0
    positioned = False
    retracted = False

    def move_to_start(x0: float, y0: float, z: float) -> None:
        nonlocal cur_x, cur_y, cur_z, positioned, retracted
        if not positioned:
            lines.append(
                f"G0 X{format_number(x0)} Y{format_number(y0)} "
                f"Z{format_number(z)} F{format_number(travel_f)}"
            )
            cur_x, cur_y, cur_z = x0, y0, z
            positioned = True
            return

        dist_xy = hypot(x0 - cur_x, y0 - cur_y)
        if dist_xy > spec.line_width_mm * 1.5:
            if not retracted and spec.retract_mm > 0:
                lines.append(f"G1 E-{format_number(spec.retract_mm)} F2400")
                retracted = True
            if spec.z_hop_mm > 0:
                hop_z = round(max(cur_z, z) + spec.z_hop_mm, 3)
                lines.append(f"G0 Z{format_number(hop_z)} F1200")
                cur_z = hop_z
            lines.append(
                f"G0 X{format_number(x0)} Y{format_number(y0)} F{format_number(travel_f)}"
            )
            cur_x, cur_y = x0, y0
            if abs(cur_z - z) > 1e-4:
                lines.append(f"G0 Z{format_number(z)} F1200")
                cur_z = z
            if retracted and spec.retract_mm > 0:
                lines.append(f"G1 E{format_number(spec.retract_mm)} F2400")
                retracted = False
        else:
            if abs(z - cur_z) > 1e-4:
                lines.append(f"G0 Z{format_number(z)} F1200")
                cur_z = z
            if dist_xy >= MIN_SEGMENT_MM:
                lines.append(
                    f"G0 X{format_number(x0)} Y{format_number(y0)} F{format_number(travel_f)}"
                )
                cur_x, cur_y = x0, y0

    def extrude_path(
        raw_path: Sequence[tuple[float, float]],
        z: float,
        feedrate_mm_min: float,
        flow_mult: float,
    ) -> None:
        nonlocal cur_x, cur_y
        if len(raw_path) < 2:
            return
        compact: list[tuple[float, float]] = [raw_path[0]]
        for px, py in raw_path[1:]:
            if hypot(px - compact[-1][0], py - compact[-1][1]) >= MIN_SEGMENT_MM:
                compact.append((px, py))
        if len(compact) < 2:
            return

        move_to_start(compact[0][0], compact[0][1], z)
        for px, py in compact[1:]:
            dist_seg = hypot(px - cur_x, py - cur_y)
            if dist_seg < MIN_SEGMENT_MM:
                continue
            e_val = dist_seg * e_per_mm_base * flow_mult
            lines.append(
                f"G1 X{format_number(px)} Y{format_number(py)} "
                f"E{e_val:.5f} F{format_number(feedrate_mm_min)}"
            )
            cur_x, cur_y = px, py

    for layer_idx in range(total_layers):
        z = round((layer_idx + 1) * spec.layer_height_mm, 3)
        lines.append(";LAYER_CHANGE")
        lines.append(f";Z:{z:.3f}")

        if layer_idx == 1:
            lines.append("M106 P1 S255")
            if thermal is not None:
                if thermal.nozzle_c != thermal.nozzle_initial_layer_c:
                    lines.append(f"M104 S{thermal.nozzle_c:g}")
                if thermal.bed_c != thermal.bed_initial_layer_c:
                    lines.append(f"M140 S{thermal.bed_c:g}")

        feedrate = first_f if layer_idx == 0 else print_f
        flow_mult = 1.08 if layer_idx == 0 else 1.0

        if layer_idx < base_layers:
            lines.append(";TYPE:Outer wall")
            outer = _chamfered_rect_loop(bx0, by0, bx1, by1, chamfer=2.5)
            extrude_path(outer, z, feedrate, flow_mult)

            inset1 = spec.line_width_mm * 0.95
            if (bx1 - bx0) > inset1 * 3.0 and (by1 - by0) > inset1 * 3.0:
                inner = _chamfered_rect_loop(
                    bx0 + inset1, by0 + inset1, bx1 - inset1, by1 - inset1, chamfer=2.0
                )
                extrude_path(inner, z, feedrate, flow_mult)

            infill_inset = spec.line_width_mm * 1.85
            if (bx1 - bx0) > infill_inset * 2.5 and (by1 - by0) > infill_inset * 2.5:
                if layer_idx == 0:
                    lines.append(";TYPE:Bottom surface")
                elif layer_idx == base_layers - 1:
                    lines.append(";TYPE:Top surface")
                else:
                    lines.append(";TYPE:Solid infill")
                infill = _rectilinear_infill_path(
                    bx0 + infill_inset,
                    by0 + infill_inset,
                    bx1 - infill_inset,
                    by1 - infill_inset,
                    step=spec.line_width_mm * 0.96,
                    horizontal=(layer_idx % 2 == 0),
                )
                if infill:
                    extrude_path(infill, z, feedrate, flow_mult)
        else:
            lines.append(";TYPE:Outer wall")
            for stroke_path in ordered_text_paths:
                extrude_path(stroke_path, z, feedrate, flow_mult)

    return lines
