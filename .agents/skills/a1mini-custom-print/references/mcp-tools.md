# A1 mini MCP tools

The tool examples below use JSON arguments. Local file paths are resolved on the machine running MCP. Structured arrays are returned under `result`.

| Tool | Arguments and example |
|---|---|
| `get_printer_status` | No arguments. `{}` returns mode, phase, temperatures, progress, and other telemetry. |
| `test_connection` | Optional `override_mode` (`mock` or `lan`). `{"override_mode":"mock"}` exercises simulated diagnostics. LAN checks use the configured address and credentials. |
| `capture_camera` | Optional `return_image`, default false. `{"return_image":true}` returns JPEG content and structured path, dimensions, and timestamp. |
| `list_presets` | No arguments. `{}` lists shipped and user presets. |
| `get_preset` | `preset_id`. `{"preset_id":"pla_balanced_stock"}`. |
| `save_preset` | Full or partial `preset` object, with defaults for omitted fields. `{"preset":{"id":"pla_custom","name":"Custom PLA"}}`. |
| `list_processors` | No arguments. `{}` returns names and parameter schemas. |
| `generate_sample_gcode` | `kind` is `fullcontrol_wave_vase` or `temp_tower`. `{"kind":"temp_tower"}` returns the sample path and analysis. |
| `validate_gcode` | Exactly one of inline `gcode` or `file_path`. Optional `plate`, default 1, for 3MF. `{"file_path":"/path/part.gcode"}`. |
| `build_gcode_3mf` | Exactly one of `gcode` or `file_path`, with optional `preset_id`, `direct`, `calibration`, `thermal`, `processors`, `plate`, and `overrides`. Example `{"file_path":"/path/vase.gcode","direct":true,"preset_id":"fullcontrol_nonplanar","calibration":{"bed_leveling":true}}`. The selected input plate becomes plate 1 in the built archive. |
| `upload_and_print` | Exactly one of `job_id` or `archive_path`. Optional `calibration`, `use_ams`, `timelapse`, and `plate`. Start with `{"job_id":"<job_id>","confirm_safety_checked":false}`. Use `true` with the same arguments only after explicit user approval. |
| `control_print` | `action` is `pause`, `resume`, `stop`, or `set_speed`. `{"action":"set_speed","speed_level":2}` uses standard speed. |
| `set_temperatures` | One or both of `nozzle_c` and `bed_c`. `{"nozzle_c":210,"bed_c":55}` changes heater targets. |
| `list_sd_files` | Optional absolute SD `path`, default root. `{"path":"/"}`. |

`upload_and_print` returns `confirmation_required` for a dry run and includes the validation report. A confirmed call with errors returns `validation_failed`. A successful dispatch returns `submitted`. Use status and the camera to verify the physical printer has started.
