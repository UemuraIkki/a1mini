"""Bridge to installed OrcaSlicer and Bambu Studio command-line slicers."""

import json
import os
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from a1mini.models import ThermalProfile


class SlicerNotInstalledError(RuntimeError):
    """No supported slicer executable was found."""


def flatten_profile_json(
    profile_path: str | Path,
    search_dirs: list[str | Path] | tuple[str | Path, ...] = (),
) -> dict:
    """Read a slicer profile, merging inherited profiles from oldest to newest."""
    profile_path = Path(profile_path).resolve()
    roots = (*map(Path, search_dirs), profile_path.parent)
    resolved: dict[Path, dict] = {}
    visiting: set[Path] = set()

    def find(reference: str, current: Path) -> Path:
        filename = Path(reference)
        if not filename.name.endswith(".json"):
            filename = filename.with_name(filename.name + ".json")
        for base in (current, *roots):
            candidate = base / filename
            if candidate.is_file():
                return candidate
        raise FileNotFoundError(f"Cannot resolve slicer profile {reference!r} from {current}")

    def load(path: Path) -> dict:
        path = path.resolve()
        if path in visiting:
            raise ValueError(f"Slicer profile inheritance cycle at {path.name}")
        if path in resolved:
            return resolved[path]
        visiting.add(path)
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError(f"Expected a JSON object in slicer profile {path.name}")
        merged = {}
        inherited = data.pop("inherits", None)
        includes = data.pop("include", [])
        references = [inherited] if isinstance(inherited, str) else (inherited or [])
        if not isinstance(references, list) or not isinstance(includes, list):
            raise ValueError(f"Invalid inheritance or includes in slicer profile {path.name}")
        for reference in [*references, *includes]:
            if not isinstance(reference, str):
                raise ValueError(f"Invalid profile reference in {path.name}")
            merged.update(load(find(reference, path.parent)))
        merged.update(data)
        visiting.remove(path)
        resolved[path] = merged
        return merged

    return load(profile_path)


class SlicerBridge:
    app_binaries = (
        Path("/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer"),
        Path("/Applications/BambuStudio.app/Contents/MacOS/BambuStudio"),
    )

    def __init__(self, slicer_path: str | Path | None = None) -> None:
        self.slicer_path = str(slicer_path) if slicer_path else None

    def discover(self) -> Path:
        configured = self.slicer_path or os.environ.get("A1MINI_SLICER_PATH")
        if configured:
            candidates = [Path(configured).expanduser()]
            if len(candidates[0].parts) == 1 and (found := shutil.which(configured)):
                candidates.insert(0, Path(found))
        else:
            candidates = [*self.app_binaries]
            candidates.extend(Path.home() / path.relative_to("/") for path in self.app_binaries)
            candidates.extend(
                Path(found)
                for name in ("orca-slicer", "OrcaSlicer", "bambu-studio", "BambuStudio")
                if (found := shutil.which(name))
            )
        for path in candidates:
            if path.is_file() and os.access(path, os.X_OK):
                return path.absolute()
        raise SlicerNotInstalledError(
            "Install OrcaSlicer or Bambu Studio, or set A1MINI_SLICER_PATH "
            "to the slicer executable."
        )

    def slice_to_3mf(
        self,
        model_path: str | Path,
        output_path: str | Path,
        *,
        profiles: list[Path] | None = None,
        filament_profiles: list[Path] | None = None,
        search_dirs: list[Path] | None = None,
        material: str = "PLA",
        thermal: ThermalProfile | None = None,
        layer_height_mm: float | None = None,
        timeout_s: float = 300,
    ) -> Path:
        executable = self.discover()
        model = Path(model_path).resolve(strict=True)
        output = Path(output_path).absolute()
        output.parent.mkdir(parents=True, exist_ok=True)
        vendor_profiles = executable.parent.parent / "Resources" / "profiles" / "BBL"
        directories = [
            *(search_dirs or ()),
            *(vendor_profiles / category for category in ("machine", "process", "filament")),
        ]
        if not profiles and vendor_profiles.is_dir():
            profiles = [
                vendor_profiles / "process" / "0.20mm Standard @BBL A1M.json",
                vendor_profiles / "machine" / "Bambu Lab A1 mini 0.4 nozzle.json",
            ]
        if not filament_profiles and vendor_profiles.is_dir():
            filament = vendor_profiles / "filament" / f"Generic {material} @BBL A1M.json"
            if filament.is_file():
                filament_profiles = [filament]
        if not profiles:
            raise ValueError("Pass A1 mini machine and process JSON profiles to the slicer bridge")

        with TemporaryDirectory(prefix=".a1mini-slice-", dir=output.parent) as temporary:
            root = Path(temporary)

            def flatten_all(paths: list[Path], prefix: str) -> str:
                flattened = []
                for index, source in enumerate(paths):
                    target = root / f"{prefix}-{index}.json"
                    data = flatten_profile_json(source, directories)
                    if prefix == "filament" and thermal is not None:
                        data.update(_filament_temperatures(thermal))
                    if data.get("type") == "process" and layer_height_mm is not None:
                        data["layer_height"] = f"{layer_height_mm:g}"
                    target.write_text(json.dumps(data), encoding="utf-8")
                    flattened.append(str(target))
                return ";".join(flattened)

            command = [
                str(executable),
                str(model),
                "--load-settings",
                flatten_all(profiles, "profile"),
            ]
            sliced = root / output.name
            command.extend(["--slice", "0", "--export-3mf", str(sliced)])
            if filament_profiles:
                command.extend(["--load-filaments", flatten_all(filament_profiles, "filament")])
            try:
                result = subprocess.run(
                    command, capture_output=True, timeout=timeout_s, check=False
                )
            except subprocess.TimeoutExpired:
                raise RuntimeError(f"Slicer exceeded the {timeout_s:g} second timeout") from None
            if result.returncode:
                raise RuntimeError(f"Slicer exited with status {result.returncode}")
            if not sliced.is_file():
                raise RuntimeError("Slicer completed without exporting the requested 3MF")
            sliced.replace(output)
        return output


def _filament_temperatures(thermal: ThermalProfile) -> dict[str, list[str]]:
    values = {
        "nozzle_temperature_initial_layer": [f"{thermal.nozzle_initial_layer_c:g}"],
        "nozzle_temperature": [f"{thermal.nozzle_c:g}"],
    }
    for plate in ("textured_plate", "hot_plate", "cool_plate", "eng_plate", "supertack_plate"):
        values[f"{plate}_temp_initial_layer"] = [f"{thermal.bed_initial_layer_c:g}"]
        values[f"{plate}_temp"] = [f"{thermal.bed_c:g}"]
    return values
