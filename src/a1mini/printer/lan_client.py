"""LAN printer adapter for the three Bambu services."""

from collections.abc import Sequence
from pathlib import Path
from threading import Lock

from a1mini.config import Settings
from a1mini.models import CalibrationConfig, ConnectionDiagnostics, PrinterStatus, SDFileEntry

from .base import PrinterClient, temperature_commands
from .camera_client import BambuCameraClient
from .discovery import diagnose_connection
from .ftps_client import BambuFtpsClient
from .mqtt_client import BambuMqttClient


class LanPrinterClient(PrinterClient):
    def __init__(self, settings: Settings):
        self._settings = settings
        code = settings.access_code.get_secret_value()
        self._mqtt = (
            BambuMqttClient(settings.host, settings.serial, code)
            if settings.host and settings.serial and code
            else None
        )
        self._ftps = BambuFtpsClient(settings.host, code)
        self._camera = BambuCameraClient(settings.host, code)
        self._camera_lock = Lock()

    def _configured_mqtt(self) -> BambuMqttClient:
        if self._mqtt is None:
            raise ConnectionError("Configure the printer host, serial and LAN access code")
        return self._mqtt

    def get_status(self) -> PrinterStatus:
        if self._mqtt is None:
            return PrinterStatus(mode="lan", ams_enabled=self._settings.ams_enabled)
        return self._mqtt.get_status()

    def set_chamber_light(self, on: bool) -> None:
        self._configured_mqtt().set_chamber_light(on)

    def test_connection(self) -> ConnectionDiagnostics:
        return diagnose_connection(
            self._settings.host,
            self._settings.serial,
            self._settings.access_code.get_secret_value(),
            mqtt_client=self._mqtt,
        )

    def capture_camera(self) -> bytes:
        self._configured_mqtt()
        with self._camera_lock:
            return self._camera.capture_frame()

    def list_files(self, path: str = "/") -> list[SDFileEntry]:
        self._configured_mqtt()
        return self._ftps.list_files(path)

    def upload_file(self, local_path: Path, remote_name: str) -> None:
        self._configured_mqtt()
        self._ftps.upload_file(local_path, remote_name)

    def download_file(self, remote_path: str, local_path: Path) -> None:
        self._configured_mqtt()
        self._ftps.download_file(remote_path, local_path)

    def delete_file(self, remote_path: str) -> None:
        self._configured_mqtt()
        self._ftps.delete_file(remote_path)

    def start_print(
        self,
        remote_filename: str,
        calibration: CalibrationConfig,
        use_ams: bool = False,
        timelapse: bool = False,
        plate: int = 1,
    ) -> None:
        self._configured_mqtt().start_project_file(
            remote_filename, calibration, use_ams, timelapse, plate
        )

    def pause(self) -> None:
        self._configured_mqtt().pause()

    def resume(self) -> None:
        self._configured_mqtt().resume()

    def stop(self) -> None:
        self._configured_mqtt().stop()

    def set_temperatures(self, nozzle_c: float | None = None, bed_c: float | None = None) -> None:
        for line in temperature_commands(nozzle_c, bed_c):
            self.send_gcode_line(line)

    def set_speed_level(self, level: int) -> None:
        self._configured_mqtt().set_speed_level(level)

    def send_gcode_line(self, line: str) -> None:
        self._configured_mqtt().send_gcode_line(line)

    def send_gcode_lines(self, lines: Sequence[str]) -> None:
        self._configured_mqtt().send_gcode_lines(lines)

    def close(self) -> None:
        if self._mqtt is not None:
            self._mqtt.close()
