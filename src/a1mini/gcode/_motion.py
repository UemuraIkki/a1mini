"""G-code words and modal motion shared by analysis and processors."""

import re
from dataclasses import dataclass, field
from math import atan2, ceil, cos, dist, hypot, isfinite, pi, sin, sqrt, tau

from .templates import STOCK_END_BEGIN, STOCK_END_END, STOCK_START_BEGIN, STOCK_START_END

AXES = "XYZ"
MOVES = frozenset({"G0", "G1", "G2", "G3"})
ARCS = frozenset({"G2", "G3"})
NUMBER = r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)"
COMMAND = re.compile(r"\s*(?:N\d+\s*)?([GMT])0*(\d+(?:\.\d+)?)", re.IGNORECASE)
WORD = re.compile(rf"([A-Z])\s*({NUMBER})", re.IGNORECASE)
PAREN_COMMENT = re.compile(r"\([^)]*\)")
TYPE = re.compile(r"^\s*(?:TYPE|FEATURE)\s*:\s*(.+)", re.IGNORECASE)
LAYER = re.compile(r"^\s*(?:LAYER_CHANGE\b|CHANGE_LAYER\b|LAYER\s*:\s*\d+)", re.IGNORECASE)
Point = tuple[float, float, float]


def format_number(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") if abs(value) >= 0.0000005 else "0"


def read_command(line: str) -> tuple[str, dict[str, float]]:
    code = PAREN_COMMENT.sub("", line.split(";", 1)[0])
    match = COMMAND.match(code)
    if not match:
        return "", {}
    words = {key.upper(): float(value) for key, value in WORD.findall(code[match.end() :])}
    return match[1].upper() + match[2], words


def edit_words(line: str, updates: dict[str, float]) -> str:
    if not updates:
        return line
    code, separator, comment = line.partition(";")
    match = COMMAND.match(code)
    if not match:
        return line
    remaining = dict(updates)

    def replace(found: re.Match[str]) -> str:
        key = found[1].upper()
        if key not in remaining:
            return found[0]
        return key + format_number(remaining.pop(key))

    # Ignore parenthesized comments while rewriting single-letter parameters.
    arguments = re.sub(
        rf"\([^)]*\)|{WORD.pattern}",
        lambda found: found[0] if found[1] is None else replace(found),
        code[match.end() :],
        flags=re.IGNORECASE,
    ).rstrip()
    rewritten = code[: match.end()] + arguments
    rewritten += "".join(f" {key}{format_number(value)}" for key, value in remaining.items())
    return f"{rewritten} {separator}{comment}" if separator else rewritten


@dataclass(slots=True)
class MotionState:
    position: Point = (0.0, 0.0, 0.0)
    offset: Point = (0.0, 0.0, 0.0)
    xyz_absolute: bool = True
    extruder_absolute: bool = True
    extruder_position: float = 0.0
    extrusion_debt: float = 0.0
    feedrate: float = 0.0
    nozzle_temp: float = 0.0
    bed_temp: float = 0.0
    bed_z_offset: float = 0.0
    fan_speed: float = 0.0
    feature_type: str | None = None
    arc_plane: str = "G17"
    section: str = "body"
    leaving_start: bool = False

    def consume(self, line: str, number: int = 0) -> "Event":
        marker = line.strip()
        if marker == STOCK_START_BEGIN:
            self.section = "start"
        elif marker == STOCK_END_BEGIN:
            self.section = "end"
        elif marker in (STOCK_START_END, STOCK_END_END):
            self.section = "body"
            self.leaving_start = marker == STOCK_START_END
            self.feature_type = None
            self.extrusion_debt = 0.0

        comment = line.partition(";")[2]
        if match := TYPE.match(comment):
            self.feature_type = match[1].strip()
        command, words = read_command(line)
        event = Event(
            line_number=number,
            command=command,
            words=words,
            section=self.section,
            start=self.position,
            end=self.position,
            xyz_absolute=self.xyz_absolute,
            extruder_absolute=self.extruder_absolute,
            e_before=self.extruder_position,
            feature_type=self.feature_type,
            layer_marker=bool(LAYER.match(comment)),
        )
        if not all(map(isfinite, words.values())):
            event.invalid_numeric = True
            return event
        if command in ("G90", "G91"):
            self.xyz_absolute = command == "G90"
        elif command in ("M82", "M83"):
            self.extruder_absolute = command == "M82"
        elif command in ("G17", "G18", "G19"):
            self.arc_plane = command
        elif command == "G92":
            self.offset = tuple(
                self.position[index] - words[axis] if axis in words else self.offset[index]
                for index, axis in enumerate(AXES)
            )
            self.extruder_position = words.get("E", self.extruder_position)
        elif command == "G29.1":
            self.bed_z_offset = words.get("Z", self.bed_z_offset)
        elif command == "G28":
            home = PAREN_COMMENT.sub("", line.split(";", 1)[0])
            selected = {axis for axis in AXES if axis in home.upper()}
            self.position = tuple(
                0.0 if not selected or axis in selected else value
                for axis, value in zip(AXES, self.position, strict=True)
            )
            self.offset = tuple(
                0.0 if not selected or axis in selected else value
                for axis, value in zip(AXES, self.offset, strict=True)
            )
        elif command in MOVES:
            self._move(event)
            if self.leaving_start and event.is_spatial:
                event.startup_travel = event.deposited_mm <= 0 and command not in ARCS
                self.leaving_start = False
        elif command in ("M104", "M109"):
            self.nozzle_temp = words.get("S", words.get("R", self.nozzle_temp))
        elif command in ("M140", "M190"):
            self.bed_temp = words.get("S", words.get("R", self.bed_temp))
        elif command in ("M106", "M107") and words.get("P", 1) == 1:
            self.fan_speed = words.get("S", 255.0) if command == "M106" else 0.0
        event.feedrate = self.feedrate
        event.nozzle_temp = self.nozzle_temp
        event.bed_temp = self.bed_temp
        event.fan_speed = self.fan_speed
        return event

    def _move(self, event: "Event") -> None:
        words = event.words
        self.feedrate = words.get("F", self.feedrate)
        target = tuple(
            words[argv] + (self.offset[index] if self.xyz_absolute else self.position[index])
            if argv in words
            else self.position[index]
            for index, argv in enumerate(AXES)
        )
        if not all(map(isfinite, target)):
            event.invalid_numeric = True
            return
        self.position = event.end = target
        if "E" in words:
            delta = words["E"] - self.extruder_position if self.extruder_absolute else words["E"]
            self.extruder_position = (
                words["E"] if self.extruder_absolute else self.extruder_position + delta
            )
            if not isfinite(delta) or not isfinite(self.extruder_position):
                event.invalid_numeric = True
                return
            event.e_delta = delta
            event.deposited_mm = max(0.0, delta - self.extrusion_debt) if event.is_spatial else 0.0
            if event.command in ARCS:
                event.deposited_mm = max(0.0, delta - self.extrusion_debt)
            self.extrusion_debt = max(0.0, self.extrusion_debt - delta)
        if event.command in ARCS:
            if self.arc_plane == "G17":
                event.arc = arc_geometry(event)
            event.invalid_arc = event.arc is None


@dataclass(slots=True)
class Event:
    line_number: int
    command: str
    words: dict[str, float]
    section: str
    start: Point
    end: Point
    xyz_absolute: bool
    extruder_absolute: bool
    e_before: float
    feature_type: str | None
    layer_marker: bool
    e_delta: float = 0.0
    deposited_mm: float = 0.0
    feedrate: float = 0.0
    nozzle_temp: float = 0.0
    bed_temp: float = 0.0
    fan_speed: float = 0.0
    arc: "Arc | None" = field(default=None)
    invalid_arc: bool = False
    invalid_numeric: bool = False
    startup_travel: bool = False

    @property
    def is_spatial(self) -> bool:
        return self.start != self.end or self.arc is not None

    @property
    def nonplanar(self) -> bool:
        return (
            self.command == "G1"
            and not self.startup_travel
            and hypot(self.end[0] - self.start[0], self.end[1] - self.start[1]) > 0.01
            and abs(self.end[2] - self.start[2]) > 0.005
        )

    @property
    def distance(self) -> float:
        if self.arc is not None:
            return hypot(self.arc.radius * self.arc.sweep, self.end[2] - self.start[2])
        return dist(self.start, self.end)

    def points(self, *, preview: bool = False) -> list[Point]:
        if self.arc is None:
            return [self.start, self.end]
        return self.arc.points(self.start, self.end, preview=preview)


@dataclass(slots=True)
class Arc:
    x: float
    y: float
    radius: float
    angle: float
    sweep: float

    def points(self, start: Point, end: Point, *, preview: bool) -> list[Point]:
        def fraction(angle: float) -> float:
            if self.sweep > 0:
                return ((angle - self.angle) % tau) / self.sweep
            return ((self.angle - angle) % tau) / abs(self.sweep)

        fractions = {f for index in range(4) if 0 < (f := fraction(index * pi / 2)) < 1}
        if preview:
            pieces = ceil(abs(self.sweep) / (pi / 18))
            fractions.update(index / pieces for index in range(1, pieces))
        return [
            start,
            *(
                (
                    self.x + self.radius * cos(self.angle + f * self.sweep),
                    self.y + self.radius * sin(self.angle + f * self.sweep),
                    start[2] + f * (end[2] - start[2]),
                )
                for f in sorted(fractions)
            ),
            end,
        ]


def arc_geometry(event: Event) -> Arc | None:
    sx, sy, _ = event.start
    ex, ey, _ = event.end
    words = event.words
    clockwise = event.command == "G2"
    if not all(-1_000_000 <= value <= 1_000_000 for value in (sx, sy, ex, ey)):
        return None
    if "I" in words or "J" in words:
        x, y = sx + words.get("I", 0), sy + words.get("J", 0)
        radius = hypot(sx - x, sy - y)
        if radius == 0 or abs(hypot(ex - x, ey - y) - radius) > 0.05:
            return None
    elif "R" in words:
        radius = abs(words["R"])
        dx, dy = ex - sx, ey - sy
        chord = hypot(dx, dy)
        if not 0 < chord <= 2 * radius or radius > 1_000_000:
            return None
        height = sqrt(max(0, radius**2 - (chord / 2) ** 2))
        sign = -1 if clockwise == (words["R"] > 0) else 1
        x = (sx + ex) / 2 - sign * dy / chord * height
        y = (sy + ey) / 2 + sign * dx / chord * height
    else:
        return None
    angle = atan2(sy - y, sx - x)
    end_angle = atan2(ey - y, ex - x)
    sweep = -((angle - end_angle) % tau or tau) if clockwise else (end_angle - angle) % tau or tau
    return Arc(x, y, radius, angle, sweep)


@dataclass(slots=True)
class LayerTracker:
    index: int = 0
    marker_pending: bool = False
    has_motion: bool = False
    has_deposition: bool = False
    explicit: bool = False
    print_z: float | None = None

    def consume(self, event: Event) -> int:
        if event.section != "body":
            return self.index
        if event.layer_marker:
            self.marker_pending |= self.has_motion and (self.explicit or self.has_deposition)
            self.explicit = True
        if event.is_spatial:
            if self.marker_pending:
                self.index += 1
                self.marker_pending = False
            self.has_motion = True
            self.has_deposition |= event.deposited_mm > 0
            if event.deposited_mm > 0 and abs(event.end[2] - event.start[2]) <= 0.005:
                z = event.end[2]
                if not self.explicit and self.print_z is not None and z > self.print_z + 0.005:
                    self.index += 1
                self.print_z = z
        return self.index
