"""Printer limits and local settings."""

import json
import re
from collections.abc import Mapping
from io import StringIO
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Annotated, ClassVar, Literal, Self

from dotenv.parser import parse_stream
from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    PrivateAttr,
    SecretStr,
    ValidationError,
    field_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

from a1mini.printer.webcam import (
    parse_resolution,
    validate_webcam_device,
    validate_webcam_rotation,
)

BUILD_VOLUME_X = 180.0
BUILD_VOLUME_Y = 180.0
BUILD_VOLUME_Z = 180.0
MAX_NOZZLE_TEMP_C = 300.0
MAX_BED_TEMP_C = 80.0
AMS_ENABLED_DEFAULT = False


def _canonical_mode(value: object) -> object:
    return "lan" if value == "live" else value


Mode = Annotated[Literal["mock", "lan"], BeforeValidator(_canonical_mode)]


def _atomic_write(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=path.parent, delete=False, mode="w", encoding="utf-8") as temp:
        staged = Path(temp.name)
        try:
            temp.write(content)
            temp.close()
            staged.chmod(0o600)
            staged.replace(path)
        finally:
            staged.unlink(missing_ok=True)


def _dotenv_with_access_code(path: Path, secret: str) -> str:
    if path.is_symlink():
        raise ValueError("The access code file must be a regular .env file")
    try:
        existing = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        existing = ""
    kept = "".join(
        binding.original.string
        for binding in parse_stream(StringIO(existing))
        if binding.key != "A1MINI_ACCESS_CODE"
    )
    if kept and not kept.endswith("\n"):
        kept += "\n"
    return kept + f"A1MINI_ACCESS_CODE='{secret}'\n"


class PublicSettings(BaseModel):
    mode: Mode
    host: str
    serial: str
    access_code: str
    has_access_code: bool
    output_dir: Path
    data_dir: Path
    slicer_path: str
    ams_enabled: bool
    webcam_device: str
    webcam_resolution: str
    webcam_fps: int
    webcam_rotation: int

    @field_validator("webcam_device")
    @classmethod
    def _check_webcam_device(cls, value: str) -> str:
        return validate_webcam_device(value)

    @field_validator("webcam_resolution")
    @classmethod
    def _check_webcam_resolution(cls, value: str) -> str:
        width, height = parse_resolution(value)
        return f"{width}x{height}"

    @field_validator("webcam_rotation")
    @classmethod
    def _check_webcam_rotation(cls, value: int) -> int:
        return validate_webcam_rotation(value)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="A1MINI_",
        env_file=".env",
        extra="ignore",
        hide_input_in_errors=True,
    )
    persisted_fields: ClassVar[frozenset[str]] = frozenset(
        {
            "mode",
            "host",
            "serial",
            "output_dir",
            "slicer_path",
            "ams_enabled",
            "webcam_device",
            "webcam_resolution",
            "webcam_fps",
            "webcam_rotation",
        }
    )

    mode: Mode = "mock"
    host: str = ""
    serial: str = ""
    access_code: SecretStr = Field(default=SecretStr(""), exclude=True)
    output_dir: Path = Path("./output")
    data_dir: Path = Path("./data")
    slicer_path: str = ""
    ams_enabled: bool = AMS_ENABLED_DEFAULT
    webcam_device: str = ""
    webcam_resolution: str = "1280x720"
    webcam_fps: int = Field(default=15, ge=1, le=30)
    webcam_rotation: int = 0

    @field_validator("webcam_device")
    @classmethod
    def _check_webcam_device(cls, value: str) -> str:
        return validate_webcam_device(value)

    @field_validator("webcam_resolution")
    @classmethod
    def _check_webcam_resolution(cls, value: str) -> str:
        width, height = parse_resolution(value)
        return f"{width}x{height}"

    @field_validator("webcam_rotation")
    @classmethod
    def _check_webcam_rotation(cls, value: int) -> int:
        return validate_webcam_rotation(value)

    _dotenv_path: Path = PrivateAttr(default_factory=lambda: Path(".env").absolute())

    def __init__(self, **values):
        super().__init__(**values)
        if isinstance(env_file := values.get("_env_file"), (str, Path)):
            self._dotenv_path = Path(env_file).absolute()
        path = self.data_dir / "settings.json"
        try:
            stored = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            raise ValueError(f"Could not read settings from {path}") from None
        if not isinstance(stored, dict):
            raise ValueError(f"Expected a JSON object in {path}")
        # Explicit constructor values take priority, including a forced mock mode.
        keys = (self.persisted_fields & stored.keys()) - values.keys()
        overlay = {key: stored[key] for key in keys}
        try:
            checked = PublicSettings.model_validate(
                {**self.model_dump(), "access_code": "", "has_access_code": False, **overlay}
            )
        except ValidationError:
            raise ValueError(f"Invalid persisted setting in {path}") from None
        for key in overlay:
            setattr(self, key, getattr(checked, key))

    def to_public(self) -> PublicSettings:
        secret = self.access_code.get_secret_value()
        return PublicSettings(
            **self.model_dump(),
            access_code=("****" + secret[-4:] if len(secret) > 4 else "****") if secret else "",
            has_access_code=bool(secret),
        )

    def save_settings(self, updates: Mapping[str, object]) -> Self:
        """Persist explicit changes and return the effective settings."""
        if updates.keys() - self.persisted_fields - {"access_code"}:
            raise ValueError("Unknown or read-only setting")
        if not updates:
            return self
        values = {**self.model_dump(), "access_code": self.access_code, **updates}
        try:
            updated = type(self)(_env_file=None, **values)
        except ValidationError:
            raise ValueError("Invalid settings update") from None
        updated._dotenv_path = self._dotenv_path
        dotenv = None
        if "access_code" in updates:
            secret = updated.access_code.get_secret_value()
            if not re.fullmatch(r"[A-Za-z0-9_-]{0,32}", secret):
                raise ValueError("Access code must be at most 32 letters, digits, '_' or '-'")
            dotenv = _dotenv_with_access_code(self._dotenv_path, secret)

        store = self.data_dir / "settings.json"
        save_public = bool(updates.keys() & self.persisted_fields)
        previous = None
        if save_public:
            if dotenv is not None and store.exists():
                previous = store.read_text(encoding="utf-8")
            data = updated.model_dump(mode="json", include=self.persisted_fields)
            _atomic_write(store, json.dumps(data, indent=2) + "\n")
        if dotenv is not None:
            try:
                _atomic_write(self._dotenv_path, dotenv)
            except OSError:
                if save_public:
                    if previous is None:
                        store.unlink(missing_ok=True)
                    else:
                        _atomic_write(store, previous)
                raise
        return updated
