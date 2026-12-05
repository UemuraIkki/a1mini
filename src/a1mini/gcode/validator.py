"""Validate the commands and movement envelope of a proposed print."""

import re

from a1mini.config import (
    BUILD_VOLUME_X,
    BUILD_VOLUME_Y,
    BUILD_VOLUME_Z,
    MAX_BED_TEMP_C,
    MAX_NOZZLE_TEMP_C,
)
from a1mini.models import ValidationIssue, ValidationReport

from ._motion import COMMAND, MOVES, PAREN_COMMENT, WORD, MotionState
from .templates import (
    STOCK_END_BEGIN,
    STOCK_END_END,
    STOCK_MARKERS,
    STOCK_START_BEGIN,
    STOCK_START_END,
)

LIMITS = (BUILD_VOLUME_X, BUILD_VOLUME_Y, BUILD_VOLUME_Z)
TOLERANCE_MM = 0.05
BORDER_MM = 5.0
DANGEROUS_CODES = frozenset({"M502", "M999", "M112"})
TEXT_PARAM_COMMANDS = frozenset({"M117", "M486", "M624", "M625", "M1002", "M1006"})


def _syntax_issue(line: str) -> str | None:
    if any(ord(char) < 32 and char != "\t" for char in line):
        return "A G-code line contains a control character"
    code = PAREN_COMMENT.sub("", line.split(";", 1)[0])
    if not code.strip():
        return None
    match = COMMAND.match(code)
    if not match:
        return "Expected a G-code command"
    params = code[match.end() :]
    command = match[1].upper() + match[2].partition(".")[0]
    if command in TEXT_PARAM_COMMANDS:
        if re.search(r"\bM0*(?:112|502|999)\b", params, re.IGNORECASE):
            return "Multiple G-code commands share one line"
        return None
    letters = [name.upper() for name, _ in WORD.findall(params)]
    if set(letters) & {"G", "M"}:
        return "Multiple G-code commands share one line"
    allowed_heater_words = {"S", "R", "T", "H"} if command in {"M104", "M109"} else {"S", "R", "T"}
    if command in {"M104", "M109", "M140", "M190"} and (
        "." in match[2]
        or WORD.sub("", params).strip()
        or len(set(letters)) != len(letters)
        or set(letters) - allowed_heater_words
        or not set(letters) & {"S", "R"}
    ):
        return "Expected an unambiguous heater target"
    return None


def validate_gcode(
    lines: list[str],
    allow_nonplanar: bool = True,
    *,
    trusted_stock: bool = True,
) -> ValidationReport:
    report = ValidationReport()

    def add(code: str, message: str, line_number: int | None = None, *, error: bool) -> None:
        issues = report.errors if error else report.warnings
        issues.append(
            ValidationIssue(
                severity="error" if error else "warning",
                code=code,
                message=message,
                line_number=line_number,
            )
        )

    state = MotionState()
    extruding = False
    reported_border = False
    reported_nonplanar = False
    boundary_modes: tuple[bool, bool] | None = None
    expected_marker = None
    seen_start = False
    seen_end = False
    saw_body_motion = False
    for number, line in enumerate(lines, 1):
        marker = line.strip()
        if not trusted_stock and marker in STOCK_MARKERS:
            continue
        if issue := _syntax_issue(line):
            add("unsafe_command_line", issue, number, error=True)
            continue
        if marker == STOCK_START_BEGIN or marker == STOCK_END_BEGIN:
            is_start = marker == STOCK_START_BEGIN
            if expected_marker or seen_end or (is_start and (seen_start or saw_body_motion)):
                add("stock_markers", "Stock markers are out of order", number, error=True)
            expected_marker = STOCK_START_END if is_start else STOCK_END_END
            seen_start |= is_start
            seen_end |= not is_start
        elif marker in (STOCK_START_END, STOCK_END_END):
            if expected_marker != marker:
                add("stock_markers", "Unexpected stock section terminator", number, error=True)
            expected_marker = None

        event = state.consume(line, number)
        command, words = event.command, event.words
        if marker == STOCK_START_END:
            boundary_modes = state.xyz_absolute, state.extruder_absolute
        if event.invalid_numeric:
            add(
                "invalid_number", "A G-code command contains a non-finite value", number, error=True
            )
            continue
        if command.partition(".")[0] in DANGEROUS_CODES:
            add("dangerous_command", f"{command} is blocked", number, error=True)
        if command in MOVES and words.get("F", 0) > 36000:
            add("high_feedrate", "Feedrate exceeds 36000 mm/min", number, error=False)
        for codes, maximum, key, heater, target_words in (
            (("M104", "M109"), MAX_NOZZLE_TEMP_C, "nozzle_temperature", "Nozzle", ("S", "R", "H")),
            (("M140", "M190"), MAX_BED_TEMP_C, "bed_temperature", "Bed", ("S", "R")),
        ):
            if command in codes and any(
                not 0 <= words[word] <= maximum for word in target_words if word in words
            ):
                add(key, f"{heater} target must be within 0–{maximum:g} °C", number, error=True)
        if event.section != "body":
            continue
        if seen_end and command:
            add("stock_markers", "G-code follows the stock end section", number, error=True)
        if command in {"G20", "G90.1", "G91.1"}:
            add("unsupported_mode", f"{command} is unsupported for body motion", number, error=True)
        if boundary_modes and (state.xyz_absolute, state.extruder_absolute) != boundary_modes:
            add(
                "mode_switch",
                "Motion mode changes at the start-to-body boundary",
                number,
                error=False,
            )
            boundary_modes = None
        if command not in MOVES:
            continue
        if event.invalid_arc:
            add("unsupported_arc", "Arc must describe a valid XY circle", number, error=True)
        if event.is_spatial or any(axis in words for axis in "XYZ"):
            points = event.points()
            if not saw_body_motion and event.deposited_mm <= 0 and event.arc is None:
                points = points[1:]
            saw_body_motion |= event.is_spatial
            for x, y, z in points:
                if any(
                    not -TOLERANCE_MM - 1e-9 <= value <= limit + TOLERANCE_MM + 1e-9
                    for value, limit in zip((x, y, z), LIMITS, strict=True)
                ):
                    add(
                        "out_of_bounds",
                        f"Body position ({x:g}, {y:g}, {z:g}) exceeds the bed",
                        number,
                        error=True,
                    )
                    break
                if (
                    not reported_border
                    and min(x, y, BUILD_VOLUME_X - x, BUILD_VOLUME_Y - y) <= BORDER_MM
                ):
                    add(
                        "near_border",
                        "Body motion comes within 5 mm of the plate border",
                        number,
                        error=False,
                    )
                    reported_border = True
        if event.is_spatial:
            extruding |= event.deposited_mm > 0
            boundary_modes = None
        if event.nonplanar and not reported_nonplanar:
            add("nonplanar", "Body contains non-planar moves", number, error=not allow_nonplanar)
            reported_nonplanar = True

    if expected_marker:
        add("stock_markers", "Stock section is missing its end marker", error=True)
    if not extruding:
        add("no_extrusion", "The print body contains no extruding moves", error=True)
    report.is_valid = not report.errors
    return report
