// Serialized fields from api/routes.py, models.py, config.py, and jobs.py.
export type Mode = 'mock' | 'lan';
export type Phase = 'UNKNOWN' | 'IDLE' | 'PREHEATING' | 'VIBRATION_CALIBRATION'
  | 'BED_LEVELING' | 'FLOW_CALIBRATION' | 'PRINTING' | 'PAUSED' | 'FINISH'
  | 'CANCELLED' | 'FAILED';
export type SpeedLevel = 1 | 2 | 3 | 4;
export type JsonValue = string | number | boolean | null | JsonValue[] | JsonObject;
export type JsonObject = { [key: string]: JsonValue };

export interface PrinterStatus {
  mode: Mode;
  phase: Phase;
  connected: boolean;
  filename: string | null;
  subtask_name: string | null;
  progress_percent: number | null;
  remaining_time_s: number | null;
  nozzle_temp_c: number | null;
  bed_temp_c: number | null;
  nozzle_target_c: number | null;
  bed_target_c: number | null;
  layer_num: number | null;
  total_layer_num: number | null;
  speed_level: SpeedLevel | null;
  chamber_light: boolean | null;
  fan_part_percent: number | null;
  nozzle_diameter_mm: number | null;
  nozzle_type: string | null;
  external_spool: JsonObject | null;
  firmware_version: string | null;
  hms_errors: JsonObject[];
  updated_at: string | null;
}

export interface SDFile {
  name: string;
  path: string;
  size_bytes: number;
  is_directory: boolean;
}

export type PlateType = 'textured_pei' | 'smooth_pei' | 'cool_plate';

export interface CalibrationConfig {
  vibration_calibration: boolean;
  input_shaping_active: boolean;
  bed_leveling: boolean;
  flow_dynamics_calibration: boolean;
  nozzle_wipe: boolean;
  fast_start: boolean;
  plate_type: PlateType;
  z_offset_mm: number | null;
}

export interface ThermalProfile {
  nozzle_initial_layer_c: number;
  nozzle_c: number;
  bed_initial_layer_c: number;
  bed_c: number;
  flow_calibration_speed: number;
}

export interface ProcessorStep {
  name: string;
  enabled: boolean;
  params: JsonObject;
}

export interface JsonSchema {
  type?: string;
  title?: string;
  description?: string;
  default?: JsonValue;
  enum?: JsonValue[];
  anyOf?: JsonSchema[];
  properties?: Record<string, JsonSchema>;
  minimum?: number;
  maximum?: number;
  exclusiveMinimum?: number;
  exclusiveMaximum?: number;
}

export interface ProcessorDefinition {
  name: string;
  label: string;
  description: string;
  param_schema: JsonSchema;
}

export interface Preset {
  id: string;
  name: string;
  description: string;
  calibration: CalibrationConfig;
  thermal: ThermalProfile;
  filament: { material: string; color: string; diameter_mm: number; density_g_cm3: number };
  processors: ProcessorStep[];
  layer_height_mm: number;
  allow_nonplanar: boolean;
  ams_enabled: boolean;
  ams_mapping: number[] | null;
  start_template: string | null;
  end_template: string | null;
}

export interface BuildOptions {
  preset_id?: string;
  calibration?: CalibrationConfig;
  processors?: ProcessorStep[];
}

export type SampleKind = 'fullcontrol_wave_vase' | 'temp_tower';

export interface ValidationIssue {
  severity: 'error' | 'warning';
  code: string;
  message: string;
  line_number: number | null;
}

export interface ValidationReport {
  is_valid: boolean;
  errors: ValidationIssue[];
  warnings: ValidationIssue[];
}

export interface BoundingBox {
  x_min: number;
  y_min: number;
  z_min: number;
  x_max: number;
  y_max: number;
  z_max: number;
}

export interface GCodeAnalysis {
  bounding_box: BoundingBox | null;
  total_extruded_mm: number;
  estimated_weight_g: number;
  estimated_print_time_s: number;
  max_nozzle_temp_c: number;
  max_bed_temp_c: number;
  nonplanar_segment_count: number;
  max_slope_degrees: number;
  layer_count: number;
}

export interface BuildJobResult {
  job_id: string;
  preset_id: string;
  archive_path: string | null;
  report: ValidationReport;
  analysis: GCodeAnalysis;
}

export interface ToolpathSegment {
  x1: number;
  y1: number;
  z1: number;
  x2: number;
  y2: number;
  z2: number;
  extruding: boolean;
  temp: number;
  feedrate: number;
  nonplanar: boolean;
  feature_type: string | null;
}

export interface ToolpathLayer {
  index: number;
  z: number;
  segments: ToolpathSegment[];
}

export interface PrintSummary {
  status: 'confirmation_required' | 'validation_failed' | 'cancelled' | 'submitted';
  job_id: string;
  filename: string;
  mode: Mode;
  plate: number;
  max_nozzle_temp_c: number;
  max_bed_temp_c: number;
  bounding_box: BoundingBox | null;
  estimated_print_time_s: number;
  active_calibrations: CalibrationConfig;
  report: ValidationReport;
}

export type WebcamRotation = 0 | 90 | 180 | 270;

export interface PublicSettings {
  mode: Mode;
  host: string;
  serial: string;
  access_code: string;
  has_access_code: boolean;
  slicer_path: string;
  webcam_device: string;
  webcam_resolution: string;
  webcam_fps: number;
  webcam_rotation: WebcamRotation;
}

export type ConnectionInput = Pick<PublicSettings, 'mode' | 'host' | 'serial'> & { access_code?: string };
export type SettingsInput = ConnectionInput &
  Pick<PublicSettings, 'slicer_path' | 'webcam_device' | 'webcam_resolution' | 'webcam_fps' | 'webcam_rotation'>;

export interface CameraSource {
  id: string;
  label: string;
  kind: 'printer' | 'usb';
  available: boolean;
  device: string | null;
  detail: string;
  recommended_mode: 'poll' | 'stream';
  fps: number | null;
  rotation?: number;
}

export interface CameraListResponse {
  default_camera_id: string;
  cameras: CameraSource[];
}

export interface ConnectionDiagnostics {
  mode: Mode;
  message: string;
  mqtt_connected: boolean;
  mqtt_detail: string;
  ftps_connected: boolean;
  ftps_detail: string;
  camera_connected: boolean;
  camera_detail: string;
  local_ips: string[];
  troubleshooting: string[];
}

export interface DiscoveredPrinter {
  host: string;
  serial: string;
  model: string;
  name?: string;
  firmware_version?: string;
}

export interface SlicerInfo {
  available: boolean;
  path: string | null;
  detail?: string;
}

export interface TemplatePreview {
  start_gcode: string;
  end_gcode: string;
}

export type PointXY = [number, number];

export interface BoundsXY {
  x_min: number;
  x_max: number;
  y_min: number;
  y_max: number;
}

export interface FallbackGlyph {
  char: string;
  x: number;
  y: number;
  width: number;
  height: number;
}

export interface TextPrintRequest extends BuildOptions {
  text: string;
  extra_strokes?: PointXY[][];
  char_height_mm: number;
  letter_spacing_ratio: number;
  line_spacing_ratio?: number;
  text_height_mm: number;
  layer_height_mm: number;
  line_width_mm: number;
  bold_passes: number;
  include_base: boolean;
  base_height_mm: number;
  base_padding_mm: number;
}

export interface TextPathsResponse {
  strokes: PointXY[][];
  fallback_glyphs: FallbackGlyph[];
  bounds_xy: BoundsXY | null;
  char_count: number;
}

export interface PlanarTraceInput {
  strokes: PointXY[][];
  draw_speed_mm_s: number;
  travel_speed_mm_s: number;
  simplify_mm: number;
  home_xy: boolean;
  return_to_center: boolean;
}

export interface PlanarTracePlan {
  stroke_count: number;
  point_count: number;
  command_count: number;
  draw_distance_mm: number;
  travel_distance_mm: number;
  total_distance_mm: number;
  estimated_duration_s: number;
  bounds_xy: BoundsXY;
  home_xy: boolean;
  return_to_center: boolean;
  commands: string[];
  gcode: string;
  strokes: PointXY[][];
}

export type TraceState = 'idle' | 'running' | 'completed' | 'cancelled' | 'failed';

export interface TraceJobStatus {
  job_id: string;
  state: TraceState;
  mode: Mode | null;
  current_command: number;
  total_commands: number;
  progress_percent: number;
  current_x: number;
  current_y: number;
  stroke_count: number;
  total_distance_mm: number;
  estimated_duration_s: number;
  started_at: string | null;
  finished_at: string | null;
  message: string;
}
