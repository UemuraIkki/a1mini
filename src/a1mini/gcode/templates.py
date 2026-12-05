"""Stock-derived A1 mini startup and shutdown sequences."""

from math import floor

from a1mini.config import AMS_ENABLED_DEFAULT, BUILD_VOLUME_Z
from a1mini.models import CalibrationConfig, ThermalProfile

STOCK_START_BEGIN = ";=== A1MINI_STOCK_START_BEGIN ==="
STOCK_START_END = ";=== A1MINI_STOCK_START_END ==="
STOCK_END_BEGIN = ";=== A1MINI_STOCK_END_BEGIN ==="
STOCK_END_END = ";=== A1MINI_STOCK_END_END ==="
STOCK_MARKERS = frozenset({STOCK_START_BEGIN, STOCK_START_END, STOCK_END_BEGIN, STOCK_END_END})


def generate_start_gcode(
    calibration: CalibrationConfig,
    thermal: ThermalProfile,
    *,
    xyz_absolute: bool = True,
    extruder_absolute: bool = False,
    ams_enabled: bool = AMS_ENABLED_DEFAULT,
    template: str | None = None,
) -> list[str]:
    xyz_mode = "G90" if xyz_absolute else "G91"
    extrusion_mode = "M82" if extruder_absolute else "M83"
    values = {
        **thermal.model_dump(),
        "z_offset": calibration.effective_z_offset_mm,
        "z_offset_mm": calibration.effective_z_offset_mm,
        "plate_type": calibration.plate_type,
        "coordinate_mode": xyz_mode,
        "extrusion_mode": extrusion_mode,
    }
    if template is not None:
        commands = template.format_map(values).splitlines()
    else:
        nozzle = thermal.nozzle_initial_layer_c
        bed = thermal.bed_initial_layer_c
        commands = [
            "G90",
            "M83",
            "M220 S100",
            "M221 S100",
            "G29.1 Z0.0",
            "M104 S140",
            f"M140 S{bed:g}",
            "G28",
        ]
        if calibration.vibration_calibration and not calibration.fast_start:
            commands.extend(
                [
                    "G1 Z5 F1200",
                    "G1 X90 Y5 F9000",
                    "M400",
                    "M970.3 Q1 A7 K0 O2",
                    "M974 Q1 S2 P0",
                ]
            )
        if calibration.input_shaping_active:
            commands.append("M975 S1")
        if calibration.nozzle_wipe:
            commands.extend(_wipe_nozzle())
        commands.append(f"M190 S{bed:g}")
        if calibration.bed_leveling:
            commands.extend(["G29", "M400"])
        commands.append(f"G29.1 Z{calibration.effective_z_offset_mm:+.3f}")
        commands.append(f"M109 S{nozzle:g}")
        if not ams_enabled:
            commands.append("T1000")
        if calibration.flow_dynamics_calibration:
            speed = thermal.flow_calibration_speed
            commands.extend(
                [
                    "G1 Z10 F1200",
                    "G1 X0 Y0 F9000",
                    "M211 S",
                    "M211 X0 Y0 Z0",
                    "G1 X-13.5 F3000",
                    f"G1 E10 F{speed * 60:g}",
                    f"M983 F{speed:g} A0.3 H0.4",
                    "M400 S7",
                    "G1 X0 F9000",
                    "G1 X-13.5 F3000",
                    f"M984 A0.1 E1 S1 F{speed:g} H0.4",
                    "M400 S7",
                    "G1 X0 F9000",
                    "M211 R",
                ]
            )
        commands.extend(
            [
                "G1 Z5 F1200",
                "G1 X20 Y3 F9000",
                "G1 Z0.30 F600",
                "G1 X65 E5 F1200",
                "G1 Z5 F1200",
            ]
        )
        if xyz_absolute:
            commands.append("G1 X10 Y10 F9000")
        else:
            # Relative input is interpreted from the machine origin throughout the build.
            commands.extend(["G1 X0 Y0 F9000", "G1 Z0 F600"])
        commands.append(f"M109 S{nozzle:g}")
    return [
        STOCK_START_BEGIN,
        *commands,
        "G92 E0",
        xyz_mode,
        extrusion_mode,
        STOCK_START_END,
    ]


def _wipe_nozzle() -> list[str]:
    # Rear brush coordinates from the A1 mini machine profile. Restore soft stops
    # before leaving the brush and home again before probing or printing.
    return [
        "M109 S170",
        "M104 S140",
        "G1 Z5 F1200",
        "G1 X25 Y175 F9000",
        "M211 S",
        "M211 X0 Y0 Z0",
        "G1 Z0.2 F600",
        "G1 Y185 F2400",
        "G1 X5 F2400",
        "G1 X25 F2400",
        "G1 X5 F2400",
        "G1 Z5 F1200",
        "G1 Y175 F2400",
        "M211 R",
        "G28",
    ]


def generate_end_gcode(
    final_z: float,
    *,
    template: str | None = None,
    z_offset_mm: float = 0,
    xy_origin_reset: tuple[float, float] | None = None,
) -> list[str]:
    ceiling = BUILD_VOLUME_Z - max(0.0, z_offset_mm)
    lift = floor(min(10.0, max(0.0, ceiling - final_z)) * 1000 + 1e-9) / 1000
    if template is None:
        commands = ["M83", "G1 E-0.8 F1200", "G91"]
        if lift > 0:
            commands.append(f"G1 Z{lift:.3f} F600")
        commands.append("G90")
        if xy_origin_reset is not None:
            x, y = xy_origin_reset
            commands.append(f"G92 X{x:.6f} Y{y:.6f}")
        commands.extend(["G1 X0 Y175 F9000", "M104 S0", "M140 S0", "M106 P1 S0", "M84"])
    else:
        commands = template.format(final_z=final_z, z_lift=lift, z_lift_mm=lift).splitlines()
    return [STOCK_END_BEGIN, *commands, STOCK_END_END]
