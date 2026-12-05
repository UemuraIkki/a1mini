import pytest

from a1mini.gcode.parser import parse_gcode
from a1mini.gcode.processors import ProcessorContext, ProcessorRegistry
from a1mini.gcode.processors.brick_layers import BrickLayersProcessor
from a1mini.gcode.processors.direct_gcode import (
    DirectGCodeProcessor,
    detect_body_modes,
    generate_fullcontrol_wave_vase,
    generate_temp_tower_sample,
)
from a1mini.gcode.processors.flow_pressure import FlowPressureProcessor
from a1mini.gcode.processors.overhang_tuning import OverhangTuningProcessor
from a1mini.gcode.processors.thermal_gradient import ThermalGradientProcessor
from a1mini.gcode.validator import validate_gcode


def test_brick_shifts_alternating_walls_and_preserves_first_and_last_layers():
    lines = ["G90", "M83", "G1 X30 Y30"]
    for z in (0.2, 0.4, 0.6, 0.8):
        lines += [
            ";LAYER_CHANGE",
            f"G1 Z{z}",
            ";TYPE:Outer wall",
            "G1 X40 E1",
            ";TYPE:Inner wall",
            "G1 X30 E1",
        ]
    result = BrickLayersProcessor().process(lines, ProcessorContext())
    _, layers = parse_gcode(result)
    walls = [[(s.feature_type, s.z2) for s in layer.segments if s.extruding] for layer in layers]
    assert [layer for layer in walls if layer] == [
        [("Outer wall", 0.2), ("Inner wall", 0.2)],
        [("Outer wall", 0.5), ("Inner wall", 0.4)],
        [("Outer wall", 0.6), ("Inner wall", 0.7)],
        [("Outer wall", 0.8), ("Inner wall", 0.8)],
    ]
    assert parse_gcode(result)[0].total_extruded_mm == pytest.approx(8.04)


def test_thermal_zones_reapply_on_entry_and_limit_temperatures():
    lines = ["G1 Z.2", "G1 Z.4", "G1 Z.6", "G1 Z.8", "G1 Z.3"]
    zones = [
        {"min_z": 0, "max_z": 0.5, "nozzle_temp_c": 200},
        {"min_z": 0.5, "max_z": 1, "nozzle_temp_c": 350, "bed_temp_c": 90, "fan_percent": 50},
    ]
    result = ThermalGradientProcessor().process(lines, ProcessorContext(params={"zones": zones}))
    assert [line for line in result if line.startswith("M")] == [
        "M104 S200",
        "M104 S300",
        "M140 S80",
        "M106 P1 S128",
        "M104 S200",
    ]


def test_overhang_restores_modal_speed_and_part_fan_with_absolute_extrusion():
    lines = [
        "M82",
        "M106 P1 S70",
        "G1 X20 Y20 F1200",
        ";TYPE:Bridge",
        "G1 X30 E2",
        "M106 P2 S100",
        ";TYPE:Outer wall",
        "G1 X40 E4",
    ]
    result = OverhangTuningProcessor().process(lines, ProcessorContext())
    _, layers = parse_gcode(result)
    printed = [s for layer in layers for s in layer.segments if s.extruding]
    assert [s.feedrate for s in printed] == [780, 1200]
    assert parse_gcode(result)[0].total_extruded_mm == pytest.approx(3.9)
    assert result.count("M106 P1 S70") == 2
    assert "M106 P2 S100" in result


def test_flow_pressure_bounds_and_emission():
    processor = FlowPressureProcessor()
    result = processor.process(
        ["G1 X10"],
        ProcessorContext(
            params={
                "flow_percent": 102,
                "speed_percent": 80,
                "max_accel": 5000,
                "pressure_advance_k": 0.025,
            }
        ),
    )
    assert result == ["M221 S102", "M220 S80", "M204 S5000", "M900 K0.025", "G1 X10"]
    with pytest.raises(ValueError):
        processor.process([], ProcessorContext(params={"flow_percent": -20}))


def test_direct_gcode_strips_lifecycle_and_centers_mixed_modes():
    lines = [
        "; HEADER_BLOCK_START",
        "M104 S290",
        "; HEADER_BLOCK_END",
        "G28",
        "G90",
        "M83",
        "G1 X0 Y0 Z.2",
        "G91",
        "G1 X20 E1",
        "G1 Y20 E1",
        "M104 S0",
        "M84",
    ]
    result = DirectGCodeProcessor().process(lines, ProcessorContext())
    assert {"G28", "M104 S290", "M104 S0", "M84"}.isdisjoint(result)
    assert detect_body_modes(result) == (True, False)
    box = parse_gcode(result)[0].bounding_box
    assert (box.x_min, box.x_max, box.y_min, box.y_max) == (80, 100, 80, 100)


def test_generators_have_printable_geometry_and_expected_move_types():
    vase = generate_fullcontrol_wave_vase(layers=4, points_per_layer=32)
    tower = generate_temp_tower_sample(temperatures=(220, 210), layers_per_band=2)
    assert validate_gcode(vase).is_valid
    analysis, _ = parse_gcode(vase)
    assert analysis.nonplanar_segment_count > 0
    assert analysis.layer_count == 4
    assert validate_gcode(tower, allow_nonplanar=False).is_valid
    assert parse_gcode(tower)[0].layer_count == 4
    assert "M104 S210" in tower
    with pytest.raises(ValueError):
        generate_temp_tower_sample(temperatures=(400,))


def test_registry_loads_local_processor(tmp_path):
    (tmp_path / "echo.py").write_text(
        "from a1mini.gcode.processors import GCodeProcessor\n"
        "class Echo(GCodeProcessor):\n"
        "    name = 'echo'\n"
        "    def process(self, lines, ctx):\n"
        "        return [*lines, '; echoed']\n"
    )
    registry = ProcessorRegistry()
    registry.load_plugins(tmp_path)
    assert registry.get("echo").process(["G90"], ProcessorContext()) == ["G90", "; echoed"]
    assert registry.get("brick_layers").name == "brick_layers"
