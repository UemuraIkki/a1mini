"""G-code processors and trusted local plugin discovery."""

import inspect
import sys
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from hashlib import sha256
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from typing import ClassVar

from pydantic import JsonValue


@dataclass(slots=True)
class ProcessorContext:
    params: dict[str, JsonValue] = field(default_factory=dict)
    layer_height_mm: float = 0.2


class GCodeProcessor(ABC):
    name: ClassVar[str]
    label: ClassVar[str] = ""
    description: ClassVar[str] = ""
    param_schema: ClassVar[dict] = {}

    @abstractmethod
    def process(self, lines: list[str], ctx: ProcessorContext) -> list[str]:
        """Return the updated G-code lines."""


class ProcessorRegistry:
    def __init__(self) -> None:
        from .brick_layers import BrickLayersProcessor
        from .direct_gcode import DirectGCodeProcessor
        from .flow_pressure import FlowPressureProcessor
        from .motion_limits import MotionLimitsProcessor
        from .overhang_tuning import OverhangTuningProcessor
        from .raft_base import RaftBaseProcessor
        from .thermal_gradient import ThermalGradientProcessor

        self._processors: dict[str, GCodeProcessor] = {}
        for processor in (
            BrickLayersProcessor,
            DirectGCodeProcessor,
            FlowPressureProcessor,
            MotionLimitsProcessor,
            OverhangTuningProcessor,
            RaftBaseProcessor,
            ThermalGradientProcessor,
        ):
            self.register(processor())

    def register(self, processor: GCodeProcessor) -> None:
        if not getattr(processor, "name", None):
            raise ValueError("A processor must declare a name")
        if processor.name in self._processors:
            raise ValueError(f"Duplicate G-code processor: {processor.name}")
        self._processors[processor.name] = processor

    def get(self, name: str) -> GCodeProcessor:
        try:
            return self._processors[name]
        except KeyError:
            raise ValueError(f"Unknown G-code processor: {name}") from None

    def list(self) -> list[GCodeProcessor]:
        return list(self._processors.values())

    def load_plugins(self, directory: Path = Path("data/user_processors")) -> None:
        """Load concrete processor subclasses defined in trusted local .py files."""
        for path in sorted(directory.glob("*.py")):
            if path.name.startswith("_"):
                continue
            key = sha256(str(path.resolve()).encode()).hexdigest()[:16]
            module_name = f"_a1mini_user_processor_{key}"
            spec = spec_from_file_location(module_name, path)
            if spec is None or spec.loader is None:
                raise ValueError(f"Cannot import processor plugin {path.name}")
            module = module_from_spec(spec)
            sys.modules[module_name] = module
            try:
                spec.loader.exec_module(module)
                processors = [
                    value()
                    for value in vars(module).values()
                    if inspect.isclass(value)
                    and issubclass(value, GCodeProcessor)
                    and value.__module__ == module_name
                    and not inspect.isabstract(value)
                ]
                names = [processor.name for processor in processors]
                if len(names) != len(set(names)) or set(names) & self._processors.keys():
                    raise ValueError("Plugin declares duplicate processor names")
                for processor in processors:
                    self.register(processor)
            except Exception as exc:
                sys.modules.pop(module_name, None)
                raise ValueError(f"Could not load processor plugin {path.name}: {exc}") from exc
