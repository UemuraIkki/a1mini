"""Measure the print body and generate a bounded toolpath sample."""

from itertools import pairwise
from math import atan2, degrees, hypot, pi

from a1mini.models import BoundingBox, FilamentSpec, GCodeAnalysis, ToolpathLayer, ToolpathSegment

from ._motion import AXES, Event, LayerTracker, MotionState, Point


class _Bounds:
    def __init__(self) -> None:
        self.low = [float("inf")] * 3
        self.high = [float("-inf")] * 3

    def add(self, point: Point) -> None:
        for axis, value in enumerate(point):
            self.low[axis] = min(self.low[axis], value)
            self.high[axis] = max(self.high[axis], value)

    def as_model(self) -> BoundingBox | None:
        if self.low[0] == float("inf"):
            return None
        return BoundingBox(
            x_min=self.low[0],
            y_min=self.low[1],
            z_min=self.low[2],
            x_max=self.high[0],
            y_max=self.high[1],
            z_max=self.high[2],
        )


class _Sample:
    def __init__(self, capacity: int) -> None:
        if capacity < 0:
            raise ValueError("sample_max_points must be nonnegative")
        self.capacity = capacity
        self.stride = 1
        self.seen = 0
        self.rows: list[tuple[int, int, float, ToolpathSegment]] = []

    def add(self, layer: int, event: Event) -> None:
        if self.capacity == 0:
            return
        for start, end in pairwise(event.points(preview=True)):
            index = self.seen
            self.seen += 1
            if index % self.stride:
                continue
            self.rows.append(
                (
                    index,
                    layer,
                    event.end[2],
                    ToolpathSegment(
                        x1=start[0],
                        y1=start[1],
                        z1=start[2],
                        x2=end[0],
                        y2=end[1],
                        z2=end[2],
                        extruding=event.deposited_mm > 0,
                        temp=event.nozzle_temp,
                        feedrate=event.feedrate,
                        nonplanar=event.nonplanar,
                        feature_type=event.feature_type,
                    ),
                )
            )
            if len(self.rows) > self.capacity:
                self.stride *= 2
                self.rows = [row for row in self.rows if row[0] % self.stride == 0]

    def layers(self, layer_z: dict[int, float]) -> list[ToolpathLayer]:
        result: dict[int, ToolpathLayer] = {}
        for _, layer, z, segment in self.rows:
            if layer not in result:
                result[layer] = ToolpathLayer(index=layer, z=layer_z.get(layer, z))
            result[layer].segments.append(segment)
        return list(result.values())


def filament_weight_g(length_mm: float, filament: FilamentSpec) -> float:
    return length_mm * pi * (filament.diameter_mm / 2) ** 2 * filament.density_g_cm3 / 1000


def parse_gcode(
    lines: list[str],
    sample_max_points: int = 40000,
    *,
    filament: FilamentSpec | None = None,
) -> tuple[GCodeAnalysis, list[ToolpathLayer]]:
    state = MotionState()
    tracker = LayerTracker()
    sample = _Sample(sample_max_points)
    bounds = _Bounds()
    analysis = GCodeAnalysis()
    body_positioned = False
    layer_z: dict[int, float] = {}
    for number, line in enumerate(lines, 1):
        event = state.consume(line, number)
        if event.invalid_numeric:
            continue
        if event.command in ("M104", "M109"):
            analysis.max_nozzle_temp_c = max(analysis.max_nozzle_temp_c, event.nozzle_temp)
        if event.command in ("M140", "M190"):
            analysis.max_bed_temp_c = max(analysis.max_bed_temp_c, event.bed_temp)
        if event.section != "body":
            continue
        layer = tracker.consume(event)
        if event.feedrate > 0:
            analysis.estimated_print_time_s += (event.distance or abs(event.e_delta)) * (
                60 / event.feedrate
            )
        if not event.is_spatial:
            continue
        extrusion = event.deposited_mm
        if extrusion > 0:
            analysis.total_extruded_mm += extrusion
            analysis.extruding_move_count += 1
            layer_z.setdefault(layer, event.end[2])
        points = event.points()
        if not body_positioned and not extrusion and event.arc is None:
            points = points[1:]
        for point in points:
            bounds.add(point)
        body_positioned |= any(axis in event.words for axis in AXES[:2])
        if event.nonplanar:
            dx, dy, dz = (b - a for a, b in zip(event.start, event.end, strict=True))
            analysis.nonplanar_segment_count += 1
            analysis.max_slope_degrees = max(
                analysis.max_slope_degrees,
                degrees(atan2(abs(dz), hypot(dx, dy))),
            )
        if not event.startup_travel:
            sample.add(layer, event)

    analysis.bounding_box = bounds.as_model()
    analysis.layer_count = tracker.index + 1 if tracker.has_motion else 0
    analysis.estimated_weight_g = filament_weight_g(
        analysis.total_extruded_mm,
        filament or FilamentSpec(),
    )
    return analysis, sample.layers(layer_z)
