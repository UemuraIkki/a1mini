import pytest

from a1mini.gcode.parser import parse_gcode
from a1mini.gcode.templates import generate_end_gcode, generate_start_gcode
from a1mini.gcode.validator import validate_gcode
from a1mini.models import CalibrationConfig, ThermalProfile


def test_stock_sections_are_excluded_but_machine_state_is_inherited():
    lines = [
        ";=== A1MINI_STOCK_START_BEGIN ===",
        "G90",
        "M82",
        "M109 S240",
        "G1 X-20 Y-2 Z3 E99 F1200",
        "G1 X5 Y5 Z0.2",
        "G92 E0",
        ";=== A1MINI_STOCK_START_END ===",
        ";TYPE:Outer wall",
        "G1 X15 Y5 Z0.4 E2",
        ";LAYER_CHANGE",
        "G1 X25 E3",
        ";=== A1MINI_STOCK_END_BEGIN ===",
        "G1 X-30 Z9 E10",
        ";=== A1MINI_STOCK_END_END ===",
    ]
    analysis, layers = parse_gcode(lines)
    assert analysis.bounding_box.x_min == 5
    assert analysis.bounding_box.x_max == 25
    assert analysis.bounding_box.z_max == 0.4
    assert analysis.max_nozzle_temp_c == 240
    assert analysis.total_extruded_mm == 3
    assert analysis.estimated_weight_g == pytest.approx(0.0089475, rel=0.001)
    assert analysis.nonplanar_segment_count == 1
    assert analysis.max_slope_degrees == pytest.approx(1.145763)
    assert analysis.estimated_print_time_s == pytest.approx(1.0001)
    assert [len(layer.segments) for layer in layers] == [1, 1]
    segment = layers[0].segments[0]
    assert (segment.x1, segment.x2, segment.temp, segment.feedrate) == (5, 15, 240, 1200)
    assert segment.feature_type == "Outer wall"


def test_compact_relative_words_and_coordinate_reset_use_physical_position():
    lines = ["G1X20Y20Z.2F600", "G92X0E0", "G91", "M83", "G1X10E1", "g1x10e2"]
    analysis, layers = parse_gcode(lines, sample_max_points=1)
    assert analysis.bounding_box.x_max == 40
    assert analysis.total_extruded_mm == 3
    assert sum(len(layer.segments) for layer in layers) == 1


def test_prime_retract_and_unretract_do_not_count_as_printing():
    report = validate_gcode(["M83", "G1 E5", "G1 E-1", "G1 X10 E1"])
    assert {issue.code for issue in report.errors} == {"no_extrusion"}


@pytest.mark.parametrize(
    ("command", "code"),
    [
        ("M104 S301", "nozzle_temperature"),
        ("M109 S-1", "nozzle_temperature"),
        ("M140 S81", "bed_temperature"),
        ("M190 S-1", "bed_temperature"),
        ("M502", "dangerous_command"),
        ("M999", "dangerous_command"),
        ("M112", "dangerous_command"),
        ("G1 X180.051", "out_of_bounds"),
        ("M109 R301", "nozzle_temperature"),
    ],
)
def test_validator_flags_blocking_commands(command, code):
    report = validate_gcode(["M83", "G1 X20 Y20 Z.2", "G1 X30 E1", command])
    assert not report.is_valid
    assert [(error.code, error.line_number) for error in report.errors] == [(code, 4)]


def test_validator_warnings_and_nonplanar_switch():
    lines = [
        ";=== A1MINI_STOCK_START_BEGIN ===",
        "M83",
        "G1 X10 Y10",
        ";=== A1MINI_STOCK_START_END ===",
        "G91",
        "M82",
        "G1 X9 Z.2 E1 F36001",
        "G1 X-19.05 E2",
    ]
    report = validate_gcode(lines)
    assert report.is_valid
    assert {item.code for item in report.warnings} == {
        "high_feedrate",
        "nonplanar",
        "mode_switch",
        "near_border",
    }
    assert [item.code for item in validate_gcode(lines, False).errors] == ["nonplanar"]


@pytest.mark.parametrize(("plate", "z"), [("textured_pei", "-0.020"), ("cool_plate", "+0.000")])
def test_start_plate_calibrations_and_body_modes(plate, z):
    config = CalibrationConfig(plate_type=plate, flow_dynamics_calibration=True)
    start = generate_start_gcode(
        config, ThermalProfile(), xyz_absolute=False, extruder_absolute=True
    )
    assert start[0] == ";=== A1MINI_STOCK_START_BEGIN ==="
    assert start[-1] == ";=== A1MINI_STOCK_START_END ==="
    assert f"G29.1 Z{z}" in start
    assert {"G28", "G29", "M975 S1", "M970.3 Q1 A7 K0 O2", "M109 S220"} <= set(start)
    assert any(line.startswith("M983 F") for line in start)
    assert any(line.startswith("M984 A0.1 E1 S1 F") for line in start)
    assert start[-3:-1] == ["G91", "M82"]


def test_fast_start_custom_template_and_end_lift():
    config = CalibrationConfig(fast_start=True, bed_leveling=False, nozzle_wipe=False)
    start = generate_start_gcode(config, ThermalProfile())
    assert "M970.3 Q1 A7 K0 O2" not in start
    assert "G29" not in start
    assert "M975 S1" in start
    custom = generate_start_gcode(
        config, ThermalProfile(), template="M109 S{nozzle_initial_layer_c}"
    )
    assert custom[1] == "M109 S220"
    end = generate_end_gcode(final_z=179.5)
    assert "G1 Z0.500 F600" in end
    assert end[0] == ";=== A1MINI_STOCK_END_BEGIN ==="
    assert end[-1] == ";=== A1MINI_STOCK_END_END ==="
    assert "G1 X0 Y175 F9000" in end
    assert "M84" in end


def test_arc_extrema_can_exceed_bed_even_if_endpoints_are_inside():
    lines = ["M83", "G1 X5 Y10 Z.2 F600", "G2 X5 Y10 I-6 J0 E2"]
    analysis, _ = parse_gcode(lines)
    assert analysis.bounding_box.x_min == -7
    assert analysis.extruding_move_count == 1
    assert [error.code for error in validate_gcode(lines).errors] == ["out_of_bounds"]


def test_first_body_travel_does_not_inherit_stock_nonplanar_geometry():
    lines = [
        ";=== A1MINI_STOCK_START_BEGIN ===",
        "M83",
        "G1 X-10 Y-10 Z5 F1200",
        ";=== A1MINI_STOCK_START_END ===",
        "G1 X20 Y20 Z.2",
        "G1 X30 E1",
    ]
    analysis, _ = parse_gcode(lines)
    assert analysis.bounding_box.x_min == 20
    assert analysis.nonplanar_segment_count == 0
    assert validate_gcode(lines, allow_nonplanar=False).is_valid


def test_validator_accepts_bambu_melody_flags_and_preheat_h_parameter():
    lines = [
        "M83",
        "M109 S100 H170",
        "M1006 A0 B0 L100 C37 D10 M100 E37 F10 N100",
        "M1002 judge_flag g39_3rd_layer_detect_flag",
        "G1 X20 Y20 Z0.2 F1200",
        "G1 X40 E1.2",
    ]
    report = validate_gcode(lines)
    assert report.is_valid
    assert not report.errors

    bad_h = validate_gcode(["M83", "M109 S100 H301", "G1 X20 Y20 Z0.2", "G1 X30 E1"])
    assert not bad_h.is_valid
    assert [e.code for e in bad_h.errors] == ["nozzle_temperature"]

    smuggled = validate_gcode(
        ["M83", "M1002 judge_flag M0112", "G1 X20 Y20 Z0.2", "G1 X30 E1"]
    )
    assert not smuggled.is_valid
    assert [e.code for e in smuggled.errors] == ["unsafe_command_line"]
