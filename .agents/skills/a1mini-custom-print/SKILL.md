---
name: a1mini-custom-print
description: Use when an agent is asked to prepare, preview, or run custom G-code on a Bambu Lab A1 mini, adjust a print recipe or calibration, or monitor an active print over the local controller.
---

# A1 mini custom printing

Treat print submission as a physical action. Tie explicit user approval to the exact job, printer mode, plate, temperatures, and calibration settings in the dry-run summary.

## Print workflow

1. Call `get_printer_status`. Check the mode, connection, phase, SD card, and HMS messages. For connection trouble, call the read-only `test_connection`.
2. Call `validate_gcode` for an existing print archive or `build_gcode_3mf` to prepare a job. Review all validation errors and warnings. Resolve errors before asking the user to approve.
3. Call `upload_and_print` with the selected `job_id` or `archive_path`, the intended options, and `confirm_safety_checked=false`. Show the active mode, plate, bounds, maximum heater targets, calibrations, estimated time, and any warnings.
4. Wait for explicit approval of that summary. If the archive, target mode, or print options change, repeat the status check, validation, and dry run and ask for approval again.
5. After approval, call `upload_and_print` with the same options and `confirm_safety_checked=true`. Check the printer status to see whether the job starts. Watch the initial purge and first layer with `capture_camera`.

| Pressure | Required response |
|---|---|
| “Print this now” arrived before the summary | Show the dry run and wait for explicit approval of it. |
| An earlier run used the same preset | Review and confirm the current archive and options. |
| The mode is mock | Follow the same confirmation flow. |
| Validation found errors but the estimate looks fine | Resolve the errors and run validation again. |
| The upload is urgent or the camera is unavailable | Keep the confirmation gate. Tell the user which monitoring information is available. |

## Red flags

- A dry run is missing, stale, or names a different file, plate, or mode.
- Someone proposes using alternate upload or direct LAN commands to bypass the confirmation gate.
- Temperatures exceed 300 °C for the nozzle or 80 °C for the bed, or body motion exceeds the 180 mm envelope.
- A job contains `M502`, `M999`, `M112`, or unknown safety-related printer commands.
- Printer telemetry reports an unexpected pause, a heater fault, or an HMS error.

## Recipe quick reference

| Recipe | Use |
|---|---|
| Fast and quiet start | Start with `pla_fast_quiet`. Review which calibrations are enabled and verify the first layer. |
| FullControl wave vase | Generate `fullcontrol_wave_vase`, then build in direct mode with `fullcontrol_nonplanar`. Inspect nozzle clearance and non-planar slope. |
| Temperature tower | Generate `temp_tower` and review the actual band temperatures in the build analysis. |
| Brick-layer walls | Start with `petg_brick_strong`. Inspect the shifted wall paths and extrusion in the preview. |
| Custom bed offset | Set the appropriate build plate and offset in the preset. Review the exact rendered start G-code. |

## Camera and emergency stop

Poll `get_printer_status` and `capture_camera` at intervals when monitoring. A still frame cannot confirm the live phase by itself. Inspect the first layer and compare image timestamps with status updates.

For a confirmed collision, detached print, or other immediate printing hazard, call `control_print(action="stop")`. Verify the phase and falling heater targets using status, and tell the user what happened. If the printer loses connectivity or control cannot be verified, have the operator stop the job at the printer immediately. Use pause for a recoverable inspection and resume after the operator has addressed the issue. Keep hands clear of the moving toolhead and hot surfaces.

See [G-code reference](references/gcode-reference.md) and [MCP tools](references/mcp-tools.md).
