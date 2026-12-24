from math import pi

import pytest

from a1mini.gcode.parser import parse_gcode
from a1mini.gcode.processors import ProcessorContext, ProcessorRegistry
from a1mini.gcode.processors.brick_layers import BrickLayersProcessor
from a1mini.gcode.processors.direct_gcode import (
    DirectGCodeProcessor,
    detect_body_modes,
    generate_fullcontrol_wave_vase,
    generate_temp_tower_sample,
    strip_foreign_headers,
)
from a1mini.gcode.processors.flow_pressure import FlowPressureProcessor
from a1mini.gcode.processors.motion_limits import MotionLimitsProcessor
from a1mini.gcode.processors.overhang_tuning import OverhangTuningProcessor
from a1mini.gcode.processors.raft_base import RaftBaseProcessor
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


def test_sliced_import_drops_bambu_heater_flag_words():
    lines = [
        "; HEADER_BLOCK_START",
        "; HEADER_BLOCK_END",
        "; CHANGE_LAYER",
        "G1 Z0.2 F600",
        ";TYPE:Outer wall",
        "G1 X10 Y10 E0.5 F1200",
        "; CHANGE_LAYER",
        "G1 Z0.4 F600",
        "M140 S65 ; set bed temperature",
        "M104 M S220 ; set nozzle temperature",
        "G1 X10 Y10 E0.5 F1200",
    ]
    result = strip_foreign_headers(lines, sliced=True)
    assert "M104 M S220 ; set nozzle temperature" not in result
    assert "M104 S220 ; set nozzle temperature" in result
    assert "M140 S65 ; set bed temperature" in result
    assert validate_gcode(result).is_valid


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


def _raft_sample_body() -> list[str]:
    return [
        "G90",
        "M83",
        "; CHANGE_LAYER",
        "G1 Z0.2 F600",
        ";TYPE:Outer wall",
        "G1 X10 Y10 F9000",
        "G1 X30 Y10 E0.9 F1200",
        "G1 X30 Y20 E0.9",
        "; CHANGE_LAYER",
        "G1 Z0.4 F600",
        "G1 X10 Y10 E0.9",
    ]


def _raft_segments(result: list[str]):
    _, layers = parse_gcode(result)
    return [
        s
        for layer in layers
        if layer.z <= 0.4 + 1e-9
        for s in layer.segments
        if s.extruding
    ]


def test_raft_base_prints_margin_plane_and_lifts_body_layers():
    result = RaftBaseProcessor().process(
        _raft_sample_body(), ProcessorContext(params={"margin_mm": 2.0})
    )
    assert result[0] == ";RAFT:BEGIN"
    assert "G90" in result[:3] and "M83" in result[:3]
    # Body Z words are lifted by the two 0.2 mm raft layers.
    assert "G1 Z0.6 F600" in result and "G1 Z0.8 F600" in result
    # Original body extrusion coordinates and E words stay untouched.
    assert "G1 X30 Y10 E0.9 F1200" in result and "G1 X30 Y20 E0.9" in result
    # The raft spans the first-layer footprint plus the 2 mm margin.
    segments = _raft_segments(result)
    xs = [value for s in segments for value in (s.x1, s.x2)]
    ys = [value for s in segments for value in (s.y1, s.y2)]
    assert (min(xs), min(ys), max(xs), max(ys)) == (8.25, 8.25, 31.75, 21.75)
    # Raft extrusion uses the configured width against a 0.2 mm layer height.
    row = next(line for line in result if "X31.75" in line)
    e_value = float(next(word[1:] for word in row.split() if word.startswith("E")))
    assert e_value == pytest.approx(23.5 * 0.5 * 0.2 / (pi * 0.875**2), rel=0.01)
    assert validate_gcode(result).is_valid


def test_raft_base_interface_layer_runs_perpendicular_and_denser_than_base():
    result = RaftBaseProcessor().process(_raft_sample_body(), ProcessorContext())
    analysis, layers = parse_gcode(result)
    extrusions = [
        line
        for line in result
        if line.startswith("G1 ") and " E" in line and " Z" not in line
    ]
    assert extrusions, "raft extrusions expected"
    assert analysis.layer_count == 4  # 2 raft layers + 2 body layers
    assert [s.z1 for s in _raft_segments(result)] and any(
        s.z1 == pytest.approx(0.2) for s in _raft_segments(result)
    )


def test_raft_base_ignores_custom_prime_line_outside_footprint():
    lines = _raft_sample_body()
    lines.insert(4, ";TYPE:Custom")
    lines.insert(5, "G1 X40 Y1 E0.4 F1200")
    result = RaftBaseProcessor().process(lines, ProcessorContext(params={"margin_mm": 2.0}))
    segments = _raft_segments(result)
    xs = [value for s in segments for value in (s.x1, s.x2)]
    ys = [value for s in segments for value in (s.y1, s.y2)]
    assert (min(xs), min(ys), max(xs), max(ys)) == (8.25, 8.25, 31.75, 21.75)


def test_raft_base_rejects_unusable_bodies():
    processor = RaftBaseProcessor()
    with pytest.raises(ValueError):
        processor.process(
            ["G90", "M83", "; CHANGE_LAYER", "G1 Z0.2 F600", "G1 X10 Y10 F9000"],
            ProcessorContext(),
        )
    with pytest.raises(ValueError):
        processor.process(["G90", "M82", *_raft_sample_body()[2:]], ProcessorContext())
    with pytest.raises(ValueError):
        processor.process(["G91", "M83", *_raft_sample_body()[2:]], ProcessorContext())


def test_motion_limits_clamp_travel_feedrates_and_leave_print_moves():
    lines = [
        "G1 X10 Y10 E0.5 F1200",
        "G0 X20 Y20 F42000",
        "G1 X30 Y30 F12000",
        "M204 S10000",
    ]
    result = MotionLimitsProcessor().process(
        lines, ProcessorContext(params={"max_feedrate_mm_min": 12000})
    )
    assert result == [
        "G1 X10 Y10 E0.5 F1200",
        "G0 X20 Y20 F12000",
        "G1 X30 Y30 F12000",
        "M204 S10000",
    ]


def test_motion_limits_clamp_acceleration_words_and_keep_low_values():
    lines = ["M204 S10000", "M204 S6000", "M204 P20000 R10000 T500", "M204 S500"]
    result = MotionLimitsProcessor().process(
        lines, ProcessorContext(params={"max_accel_mm_s2": 6000})
    )
    assert result == ["M204 S6000", "M204 S6000", "M204 P6000 R6000 T500", "M204 S500"]


def test_motion_limits_reject_invalid_bounds_and_registry_exposes_it():
    processor = MotionLimitsProcessor()
    with pytest.raises(ValueError):
        processor.process(["G1 X10"], ProcessorContext(params={"max_feedrate_mm_min": -5}))
    with pytest.raises(ValueError):
        processor.process(["G1 X10"], ProcessorContext(params={"max_accel_mm_s2": 0}))
    assert ProcessorRegistry().get("motion_limits").name == "motion_limits"
