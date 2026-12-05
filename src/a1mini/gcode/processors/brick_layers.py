"""Stagger alternate perimeter loops while preserving travel and extrusion modes."""

from collections import defaultdict
from itertools import groupby
from math import dist

from pydantic import Field

from a1mini.config import BUILD_VOLUME_Z
from a1mini.models import Model

from .._motion import Event, LayerTracker, MotionState, edit_words, format_number
from . import GCodeProcessor, ProcessorContext
from ._extrusion import ExtrusionRewrite

WALLS = frozenset({"inner wall", "outer wall", "external perimeter", "perimeter"})


class BrickParams(Model):
    z_shift_ratio: float = Field(default=0.5, ge=0, le=1)
    flow_multiplier: float = Field(default=1.02, gt=0, le=2)
    start_layer: int = Field(default=1, ge=1)


def _layer_loops(events: list[Event]) -> list[list[Event]]:
    named = any((event.feature_type or "").casefold() in WALLS for event in events)
    loops = []
    current: list[Event] = []

    def finish() -> None:
        if current and (
            named or (len(current) >= 3 and dist(current[0].start[:2], current[-1].end[:2]) <= 0.05)
        ):
            loops.append(current.copy())
        current.clear()

    for event in events:
        wall = (event.feature_type or "").casefold() in WALLS
        if event.deposited_mm > 0 and (wall or not named) and not event.nonplanar:
            if current and event.feature_type != current[-1].feature_type:
                finish()
            current.append(event)
            if len(current) >= 3 and dist(current[0].start[:2], event.end[:2]) <= 0.05:
                finish()
        elif event.is_spatial or (current and event.feature_type != current[-1].feature_type):
            finish()
    finish()
    return loops


def _offset_z(event: Event, shift: float) -> list[str]:
    commands = []
    if event.xyz_absolute:
        commands.append("G91")
    commands.append(f"G1 Z{format_number(shift)} F600")
    if event.xyz_absolute:
        commands.extend(["G90", "M82" if event.extruder_absolute else "M83"])
    if event.feedrate > 0:
        commands.append(f"G1 F{format_number(event.feedrate)}")
    return commands


class BrickLayersProcessor(GCodeProcessor):
    name = "brick_layers"
    label = "Brick layers"
    description = "Shift alternate wall loops vertically between the first and last print layers."
    param_schema = BrickParams.model_json_schema()

    def process(self, lines: list[str], ctx: ProcessorContext) -> list[str]:
        params = BrickParams.model_validate(ctx.params)
        shift = params.z_shift_ratio * ctx.layer_height_mm
        state = MotionState()
        tracker = LayerTracker()
        layers: dict[int, list[Event]] = defaultdict(list)
        events = []
        for number, line in enumerate(lines):
            event = state.consume(line, number)
            events.append(event)
            index = tracker.consume(event)
            if event.section == "body":
                layers[index].append(event)

        printed = [
            index for index, group in layers.items() if any(e.deposited_mm > 0 for e in group)
        ]
        shifted: set[int] = set()
        for layer, index in enumerate(printed):
            if not params.start_layer <= layer < len(printed) - 1:
                continue
            loops = _layer_loops(layers[index])
            for loop in loops[(layer - params.start_layer) % 2 :: 2]:
                if all(event.end[2] + shift <= BUILD_VOLUME_Z for event in loop):
                    shifted.update(event.line_number for event in loop)

        output = []
        extrusion = ExtrusionRewrite()
        for active, indexes in groupby(range(len(lines)), key=lambda index: index in shifted):
            group = list(indexes)
            if active and shift:
                output.extend(_offset_z(events[group[0]], shift))
            for index in group:
                event = events[index]
                updates = extrusion.update(event, params.flow_multiplier if active else 1.0)
                if active and shift and "Z" in event.words and event.xyz_absolute:
                    updates["Z"] = event.words["Z"] + shift
                output.append(edit_words(lines[index], updates))
            if active and shift:
                output.extend(_offset_z(events[group[-1]], -shift))
        return output
