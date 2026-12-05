"""Set nozzle, bed, and part cooling targets at Z-zone transitions."""

from pydantic import Field, model_validator

from a1mini.config import MAX_BED_TEMP_C, MAX_NOZZLE_TEMP_C
from a1mini.models import Model

from .._motion import MotionState, format_number
from . import GCodeProcessor, ProcessorContext


class ThermalZone(Model):
    min_z: float
    max_z: float
    nozzle_temp_c: float | None = None
    bed_temp_c: float | None = None
    fan_percent: float | None = None

    @model_validator(mode="after")
    def ordered(self):
        if self.max_z <= self.min_z:
            raise ValueError("Each thermal zone requires min_z < max_z")
        return self


class ThermalGradientParams(Model):
    zones: list[ThermalZone] = Field(default_factory=list)


class ThermalGradientProcessor(GCodeProcessor):
    name = "thermal_gradient"
    label = "Thermal gradient"
    description = "Set heater targets and part-fan duty cycle as the tool enters each Z range."
    param_schema = ThermalGradientParams.model_json_schema()

    def process(self, lines: list[str], ctx: ProcessorContext) -> list[str]:
        params = ThermalGradientParams.model_validate(ctx.params)
        zones = sorted(params.zones, key=lambda zone: zone.min_z)
        if any(left.max_z > right.min_z for left, right in zip(zones, zones[1:], strict=False)):
            raise ValueError("Thermal zones must not overlap")
        state = MotionState()
        output = []
        current: ThermalZone | None = None
        for line in lines:
            event = state.consume(line)
            if event.section == "body" and event.is_spatial:
                z = event.end[2]
                new = next((zone for zone in zones if zone.min_z <= z < zone.max_z), None)
                if new is None and zones and z == zones[-1].max_z:
                    new = zones[-1]
                if new is not None and new is not current:
                    for key, value, maximum in (
                        ("M104 S", new.nozzle_temp_c, MAX_NOZZLE_TEMP_C),
                        ("M140 S", new.bed_temp_c, MAX_BED_TEMP_C),
                    ):
                        if value is not None:
                            output.append(key + format_number(max(0.0, min(maximum, value))))
                    if new.fan_percent is not None:
                        output.append(
                            f"M106 P1 S{round(max(0, min(100, new.fan_percent)) * 255 / 100)}"
                        )
                current = new
            output.append(line)
        return output
