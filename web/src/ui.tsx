import { AlertTriangle } from 'lucide-react';
import { useEffect, useId, useRef } from 'react';
import type { ReactNode } from 'react';
import type { BoundingBox, CalibrationConfig, Phase, Preset } from './types';

export const phaseLabels: Record<Phase, string> = {
  UNKNOWN: 'Unknown',
  IDLE: 'Idle',
  PREHEATING: 'Preheating',
  VIBRATION_CALIBRATION: 'Vibration',
  BED_LEVELING: 'Bed leveling',
  FLOW_CALIBRATION: 'Flow cal',
  PRINTING: 'Printing',
  PAUSED: 'Paused',
  FINISH: 'Finished',
  CANCELLED: 'Cancelled',
  FAILED: 'Failed',
};

export const calibrationFields = [
  ['vibration_calibration', 'Vibration calibration', 'M970.3'],
  ['input_shaping_active', 'Input shaping', 'M975'],
  ['bed_leveling', 'Bed leveling', 'G29'],
  ['flow_dynamics_calibration', 'Flow dynamics', 'M983 / M984'],
  ['nozzle_wipe', 'Nozzle wipe', 'Pre-print clean'],
  ['fast_start', 'Fast start', 'Skip vibration sweep'],
] as const;

export const defaultCalibration: CalibrationConfig = {
  vibration_calibration: true,
  input_shaping_active: true,
  bed_leveling: true,
  flow_dynamics_calibration: false,
  nozzle_wipe: true,
  fast_start: false,
  plate_type: 'textured_pei',
  z_offset_mm: null,
};

export const plateLabels = {
  textured_pei: 'Textured PEI (−0.02 mm)',
  smooth_pei: 'Smooth PEI (0.00 mm)',
  cool_plate: 'Cool Plate (0.00 mm)',
};

export function formatTime(seconds?: number | null) {
  if (seconds == null) return '—';
  const minutes = Math.ceil(seconds / 60);
  return minutes >= 60 ? `${Math.floor(minutes / 60)}h ${minutes % 60}m` : `${minutes} min`;
}

export function formatNozzleType(raw?: string | null) {
  if (!raw) return '';
  return raw
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (char) => char.toUpperCase());
}

export function formatJobTitle(raw?: string | null, fallback = 'No active job'): { title: string; subtitle: string | null } {
  const value = raw?.trim();
  if (!value) return { title: fallback, subtitle: null };
  const stripped = value.replace(/\.gcode(?:\.3mf)?$/i, '');
  if (/^[a-f0-9]{16,}$/i.test(stripped)) {
    return {
      title: 'Custom print job',
      subtitle: `JOB ${stripped.slice(0, 8)}…${stripped.slice(-4)}`,
    };
  }
  return {
    title: stripped,
    subtitle: stripped !== value ? value : null,
  };
}

export function PageTitle({ title, children, right }: { title: string; children: ReactNode; right?: ReactNode }) {
  return (
    <header className="page-heading">
      <div>
        <h1>{title}</h1>
        <p>{children}</p>
      </div>
      {right}
    </header>
  );
}

export function Panel({
  title,
  tag,
  right,
  children,
  className = '',
  secondary = false,
}: {
  title: string;
  tag?: string;
  right?: ReactNode;
  children: ReactNode;
  className?: string;
  secondary?: boolean;
}) {
  return (
    <section className={`panel ${secondary ? 'panel-secondary' : ''} ${className}`}>
      <header className="panel-heading">
        <div className="panel-title-group">
          {tag && <span className="panel-tag mono">{tag}</span>}
          <h2>{title}</h2>
        </div>
        {right}
      </header>
      {children}
    </section>
  );
}

export function Notice({ children, warning = false }: { children: ReactNode; warning?: boolean }) {
  return (
    <div className={`notice ${warning ? 'notice-warn' : 'notice-error'}`} role={warning ? 'status' : 'alert'}>
      <AlertTriangle size={16} aria-hidden="true" />
      <div>{children}</div>
    </div>
  );
}

export function Toggle({
  checked,
  onChange,
  children,
  detail,
  disabled = false,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  children: ReactNode;
  detail?: ReactNode;
  disabled?: boolean;
}) {
  return (
    <label className="toggle-row">
      <span>
        {children}
        {detail && <small>{detail}</small>}
      </span>
      <input
        type="checkbox"
        role="switch"
        disabled={disabled}
        checked={checked}
        onChange={(event) => onChange(event.target.checked)}
      />
    </label>
  );
}

export function CalibrationFields({
  value,
  onChange,
}: {
  value: CalibrationConfig;
  onChange: (value: CalibrationConfig) => void;
}) {
  return (
    <div className="calibration-fields">
      {calibrationFields.map(([key, label, detail]) => (
        <Toggle
          key={key}
          checked={value[key]}
          detail={detail}
          onChange={(checked) => onChange({ ...value, [key]: checked })}
        >
          {label}
        </Toggle>
      ))}
      <div className="form-grid calibration-bottom">
        <label>
          Build plate
          <select
            value={value.plate_type}
            onChange={(event) => onChange({ ...value, plate_type: event.target.value as CalibrationConfig['plate_type'] })}
          >
            {Object.entries(plateLabels).map(([key, label]) => (
              <option key={key} value={key}>{label}</option>
            ))}
          </select>
        </label>
        <label>
          Z offset (mm)
          <input
            type="number"
            min="-1"
            max="1"
            step="0.001"
            placeholder="Plate default"
            value={value.z_offset_mm ?? ''}
            onChange={(event) =>
              onChange({
                ...value,
                z_offset_mm: event.target.value === '' ? null : event.target.valueAsNumber,
              })
            }
          />
        </label>
      </div>
    </div>
  );
}

export function boundsLabel(box: BoundingBox | null) {
  if (!box) return '—';
  return (['x', 'y', 'z'] as const)
    .map((axis) => `${axis.toUpperCase()} ${box[`${axis}_min`].toFixed(1)}–${box[`${axis}_max`].toFixed(1)}`)
    .join(' · ') + ' mm';
}

export function Modal({
  title,
  children,
  onClose,
  busy = false,
}: {
  title: string;
  children: ReactNode;
  onClose: () => void;
  busy?: boolean;
}) {
  const id = useId();
  const dialog = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const element = dialog.current;
    element?.showModal();
    return () => element?.close();
  }, []);

  return (
    <dialog
      className="modal"
      ref={dialog}
      aria-labelledby={id}
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onClose();
      }}
    >
      <div className="modal-inner">
        <h2 id={id}>{title}</h2>
        {children}
      </div>
    </dialog>
  );
}

export const builtInPresets = new Set([
  'pla_balanced_stock',
  'pla_fast_quiet',
  'petg_brick_strong',
  'fullcontrol_nonplanar',
  'pla_temp_tower_gradient',
  'tpu_gentle_direct',
]);

export const defaultPreset: Preset = {
  id: '',
  name: '',
  description: '',
  calibration: defaultCalibration,
  thermal: {
    nozzle_initial_layer_c: 220,
    nozzle_c: 220,
    bed_initial_layer_c: 60,
    bed_c: 60,
    flow_calibration_speed: 3,
  },
  filament: { material: 'PLA', color: '#FFFFFF', diameter_mm: 1.75, density_g_cm3: 1.24 },
  processors: [],
  layer_height_mm: 0.2,
  allow_nonplanar: true,
  ams_enabled: false,
  ams_mapping: null,
  start_template: null,
  end_template: null,
};
