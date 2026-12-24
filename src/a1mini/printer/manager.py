"""Process-wide printer ownership and runtime client replacement."""

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from threading import Lock, RLock

from a1mini.config import Mode, Settings
from a1mini.models import (
    CameraListResponse,
    CameraSource,
    ConnectionDiagnostics,
    PrinterStatus,
)

from .base import PrinterClient
from .discovery import diagnose_connection
from .lan_client import LanPrinterClient
from .mock_client import MockPrinterClient
from .trace_runner import MotionTraceRunner
from .webcam import WebcamManager


class PrinterManager:
    _shared: "PrinterManager | None" = None
    _shared_lock = Lock()

    def __init__(self, settings: Settings):
        self._lock = RLock()
        self._settings = settings
        self._active: PrinterClient | None = None
        self._users: dict[PrinterClient, int] = {}
        self._closed = False
        self.print_lock = Lock()
        self.command_lock = Lock()
        self.stop_generation = 0
        self.trace_runner = MotionTraceRunner()
        self.webcam = WebcamManager()

    @classmethod
    def shared(cls) -> "PrinterManager":
        with cls._shared_lock:
            if cls._shared is None or cls._shared._closed:
                cls._shared = cls(Settings())
            return cls._shared

    @property
    def settings(self) -> Settings:
        with self._lock:
            return self._settings

    @contextmanager
    def session(self) -> Iterator[tuple[Settings, PrinterClient]]:
        with self._lock:
            if self._closed:
                raise ConnectionError("Printer manager has shut down")
            if self._active is None:
                factory = MockPrinterClient if self._settings.mode == "mock" else LanPrinterClient
                self._active = factory(self._settings)
            client = self._active
            settings = self._settings
            self._users[client] = self._users.get(client, 0) + 1
        try:
            yield settings, client
        finally:
            with self._lock:
                self._users[client] -= 1
                if self._users[client] == 0:
                    del self._users[client]
                    if client is not self._active:
                        client.close()

    def _retire_active(self) -> None:
        client, self._active = self._active, None
        if client is not None and client not in self._users:
            client.close()

    def _replace_settings(self, settings: Settings) -> Settings:
        current, self._settings = self._settings, settings
        keys = ("mode", "host", "serial", "access_code", "ams_enabled", "data_dir")
        if any(getattr(current, key) != getattr(settings, key) for key in keys):
            self._retire_active()
        webcam_keys = ("webcam_device", "webcam_resolution", "webcam_fps", "webcam_rotation")
        if any(getattr(current, key) != getattr(settings, key) for key in webcam_keys):
            self.webcam.reset()
        return settings

    def reload(self, settings: Settings) -> Settings:
        """Use a fresh settings snapshot without persisting it."""
        with self.print_lock, self.command_lock, self._lock:
            if self._closed:
                raise ConnectionError("Printer manager has shut down")
            return self._replace_settings(settings)

    def save_settings(self, updates: Mapping[str, object]) -> Settings:
        with self.print_lock, self.command_lock, self._lock:
            if self._closed:
                raise ConnectionError("Printer manager has shut down")
            return self._replace_settings(self._settings.save_settings(updates))

    def test_connection(
        self,
        mode: Mode | None = None,
        *,
        host: str | None = None,
        serial: str | None = None,
        access_code: str | None = None,
    ) -> ConnectionDiagnostics:
        settings = self.settings
        if mode == "mock" and settings.mode != "mock":
            return MockPrinterClient(settings).test_connection()
        with self.session() as (settings, client):
            selected = mode or settings.mode
            if selected == "mock":
                return (
                    client if settings.mode == "mock" else MockPrinterClient(settings)
                ).test_connection()
            chosen_host = settings.host if host is None else host
            chosen_serial = settings.serial if serial is None else serial
            stored_code = settings.access_code.get_secret_value()
            # Stored credentials belong to the configured address.
            code = access_code
            if code is None:
                code = stored_code if chosen_host == settings.host else ""
            if settings.mode == "lan" and (chosen_host, chosen_serial, code) == (
                settings.host,
                settings.serial,
                stored_code,
            ):
                return client.test_connection()
            return diagnose_connection(chosen_host, chosen_serial, code)

    def list_cameras(self) -> CameraListResponse:
        settings = self.settings
        usb_devices = self.webcam.discover(settings.webcam_device)
        rotation_suffix = f" · {settings.webcam_rotation}°" if settings.webcam_rotation else ""
        usb_sources = [
            CameraSource(
                id=device.id,
                label=device.label,
                kind="usb",
                available=device.available,
                device=device.device,
                detail=(
                    f"{settings.webcam_resolution.replace('x', '×')} · "
                    f"{settings.webcam_fps} fps{rotation_suffix}"
                    if device.available
                    else device.detail
                ),
                recommended_mode="stream",
                fps=settings.webcam_fps,
                rotation=settings.webcam_rotation,
            )
            for device in usb_devices
        ]
        printer_source = CameraSource(
            id="printer",
            label="A1 mini Built-in",
            kind="printer",
            available=True,
            detail="Mock simulator" if settings.mode == "mock" else "LAN port 6000",
            recommended_mode="poll",
            fps=1,
        )
        first_available_usb = next((item.id for item in usb_sources if item.available), None)
        if first_available_usb is not None:
            return CameraListResponse(
                default_camera_id=first_available_usb,
                cameras=[*usb_sources, printer_source],
            )
        return CameraListResponse(
            default_camera_id="printer",
            cameras=[printer_source, *usb_sources],
        )

    def capture_camera(self, source: str | None = None) -> bytes:
        if source in (None, "printer"):
            with self.session() as (_, client):
                return client.capture_camera()
        settings = self.settings
        return self.webcam.capture_frame(
            configured_device=settings.webcam_device,
            resolution=settings.webcam_resolution,
            fps=settings.webcam_fps,
            source=source,
            rotation=settings.webcam_rotation,
        )

    def control(self, action: str, *args) -> PrinterStatus:
        with self.command_lock, self.session() as (_, client):
            if action == "stop":
                self.stop_generation += 1
            getattr(client, action)(*args)
            return client.get_status()

    def close(self) -> None:
        self.trace_runner.stop()
        self.webcam.close()
        with self._lock:
            self._closed = True
            self._retire_active()
