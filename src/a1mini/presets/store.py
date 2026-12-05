"""Load shipped presets and persist custom presets as JSON."""

import re
from importlib.resources import files
from pathlib import Path
from tempfile import NamedTemporaryFile

from a1mini.models import Preset

ID = re.compile(r"[a-z0-9][a-z0-9_-]*")


class PresetStore:
    def __init__(self, data_dir: str | Path = "./data") -> None:
        self.directory = Path(data_dir) / "presets"
        self.builtins = files("a1mini.presets").joinpath("builtins")

    def get(self, preset_id: str) -> Preset:
        if not ID.fullmatch(preset_id):
            raise ValueError("Invalid preset ID")
        name = f"{preset_id}.json"
        path = self.builtins.joinpath(name)
        if not path.is_file():
            path = self.directory / name
        if not path.is_file():
            raise ValueError(f"Unknown preset: {preset_id}")
        preset = Preset.model_validate_json(path.read_text(encoding="utf-8"))
        if preset.id != preset_id:
            raise ValueError(f"Preset ID does not match filename {name}")
        return preset

    def list(self) -> list[Preset]:
        shipped = {
            path.name[:-5] for path in self.builtins.iterdir() if path.name.endswith(".json")
        }
        custom = {path.stem for path in self.directory.glob("*.json") if ID.fullmatch(path.stem)}
        return [self.get(preset_id) for preset_id in sorted(shipped | custom)]

    def save(self, preset: Preset) -> Path:
        preset = Preset.model_validate(preset.model_dump())
        name = f"{preset.id}.json"
        if self.builtins.joinpath(name).is_file():
            raise ValueError(f"Cannot replace built-in preset: {preset.id}")
        self.directory.mkdir(parents=True, exist_ok=True)
        path = self.directory / name
        with NamedTemporaryFile(
            dir=self.directory, delete=False, mode="w", encoding="utf-8"
        ) as tmp:
            temporary = Path(tmp.name)
            tmp.write(preset.model_dump_json(indent=2) + "\n")
        try:
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
        return path

    def delete(self, preset_id: str) -> None:
        if not ID.fullmatch(preset_id):
            raise ValueError("Invalid preset ID")
        name = f"{preset_id}.json"
        if self.builtins.joinpath(name).is_file():
            raise ValueError(f"Cannot delete built-in preset: {preset_id}")
        (self.directory / name).unlink()
