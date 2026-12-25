"""Synchronous printer interface and shared command validation."""

import re
from abc import ABC, abstractmethod
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from pydantic import TypeAdapter

from a1mini.gcode._motion import COMMAND, NUMBER, PAREN_COMMENT, WORD, format_number
from a1mini.gcode.validator import DANGEROUS_CODES
from a1mini.models import (
    BedTemp,
    CalibrationConfig,
    ConnectionDiagnostics,
    NozzleTemp,
    PrinterStatus,
    SDFileEntry,
    SpeedLevel,
)

NOZZLE = TypeAdapter(NozzleTemp)
BED = TypeAdapter(BedTemp)
SPEED = TypeAdapter(SpeedLevel)


def validate_inline_gcode(line: str) -> str:
    """Require one unambiguous ASCII command and enforce heater limits."""
    if not line.isascii() or any(ord(char) < 32 and char != "\t" for char in line):
        raise ValueError("G-code must be one ASCII line")
    code = PAREN_COMMENT.sub("", line.split(";", 1)[0]).strip()
    match = COMMAND.match(code)
    if not match:
        raise ValueError("Expected one G-code command")
    command = match[1].upper() + match[2]
    if command.partition(".")[0] in DANGEROUS_CODES:
        raise ValueError(f"{command} is blocked")
    words = code[match.end() :].strip()
    if command == "G28":
        tokens = words.upper().split()
        if any(not re.fullmatch(rf"[XYZO](?:{NUMBER})?", token) for token in tokens):
            raise ValueError("Invalid G-code parameters")
        axes = [token[0] for token in tokens]
        if len(axes) != len(set(axes)):
            raise ValueError("Ambiguous G-code parameters")
        return code
    if re.sub(WORD, "", words).strip():
        raise ValueError("Invalid G-code parameters")
    params = [(name.upper(), float(value)) for name, value in WORD.findall(words)]
    letters = {name for name, _ in params}
    if len(params) != len(letters) or letters & {"G", "M"}:
        raise ValueError("Ambiguous G-code parameters")
    heater = {"M104": NOZZLE, "M109": NOZZLE, "M140": BED, "M190": BED}.get(
        command.partition(".")[0]
    )
    if heater is not None:
        if "." in command:
            raise ValueError("Fractional heater command code is ambiguous")
        if not letters & {"S", "R"} or letters - {"S", "R", "T"}:
            raise ValueError("Expected an explicit S or R heater target")
        for name, value in params:
            if name in {"S", "R"}:
                heater.validate_python(value)
    return code


def temperature_commands(nozzle_c: float | None, bed_c: float | None) -> list[str]:
    commands = []
    if nozzle_c is not None:
        commands.append(f"M104 S{format_number(NOZZLE.validate_python(nozzle_c))}")
    if bed_c is not None:
        commands.append(f"M140 S{format_number(BED.validate_python(bed_c))}")
    if not commands:
        raise ValueError("Provide at least one temperature target")
    return commands


def sd_path(path: str) -> str:
    """Canonical absolute SD path for FTP commands and the mock filesystem."""
    if any(ord(char) < 32 or ord(char) == 127 for char in path) or "\\" in path:
        raise ValueError("Invalid SD path")
    clean = PurePosixPath("/" + path.lstrip("/"))
    if ".." in clean.parts:
        raise ValueError("Invalid SD path")
    return clean.as_posix()


def print_filename(filename: str) -> str:
    if (
        sd_path(filename) != f"/{filename}"
        or "/" in filename
        or any(char in filename for char in "#?%")
    ):
        raise ValueError("Expected an SD root filename")
    if not filename.lower().endswith(".gcode.3mf"):
        raise ValueError("Expected a .gcode.3mf filename")
    return filename


class PrinterClient(ABC):
    """Blocking methods. Async callers run them in a worker thread."""

    @abstractmethod
    def get_status(self) -> PrinterStatus: ...

    @abstractmethod
    def test_connection(self) -> ConnectionDiagnostics: ...

    @abstractmethod
    def capture_camera(self) -> bytes: ...

    @abstractmethod
    def list_files(self, path: str = "/") -> list[SDFileEntry]: ...

    @abstractmethod
    def upload_file(self, local_path: Path, remote_name: str) -> None: ...

    @abstractmethod
    def download_file(self, remote_path: str, local_path: Path) -> None: ...

    @abstractmethod
    def delete_file(self, remote_path: str) -> None: ...

    @abstractmethod
    def start_print(
        self,
        remote_filename: str,
        calibration: CalibrationConfig,
        use_ams: bool = False,
        timelapse: bool = False,
        plate: int = 1,
    ) -> None: ...

    @abstractmethod
    def pause(self) -> None: ...

    @abstractmethod
    def resume(self) -> None: ...

    @abstractmethod
    def stop(self) -> None: ...

    @abstractmethod
    def set_temperatures(
        self, nozzle_c: float | None = None, bed_c: float | None = None
    ) -> None: ...

    @abstractmethod
    def set_speed_level(self, level: int) -> None: ...

    @abstractmethod
    def set_chamber_light(self, on: bool) -> None: ...

    @abstractmethod
    def send_gcode_line(self, line: str) -> None: ...

    def send_gcode_lines(self, lines: Sequence[str]) -> None:
        for line in lines:
            self.send_gcode_line(line)

    @abstractmethod
    def close(self) -> None: ...
