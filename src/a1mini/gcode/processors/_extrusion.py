"""Preserve the modal E register when one or more extrusion moves are scaled."""

from dataclasses import dataclass

from .._motion import Event


@dataclass(slots=True)
class ExtrusionRewrite:
    offset: float = 0.0

    def update(self, event: Event, multiplier: float) -> dict[str, float]:
        if event.command == "G92" and "E" in event.words:
            self.offset = 0.0
        if "E" not in event.words or event.command not in ("G0", "G1", "G2", "G3"):
            return {}
        # Keep the portion of a positive move used to recover a prior retraction.
        delta = event.e_delta + event.deposited_mm * (multiplier - 1.0)
        self.offset += delta - event.e_delta
        value = event.words["E"] + self.offset if event.extruder_absolute else delta
        return {"E": value} if abs(value - event.words["E"]) >= 0.0000005 else {}
