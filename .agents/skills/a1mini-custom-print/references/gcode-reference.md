# A1 mini G-code reference

The A1 mini build volume is 180 × 180 × 180 mm. This controller enforces targets of 0–300 °C for the nozzle and 0–80 °C for the bed. Check filament, build plate, and nozzle limits for each job. [Bambu Studio A1 mini profile](https://github.com/bambulab/BambuStudio/blob/master/resources/printers/N1.json)

| Command | Role in A1 mini profiles |
|---|---|
| `M970` family | Mechanical vibration sweep. The stock-derived template uses `M970.3` and then `M974`. |
| `M975 S1` | Enable vibration suppression. This can stay active when a new sweep is skipped. |
| `G29` | Probe and level the bed. |
| `G29.1 Z...` | Set the plate-related Z offset. Use the plate type and offset from the effective preset. |
| `M983` | Start dynamic extrusion calibration in the stock-derived flow sequence. |
| `M984` | Run the follow-up step in that sequence. Keep the sensor and feed options from an A1 mini profile. |

Firmware and slicer profiles can change proprietary commands. Check the active template before editing a command family. [Community A1 mini start sequence](https://github.com/cameroncondry/a1-mini-gcode/blob/main/machine-start.gcode)

## Stock sections

The pipeline encloses startup in `;=== A1MINI_STOCK_START_BEGIN ===` and `;=== A1MINI_STOCK_START_END ===`. It encloses shutdown in `;=== A1MINI_STOCK_END_BEGIN ===` and `;=== A1MINI_STOCK_END_END ===`. Supply the print body without hand-written stock markers. These markers identify generated machine moves for the validator.

## Direct and non-planar input

- State the initial XYZ and extrusion modes explicitly, for example `G90` and `M83`, and keep the body self-contained.
- Check the preview for travel crossings, steep slopes, and nozzle or fan-shroud clearance. The toolpath preview shows nozzle centerlines and does not simulate those clearances.
- Use build-preset options for calibration or plate offsets. Keep machine-specific homing and purge sequences out of direct print bodies.
- Validate the exact selected plate, including heater changes throughout the body. Check the dry-run summary before enabling upload.
