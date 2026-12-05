"""Tune overhang and bridge moves, restoring the body fan and feedrate."""

from pydantic import Field

from a1mini.models import Model

from .._motion import MOVES, MotionState, edit_words, format_number
from . import GCodeProcessor, ProcessorContext
from ._extrusion import ExtrusionRewrite

OVERHANG_FEATURES = frozenset(
    {
        "overhang wall",
        "bridge",
        "bridge infill",
        "overhang perimeter",
        "internal bridge",
    }
)


class OverhangParams(Model):
    speed_factor: float = Field(default=0.65, gt=0, le=1)
    flow_factor: float = Field(default=0.95, gt=0, le=2)


class OverhangTuningProcessor(GCodeProcessor):
    name = "overhang_tuning"
    label = "Overhang tuning"
    description = "Slow overhangs and bridges, adjust deposited filament, and boost part cooling."
    param_schema = OverhangParams.model_json_schema()

    def process(self, lines: list[str], ctx: ProcessorContext) -> list[str]:
        params = OverhangParams.model_validate(ctx.params)
        state = MotionState()
        extrusion = ExtrusionRewrite()
        output = []
        active = False
        emitted_feed = 0.0
        for line in lines:
            event = state.consume(line)
            tuned = event.section == "body" and (
                (event.feature_type or "").casefold() in OVERHANG_FEATURES
            )
            part_fan_command = event.command in ("M106", "M107") and event.words.get("P", 1) == 1
            if tuned != active:
                output.append(
                    "M106 P1 S255" if tuned else f"M106 P1 S{format_number(state.fan_speed)}"
                )
                active = tuned
            if active and part_fan_command:
                continue
            updates = extrusion.update(event, params.flow_factor if active else 1.0)
            if event.command in MOVES:
                feed = event.feedrate * params.speed_factor if active else event.feedrate
                if feed > 0 and ("F" in event.words or emitted_feed != feed):
                    updates["F"] = feed
                    emitted_feed = feed
            output.append(edit_words(line, updates))
        if active:
            output.append(f"M106 P1 S{format_number(state.fan_speed)}")
            if state.feedrate > 0 and state.feedrate != emitted_feed:
                output.append(f"G1 F{format_number(state.feedrate)}")
        return output
