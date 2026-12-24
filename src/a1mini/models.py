"""Typed inputs, analysis, and persisted job artifacts."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, ClassVar, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from .config import AMS_ENABLED_DEFAULT, MAX_BED_TEMP_C, MAX_NOZZLE_TEMP_C, Mode

PlateType = Literal["textured_pei", "smooth_pei", "cool_plate"]
NozzleTemp = Annotated[float, Field(ge=0, le=MAX_NOZZLE_TEMP_C)]
BedTemp = Annotated[float, Field(ge=0, le=MAX_BED_TEMP_C)]


class Model(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, extra="forbid")


class CalibrationConfig(Model):
    plate_offsets: ClassVar[dict[PlateType, float]] = {
        "textured_pei": -0.02,
        "smooth_pei": 0.0,
        "cool_plate": 0.0,
    }

    vibration_calibration: bool = True
    input_shaping_active: bool = True
    bed_leveling: bool = True
    flow_dynamics_calibration: bool = False
    nozzle_wipe: bool = True
    fast_start: bool = False
    plate_type: PlateType = "textured_pei"
    z_offset_mm: float | None = Field(default=None, ge=-1, le=1)

    @property
    def effective_z_offset_mm(self) -> float:
        if self.z_offset_mm is not None:
            return self.z_offset_mm
        return self.plate_offsets[self.plate_type]


class ThermalProfile(Model):
    nozzle_initial_layer_c: NozzleTemp = 220
    nozzle_c: NozzleTemp = 220
    bed_initial_layer_c: BedTemp = 60
    bed_c: BedTemp = 60
    flow_calibration_speed: float = Field(default=3.0, gt=0, le=20)


class FilamentSpec(Model):
    material: str = Field(default="PLA", min_length=1)
    color: str = Field(default="#FFFFFF", pattern=r"^#[0-9A-Fa-f]{6}$")
    diameter_mm: float = Field(default=1.75, gt=0)
    density_g_cm3: float = Field(default=1.24, gt=0)


class ProcessorStep(Model):
    name: str
    enabled: bool = True
    params: dict[str, JsonValue] = Field(default_factory=dict)


class Preset(Model):
    id: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]*$")
    name: str
    description: str = ""
    calibration: CalibrationConfig = Field(default_factory=CalibrationConfig)
    thermal: ThermalProfile = Field(default_factory=ThermalProfile)
    filament: FilamentSpec = Field(default_factory=FilamentSpec)
    processors: list[ProcessorStep] = Field(default_factory=list)
    layer_height_mm: float = Field(default=0.2, gt=0)
    allow_nonplanar: bool = True
    ams_enabled: bool = AMS_ENABLED_DEFAULT
    ams_mapping: list[int] | None = None
    start_template: str | None = None
    end_template: str | None = None


class StockSettings(Model):
    """Settings sufficient to reconstruct the built-in wrapper of a portable archive."""

    calibration: CalibrationConfig
    thermal: ThermalProfile
    filament: FilamentSpec
    allow_nonplanar: bool
    ams_enabled: bool

    @classmethod
    def from_preset(cls, preset: Preset, ams_enabled: bool) -> Self | None:
        if preset.start_template is not None or preset.end_template is not None:
            return None
        return cls(
            calibration=preset.calibration,
            thermal=preset.thermal,
            filament=preset.filament,
            allow_nonplanar=preset.allow_nonplanar,
            ams_enabled=ams_enabled,
        )

    def to_preset(self) -> Preset:
        return Preset(id="archive", name="Archive settings", **self.model_dump())


class ValidationIssue(Model):
    severity: Literal["error", "warning"]
    code: str
    message: str
    line_number: int | None = None


class ValidationReport(Model):
    is_valid: bool = True
    errors: list[ValidationIssue] = Field(default_factory=list)
    warnings: list[ValidationIssue] = Field(default_factory=list)


class BoundingBox(Model):
    x_min: float
    y_min: float
    z_min: float
    x_max: float
    y_max: float
    z_max: float


class GCodeAnalysis(Model):
    bounding_box: BoundingBox | None = None
    total_extruded_mm: float = 0
    estimated_weight_g: float = 0
    estimated_print_time_s: float = 0
    max_nozzle_temp_c: float = 0
    max_bed_temp_c: float = 0
    nonplanar_segment_count: int = 0
    max_slope_degrees: float = 0
    extruding_move_count: int = 0
    layer_count: int = 0


class ToolpathSegment(Model):
    x1: float
    y1: float
    z1: float
    x2: float
    y2: float
    z2: float
    extruding: bool
    temp: float
    feedrate: float
    nonplanar: bool
    feature_type: str | None = None


class ToolpathLayer(Model):
    index: int
    z: float
    segments: list[ToolpathSegment] = Field(default_factory=list)


class BuildJobRequest(Model):
    raw_gcode: str | list[str] | None = None
    direct_gcode: str | list[str] | None = None
    gcode_3mf: Path | None = None
    model_stl: Path | None = None
    plate: int = Field(default=1, ge=1)
    preset_id: str = "pla_balanced_stock"
    overrides: dict[str, JsonValue] = Field(default_factory=dict)
    slicer_profiles: list[Path] = Field(default_factory=list)
    slicer_filament_profiles: list[Path] = Field(default_factory=list)
    slicer_search_dirs: list[Path] = Field(default_factory=list)
    sample_max_points: int = Field(default=40000, ge=0)
    ams_mapping: list[int] | None = None

    @model_validator(mode="after")
    def has_one_source(self) -> Self:
        sources = (self.raw_gcode, self.direct_gcode, self.gcode_3mf, self.model_stl)
        if sum(source is not None for source in sources) != 1:
            raise ValueError("Provide exactly one G-code or STL source")
        return self


class BuildJobResult(Model):
    job_id: str
    preset_id: str
    output_dir: Path
    archive_path: Path | None
    gcode_path: Path
    report_path: Path
    toolpath_path: Path
    preview_path: Path
    report: ValidationReport
    analysis: GCodeAnalysis
    ams_mapping: list[int] | None = None
    effective_preset: Preset | None = None
    stock_ams_enabled: bool = False


Phase = Literal[
    "UNKNOWN",
    "IDLE",
    "PREHEATING",
    "VIBRATION_CALIBRATION",
    "BED_LEVELING",
    "FLOW_CALIBRATION",
    "PRINTING",
    "PAUSED",
    "FINISH",
    "CANCELLED",
    "FAILED",
]
SpeedLevel = Annotated[int, Field(strict=True, ge=1, le=4)]
SpeedLabel = Literal["silent", "standard", "sport", "ludicrous"]
SPEED_LABELS: dict[int, SpeedLabel] = {1: "silent", 2: "standard", 3: "sport", 4: "ludicrous"}


class PrinterStatus(Model):
    mode: Mode = "mock"
    phase: Phase = "UNKNOWN"
    stage: int | str | None = None
    connected: bool = False
    state: str = "unknown"
    progress_percent: float | None = Field(default=None, ge=0, le=100)
    nozzle_temp_c: float | None = None
    bed_temp_c: float | None = None
    filename: str | None = None
    remaining_time_s: int | None = Field(default=None, ge=0)
    ams_enabled: bool = AMS_ENABLED_DEFAULT
    nozzle_target_c: float | None = None
    bed_target_c: float | None = None
    layer_num: int | None = Field(default=None, ge=0)
    total_layer_num: int | None = Field(default=None, ge=0)
    speed_level: SpeedLevel | None = None
    speed_label: SpeedLabel | None = None
    fan_part_percent: float | None = Field(default=None, ge=0, le=100)
    nozzle_diameter_mm: float | None = None
    nozzle_type: str | None = None
    external_spool: dict[str, JsonValue] | None = None
    firmware_version: str | None = None
    wifi_signal: str | None = None
    chamber_light: bool | None = None
    hms_errors: list[dict] = Field(default_factory=list)
    sd_present: bool = False
    subtask_name: str | None = None
    updated_at: datetime | None = None
    raw_print_keys: list[str] = Field(default_factory=list)


class ConnectionDiagnostics(Model):
    mode: Mode = "mock"
    host: str = ""
    serial: str = ""
    host_reachable: bool | None = None
    mqtt_connected: bool = False
    ftps_connected: bool = False
    message: str = ""
    mqtt_detail: str = ""
    ftps_detail: str = ""
    camera_connected: bool = False
    camera_detail: str = ""
    camera_frame_bytes: int | None = Field(default=None, ge=0)
    local_ips: list[str] = Field(default_factory=list)
    troubleshooting: list[str] = Field(default_factory=list)


class SDFileEntry(Model):
    name: str
    path: str
    size_bytes: int = Field(default=0, ge=0)
    is_directory: bool = False


CameraKind = Literal["printer", "usb"]
CameraRecommendedMode = Literal["poll", "stream"]


class CameraSource(Model):
    id: str
    label: str
    kind: CameraKind
    available: bool = True
    device: str | None = None
    detail: str = ""
    recommended_mode: CameraRecommendedMode = "poll"
    fps: int | None = Field(default=None, ge=1, le=60)
    rotation: int = 0


class CameraListResponse(Model):
    default_camera_id: str
    cameras: list[CameraSource]
