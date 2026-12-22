"""Clamp travel feedrates and acceleration targets to protect tall prints."""

from pydantic import Field

from a1mini.models import Model

from .._motion import MOVES, edit_words, read_command
from . import GCodeProcessor, ProcessorContext

ACCEL_WORDS = ("S", "P", "R", "T")


class MotionLimitParams(Model):
    max_feedrate_mm_min: float | None = Field(default=None, ge=1, le=42000)
    max_accel_mm_s2: float | None = Field(default=None, ge=100, le=20000)


class MotionLimitsProcessor(GCodeProcessor):
    name = "motion_limits"
    label = "Motion limits"
    description = (
        "Cap travel feedrates and M204 acceleration targets so rapid moves "
        "do not knock over tall supports or thin features."
    )
    param_schema = MotionLimitParams.model_json_schema()

    def process(self, lines: list[str], ctx: ProcessorContext) -> list[str]:
        params = MotionLimitParams.model_validate(ctx.params)
        if params.max_feedrate_mm_min is None and params.max_accel_mm_s2 is None:
            return list(lines)
        output: list[str] = []
        for line in lines:
            command, words = read_command(line)
            updates: dict[str, float] = {}
            if params.max_feedrate_mm_min is not None and command in MOVES:
                if (feed := words.get("F", 0)) > params.max_feedrate_mm_min:
                    updates["F"] = params.max_feedrate_mm_min
            if params.max_accel_mm_s2 is not None and command == "M204":
                for key in ACCEL_WORDS:
                    if (value := words.get(key, 0)) > params.max_accel_mm_s2:
                        updates[key] = params.max_accel_mm_s2
            output.append(edit_words(line, updates))
        return output
