"""Initialize print flow, feedrate, acceleration and pressure advance modifiers."""

from pydantic import Field

from a1mini.models import Model

from .._motion import format_number
from . import GCodeProcessor, ProcessorContext


class FlowPressureParams(Model):
    flow_percent: float | None = Field(default=None, ge=50, le=150)
    speed_percent: float | None = Field(default=None, ge=10, le=150)
    max_accel: float | None = Field(default=None, gt=0, le=10000)
    pressure_advance_k: float | None = Field(default=None, ge=0, le=0.2)


class FlowPressureProcessor(GCodeProcessor):
    name = "flow_pressure"
    label = "Flow and pressure"
    description = "Set initial flow and speed percentages, acceleration, and pressure advance."
    param_schema = FlowPressureParams.model_json_schema()

    def process(self, lines: list[str], ctx: ProcessorContext) -> list[str]:
        params = FlowPressureParams.model_validate(ctx.params)
        commands = (
            ("M221 S", params.flow_percent),
            ("M220 S", params.speed_percent),
            ("M204 S", params.max_accel),
            ("M900 K", params.pressure_advance_k),
        )
        return [
            *(prefix + format_number(value) for prefix, value in commands if value is not None),
            *lines,
        ]
