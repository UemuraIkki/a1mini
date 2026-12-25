"""Local A1 mini simulator with a virtual SD and a synthetic JPEG camera."""

import shutil
from datetime import UTC, datetime
from io import BytesIO
from math import ceil, isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from time import monotonic

from PIL import Image, ImageDraw

from a1mini.config import Settings
from a1mini.gcode._motion import read_command
from a1mini.gcode.packer import unpack_gcode_from_3mf
from a1mini.gcode.parser import parse_gcode
from a1mini.models import (
    SPEED_LABELS,
    CalibrationConfig,
    ConnectionDiagnostics,
    Phase,
    PrinterStatus,
    SDFileEntry,
)

from .base import (
    SPEED,
    PrinterClient,
    print_filename,
    sd_path,
    temperature_commands,
    validate_inline_gcode,
)

AMBIENT_C = 23.0


class MockPrinterClient(PrinterClient):
    def __init__(self, settings: Settings):
        self._root = settings.data_dir / "mock_sd"
        self._lock = RLock()
        self._state = PrinterStatus(
            connected=True,
            state="IDLE",
            phase="IDLE",
            stage="IDLE",
            progress_percent=0,
            nozzle_temp_c=AMBIENT_C,
            bed_temp_c=AMBIENT_C,
            nozzle_target_c=0,
            bed_target_c=0,
            speed_level=2,
            speed_label="standard",
            fan_part_percent=0,
            nozzle_diameter_mm=0.4,
            nozzle_type="stainless_steel",
            external_spool={
                "material": "PLA",
                "color": "#FFFFFF",
                "nozzle_temp_min_c": 190,
                "nozzle_temp_max_c": 240,
                "k": 0.02,
            },
            firmware_version="mock",
            chamber_light=True,
            sd_present=True,
            ams_enabled=settings.ams_enabled,
            updated_at=datetime.now(UTC),
        )
        self._schedule: list[tuple[Phase, float]] = []
        self._step = 0
        self._elapsed = 0.0
        self._last_clock = monotonic()
        self._manual = False
        self._paused = False
        self._head_x = 90.0
        self._head_y = 90.0
        self._head_moved = False

    def _phase(self, phase: Phase) -> None:
        self._state.phase = phase
        self._state.state = phase
        self._state.stage = phase
        self._state.fan_part_percent = 100 if phase == "PRINTING" else 0

    def _heat(self, seconds: float) -> None:
        for field, target, rate in (
            ("nozzle_temp_c", self._state.nozzle_target_c, 30),
            ("bed_temp_c", self._state.bed_target_c, 7),
        ):
            current = getattr(self._state, field)
            desired = max(AMBIENT_C, target)
            change = desired - current
            setattr(self._state, field, current + max(-rate * seconds, min(rate * seconds, change)))

    def _tick(self, seconds: float) -> None:
        while seconds > 0 and not self._paused and self._step < len(self._schedule):
            phase, duration = self._schedule[self._step]
            used = min(seconds, duration - self._elapsed)
            self._heat(used)
            self._elapsed += used
            seconds -= used
            if phase == "PRINTING":
                fraction = min(1.0, self._elapsed / duration)
                self._state.progress_percent = round(fraction * 100, 1)
                self._state.layer_num = min(
                    self._state.total_layer_num,
                    1 + int(fraction * self._state.total_layer_num),
                )
            if self._elapsed >= duration:
                self._step += 1
                self._elapsed = 0
                if self._step < len(self._schedule):
                    self._phase(self._schedule[self._step][0])
                else:
                    self._finish("FINISH")
        self._heat(seconds)
        self._state.remaining_time_s = (
            ceil(sum(duration for _, duration in self._schedule[self._step :]) - self._elapsed)
            if self._step < len(self._schedule)
            else 0
        )
        self._state.updated_at = datetime.now(UTC)

    def _finish(self, phase: Phase) -> None:
        self._schedule = []
        self._step = 0
        self._elapsed = 0
        self._paused = False
        self._state.nozzle_target_c = 0
        self._state.bed_target_c = 0
        self._state.remaining_time_s = 0
        self._phase(phase)

    def _sync(self) -> None:
        now = monotonic()
        self._tick(0 if self._manual else now - self._last_clock)
        self._last_clock = now

    def advance(self, seconds: float) -> None:
        """Switch to the deterministic clock and advance it by seconds."""
        if not isfinite(seconds) or seconds < 0:
            raise ValueError("Advance requires a finite non-negative duration")
        with self._lock:
            self._manual = True
            self._tick(seconds)

    def get_status(self) -> PrinterStatus:
        with self._lock:
            self._sync()
            return self._state.model_copy(deep=True)

    def test_connection(self) -> ConnectionDiagnostics:
        return ConnectionDiagnostics(
            host_reachable=True,
            mqtt_connected=True,
            ftps_connected=True,
            camera_connected=True,
            mqtt_detail="Simulated status",
            ftps_detail="Virtual SD",
            camera_detail="Pillow simulator",
            camera_frame_bytes=len(self.capture_camera()),
            message="Mock printer is ready",
        )

    def _sd_file(self, path: str) -> Path:
        root = self._root.resolve()
        candidate = root / sd_path(path).lstrip("/")
        if not candidate.resolve().is_relative_to(root):
            raise ValueError("SD path leaves the virtual card")
        return candidate

    def list_files(self, path: str = "/") -> list[SDFileEntry]:
        folder = self._sd_file(path)
        with self._lock:
            if not folder.exists() and folder == self._root.resolve():
                return []
            return [
                SDFileEntry(
                    name=item.name,
                    path="/" + item.relative_to(self._root.resolve()).as_posix(),
                    size_bytes=0 if item.is_dir() else item.stat().st_size,
                    is_directory=item.is_dir(),
                )
                for item in sorted(folder.iterdir())
                if not item.is_symlink()
            ]

    def upload_file(self, local_path: Path, remote_name: str) -> None:
        target = self._sd_file(print_filename(remote_name))
        with self._lock:
            target.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=target.parent, delete=False) as tempfile:
                temporary = Path(tempfile.name)
                try:
                    with Path(local_path).open("rb") as source:
                        shutil.copyfileobj(source, tempfile)
                    tempfile.close()
                    temporary.replace(target)
                finally:
                    temporary.unlink(missing_ok=True)

    def download_file(self, remote_path: str, local_path: Path) -> None:
        with self._lock:
            shutil.copyfile(self._sd_file(remote_path), local_path)

    def delete_file(self, remote_path: str) -> None:
        with self._lock:
            self._sd_file(remote_path).unlink()

    def start_print(
        self,
        remote_filename: str,
        calibration: CalibrationConfig,
        use_ams: bool = False,
        timelapse: bool = False,
        plate: int = 1,
    ) -> None:
        with self._lock:
            self._sync()
            if self._schedule:
                raise ValueError("A mock print is already active")
            path = self._sd_file(print_filename(remote_filename))
            lines = unpack_gcode_from_3mf(path, plate).splitlines()
            analysis, _ = parse_gcode(lines, sample_max_points=0)
            phases: list[tuple[Phase, float]] = [("PREHEATING", 8)]
            if calibration.vibration_calibration and not calibration.fast_start:
                phases.append(("VIBRATION_CALIBRATION", 5))
            if calibration.bed_leveling:
                phases.append(("BED_LEVELING", 5))
            if calibration.flow_dynamics_calibration:
                phases.append(("FLOW_CALIBRATION", 4))
            phases.append(("PRINTING", max(15, min(240, analysis.estimated_print_time_s))))
            self._schedule = phases
            self._step = 0
            self._elapsed = 0
            self._state.progress_percent = 0
            self._state.layer_num = 0
            self._state.total_layer_num = max(analysis.layer_count, 1)
            self._state.nozzle_target_c = analysis.max_nozzle_temp_c
            self._state.bed_target_c = analysis.max_bed_temp_c
            self._state.filename = remote_filename
            self._state.subtask_name = remote_filename.removesuffix(".gcode.3mf")
            self._state.ams_enabled = use_ams
            self._phase("PREHEATING")
            self._last_clock = monotonic()

    def pause(self) -> None:
        with self._lock:
            self._sync()
            if self._schedule and not self._paused:
                self._paused = True
                self._phase("PAUSED")

    def resume(self) -> None:
        with self._lock:
            self._sync()
            if self._paused:
                self._paused = False
                self._phase(self._schedule[self._step][0])

    def stop(self) -> None:
        with self._lock:
            self._sync()
            if self._schedule:
                self._finish("CANCELLED")

    def set_temperatures(self, nozzle_c: float | None = None, bed_c: float | None = None) -> None:
        lines = temperature_commands(nozzle_c, bed_c)
        with self._lock:
            for line in lines:
                self.send_gcode_line(line)

    def set_speed_level(self, level: int) -> None:
        with self._lock:
            self._state.speed_level = SPEED.validate_python(level)
            self._state.speed_label = SPEED_LABELS[level]

    def set_chamber_light(self, on: bool) -> None:
        with self._lock:
            self._state.chamber_light = on
            self._state.updated_at = datetime.now(UTC)

    def send_gcode_line(self, line: str) -> None:
        command, words = read_command(validate_inline_gcode(line))
        with self._lock:
            self._sync()
            if command in {"M104", "M109"}:
                self._state.nozzle_target_c = words.get("S", words.get("R"))
            elif command in {"M140", "M190"}:
                self._state.bed_target_c = words.get("S", words.get("R"))
            elif command == "G28":
                self._head_x = 0.0
                self._head_y = 0.0
                self._head_moved = True
            elif command in {"G0", "G1"}:
                if "X" in words:
                    self._head_x = max(0.0, min(180.0, float(words["X"])))
                    self._head_moved = True
                if "Y" in words:
                    self._head_y = max(0.0, min(180.0, float(words["Y"])))
                    self._head_moved = True

    def capture_camera(self) -> bytes:
        status = self.get_status()
        image = Image.new("RGB", (640, 360), "#151719")
        draw = ImageDraw.Draw(image)

        # Subtle enclosure frame & back rail
        draw.rectangle((0, 0, 639, 359), fill="#151719")
        draw.line(((0, 92), (639, 92)), fill="#25292E", width=2)
        draw.rectangle((86, 52, 102, 286), fill="#2B3036", outline="#3C424A")
        draw.rectangle((86, 52, 548, 66), fill="#2B3036", outline="#3C424A")

        # Textured PEI build plate (perspective 180 x 180 mm)
        bed_heating = (status.bed_target_c or 0) >= 35
        plate_outline = "#D97706" if bed_heating else "#4E555E"
        plate_fill = "#24272B"
        draw.polygon(
            ((196, 134), (444, 134), (552, 296), (88, 296)),
            fill=plate_fill,
            outline=plate_outline,
        )
        # Perspective grid (10 divisions)
        for i in range(1, 10):
            t = i / 10
            top_x = 196 + (444 - 196) * t
            bot_x = 88 + (552 - 88) * t
            draw.line(((top_x, 134), (bot_x, 296)), fill="#32373D")
            y = 134 + (296 - 134) * t
            left_x = 196 - (196 - 88) * t
            right_x = 444 + (552 - 444) * t
            draw.line(((left_x, y), (right_x, y)), fill="#32373D")

        # Center build target crosshair
        cx, cy = 320, 215
        draw.line(((cx - 12, cy), (cx + 12, cy)), fill="#4A515B")
        draw.line(((cx, cy - 8), (cx, cy + 8)), fill="#4A515B")

        # Extruded print silhouette + live layer highlight
        progress = float(status.progress_percent or 0)
        is_active = status.phase in {
            "PREHEATING",
            "VIBRATION_CALIBRATION",
            "BED_LEVELING",
            "FLOW_CALIBRATION",
            "PRINTING",
            "PAUSED",
            "FINISH",
        }
        layers = max(1 if is_active else 0, int(progress * 0.72))
        top_y = cy
        for layer in range(layers):
            wave = abs(12 - (layer % 24)) * 0.45
            rx = int(34 + wave)
            ry = 14
            y = cy + 12 - layer
            top_y = y
            is_top = layer == layers - 1
            outline = "#E05A00" if (is_top and status.phase == "PRINTING") else "#0F8A47"
            fill = "#1F3B2E" if not is_top else "#2D6A4F"
            draw.ellipse((cx - rx, y - ry, cx + rx, y + ry), fill=fill, outline=outline)

        # Toolhead carriage position based on phase
        if status.phase == "PRINTING":
            head_x = cx + int(((layers * 17) % 52) - 26)
            head_y = max(72, top_y - 44)
        elif status.phase in {"BED_LEVELING", "VIBRATION_CALIBRATION", "FLOW_CALIBRATION"}:
            head_x = 240 + int((status.updated_at.second * 37) % 160)
            head_y = 112
        elif self._head_moved:
            head_x = round(140 + (self._head_x / 180.0) * 360)
            head_y = round(84 + (1.0 - self._head_y / 180.0) * 52)
        else:
            head_x = 148
            head_y = 84

        # Gantry X rail at toolhead height
        draw.rectangle((96, head_y - 10, 548, head_y + 2), fill="#353B42", outline="#4B535D")
        # Toolhead body & hotend nozzle indicator
        draw.rounded_rectangle(
            (head_x - 22, head_y - 18, head_x + 22, head_y + 22),
            radius=4,
            fill="#1D2024",
            outline="#6B7280",
        )
        nozzle_hot = (status.nozzle_target_c or 0) >= 100 or (status.nozzle_temp_c or 0) >= 60
        nozzle_color = "#E05A00" if nozzle_hot else "#6B7280"
        draw.polygon(
            ((head_x - 6, head_y + 22), (head_x + 6, head_y + 22), (head_x, head_y + 34)),
            fill=nozzle_color,
        )
        # Subtle status LED on toolhead
        led_color = (
            "#00A846" if status.phase == "PRINTING" else "#E05A00" if is_active else "#525860"
        )
        draw.ellipse((head_x - 3, head_y - 6, head_x + 3, head_y), fill=led_color)

        # Quiet technical watermark only (telemetry lives in the single-source UI strip)
        draw.text((16, 14), "A1BENCH  //  SIMULATED FEED", fill="#6E7681")
        draw.text((16, 332), "180 x 180 MM PEI", fill="#57606A")

        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=88)
        return buffer.getvalue()

    def close(self) -> None:
        pass
