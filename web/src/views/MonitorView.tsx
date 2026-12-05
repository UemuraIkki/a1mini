import {
  Camera, CircleStop, FolderClosed, Pause, Play, RefreshCw, Timer,
} from 'lucide-react';
import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { api, errorMessage } from '../api/client';
import type { Phase, PrinterStatus, SDFile, SpeedLevel } from '../types';
import {
  formatJobTitle, formatNozzleType, formatTime, Modal, Notice, PageTitle, Panel, phaseLabels,
} from '../ui';

type CameraMode = 'poll' | 'stream' | 'off';
const phases = ['PREHEATING', 'VIBRATION_CALIBRATION', 'BED_LEVELING', 'FLOW_CALIBRATION', 'PRINTING', 'FINISH'] as const;
const speedLabels = ['Silent', 'Standard', 'Sport', 'Ludicrous'];

function CameraPanel({ status }: { status: PrinterStatus | null }) {
  const [mode, setMode] = useState<CameraMode>('poll');
  const [frame, setFrame] = useState('');
  const [error, setError] = useState('');
  const [snapshotError, setSnapshotError] = useState('');
  const [snapshotPending, setSnapshotPending] = useState(false);
  const [streamAttempt, setStreamAttempt] = useState(0);

  useEffect(() => {
    if (mode !== 'poll') return;
    const controller = new AbortController();
    let timer: number | undefined;
    let objectUrl = '';
    const update = async () => {
      const start = Date.now();
      try {
        const response = await fetch('/api/camera/frame', {
          cache: 'no-store',
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(8000)]),
        });
        if (!response.ok) throw new Error();
        const blob = await response.blob();
        if (controller.signal.aborted) return;
        const previous = objectUrl;
        objectUrl = URL.createObjectURL(blob);
        setFrame(objectUrl);
        if (previous) URL.revokeObjectURL(previous);
        setError('');
      } catch {
        if (!controller.signal.aborted) {
          setFrame('');
          setError('Camera stream unavailable. Reconnecting…');
        }
      } finally {
        if (!controller.signal.aborted) {
          timer = window.setTimeout(update, Math.max(200, 1000 - (Date.now() - start)));
        }
      }
    };
    void update();
    return () => {
      controller.abort();
      clearTimeout(timer);
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [mode]);

  useEffect(() => {
    if (mode !== 'stream' || !error) return;
    const retry = window.setTimeout(() => setStreamAttempt((value) => value + 1), 2500);
    return () => clearTimeout(retry);
  }, [mode, error, streamAttempt]);

  const saveSnapshot = async () => {
    setSnapshotPending(true);
    setSnapshotError('');
    try {
      const response = await fetch('/api/camera/frame', { cache: 'no-store', signal: AbortSignal.timeout(8000) });
      if (!response.ok) throw new Error('Could not capture snapshot.');
      const url = URL.createObjectURL(await response.blob());
      const download = document.createElement('a');
      download.href = url;
      download.download = `a1mini-${Date.now()}.jpg`;
      download.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (cause) {
      setSnapshotError(errorMessage(cause));
    } finally {
      setSnapshotPending(false);
    }
  };

  const spool = status?.external_spool;
  const spoolMaterial = typeof spool?.material === 'string' ? spool.material : '';
  const spoolColor = typeof spool?.color === 'string' && /^#[0-9a-f]{6}$/i.test(spool.color) ? spool.color : undefined;
  const image = mode === 'stream' ? `/api/camera/stream?attempt=${streamAttempt}` : mode === 'poll' ? frame : '';
  const nozzle = [
    status?.nozzle_diameter_mm != null ? `${status.nozzle_diameter_mm.toFixed(2)} mm` : '',
    formatNozzleType(status?.nozzle_type),
  ].filter(Boolean).join(' · ');
  const phase = status?.phase ?? 'UNKNOWN';

  return (
    <Panel
      tag="CAM"
      title="Build plate camera"
      className="camera-panel"
      right={
        <span className="camera-header-status">
          <span className={`state-dot ${image && !error ? 'state-online' : ''}`} />
          {mode === 'off' ? 'OFF' : mode === 'stream' ? 'MJPEG' : '1 HZ'}
        </span>
      }
    >
      <div className="camera-stage">
        {image && (
          <img
            className={mode === 'stream' && error ? 'camera-unavailable' : ''}
            src={image}
            alt="A1 mini build plate"
            onLoad={() => { if (mode === 'stream') setError(''); }}
            onError={() => { if (mode === 'stream') setError('Camera stream unavailable. Reconnecting…'); }}
          />
        )}
        {(!image || error) && (
          <div className="camera-empty">
            <Camera size={22} />
            <span>{error || (mode === 'off' ? 'Camera paused' : 'Connecting to camera…')}</span>
          </div>
        )}
      </div>
      <div className="camera-telemetry-bar" aria-label="Hardware telemetry">
        <div className="telemetry-cluster">
          <span className="telemetry-chip telemetry-phase">
            <span className={`state-dot ${activePrint(phase) ? 'state-accent' : phase === 'FINISH' ? 'state-online' : ''}`} />
            {phaseLabels[phase]}
          </span>
          <span className="telemetry-chip mono">FW {status?.firmware_version ?? '—'}</span>
        </div>
        <div className="telemetry-cluster">
          <span className="telemetry-chip mono">{nozzle || 'Nozzle —'}</span>
          {spool && (
            <span className="telemetry-chip spool-badge mono" title="External spool (vt_tray)">
              <i style={{ backgroundColor: spoolColor }} />
              EXT SPOOL{spoolMaterial ? ` · ${spoolMaterial}` : ''}
            </span>
          )}
        </div>
      </div>
      <div className="camera-controls">
        <select
          aria-label="Camera refresh mode"
          value={mode}
          onChange={(event) => {
            setFrame('');
            setError('');
            setMode(event.target.value as CameraMode);
          }}
        >
          <option value="poll">Poll · 1s</option>
          <option value="stream">MJPEG stream</option>
          <option value="off">Camera off</option>
        </select>
        <button className="button" type="button" onClick={() => void saveSnapshot()} disabled={snapshotPending}>
          <Camera size={15} /> Snapshot
        </button>
      </div>
      {snapshotError && <div className="panel-pad"><Notice>{snapshotError}</Notice></div>}
    </Panel>
  );
}

function PrintProgress({ status }: { status: PrinterStatus | null }) {
  const phase = status?.phase ?? 'UNKNOWN';
  const activeIndex = phases.indexOf((phase === 'PAUSED' ? 'PRINTING' : phase) as typeof phases[number]);
  const progress = status?.progress_percent;
  const jobMeta = formatJobTitle(status?.subtask_name || status?.filename, phaseLabels[phase]);

  return (
    <Panel tag="JOB" title="Print progress" secondary>
      <div className="panel-pad progress-body">
        <div className="progress-header">
          <div className="progress-title-col">
            <strong title={status?.subtask_name || status?.filename || undefined}>{jobMeta.title}</strong>
            <div className="progress-subline mono muted">
              <span>LAYER {status?.layer_num ?? '—'} / {status?.total_layer_num ?? '—'}</span>
              {jobMeta.subtitle && <span className="truncate-inline">· {jobMeta.subtitle}</span>}
            </div>
          </div>
          <span className="progress-number">{progress == null ? '—' : `${Math.round(progress)}%`}</span>
        </div>
        <progress aria-label="Print progress" value={progress ?? 0} max={100} />
        <div className="progress-time">
          <Timer size={13} />
          <span>Remaining</span>
          <strong>{formatTime(status?.remaining_time_s)}</strong>
        </div>
        <ol className="phase-stepper" aria-label="Print phases">
          {phases.map((value, index) => (
            <li
              key={value}
              className={index === activeIndex ? 'phase-active' : index < activeIndex ? 'phase-past' : ''}
              aria-current={index === activeIndex ? 'step' : undefined}
            >
              <span className="phase-mark" aria-hidden="true" />
              {phaseLabels[value]}
            </li>
          ))}
        </ol>
      </div>
    </Panel>
  );
}

function TemperatureRow({
  label,
  kind,
  actual,
  target,
  max,
  disabled,
  onSet,
}: {
  label: string;
  kind: 'nozzle_c' | 'bed_c';
  actual?: number | null;
  target?: number | null;
  max: number;
  disabled: boolean;
  onSet: (kind: 'nozzle_c' | 'bed_c', value: number) => void;
}) {
  const [temperature, setTemperature] = useState('');
  const submit = (event: FormEvent) => {
    event.preventDefault();
    const numeric = Number(temperature);
    if (temperature !== '' && Number.isFinite(numeric) && numeric >= 0 && numeric <= max) onSet(kind, numeric);
  };

  return (
    <div className="thermal-row">
      <div>
        <div className="readout-label">{label}</div>
        <div className="thermal-reading">
          <strong>{actual?.toFixed(1) ?? '—'}</strong>
          <span> °C</span>
        </div>
        <div className="mono muted">TARGET {target == null ? '—' : `${target} °C`}</div>
      </div>
      <form className="temperature-form" onSubmit={submit}>
        <label>
          <span className="sr-only">{label} setpoint (°C)</span>
          <input
            aria-label={`${label} setpoint (°C)`}
            type="number"
            step="0.1"
            min="0"
            max={max}
            required
            inputMode="decimal"
            placeholder={target == null ? '°C' : String(target)}
            value={temperature}
            onChange={(event) => setTemperature(event.target.value)}
            disabled={disabled}
          />
        </label>
        <button className="button" type="submit" disabled={disabled || temperature === ''}>Set</button>
      </form>
    </div>
  );
}

function Explorer() {
  const [path, setPath] = useState('/');
  const [entries, setEntries] = useState<SDFile[] | null>(null);
  const [error, setError] = useState('');
  const [reload, setReload] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    setEntries(null);
    setError('');
    void api.files(path, AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]))
      .then((results) => { if (!controller.signal.aborted) setEntries(results); })
      .catch((cause) => { if (!controller.signal.aborted) setError(errorMessage(cause)); });
    return () => controller.abort();
  }, [path, reload]);

  const parent = path.split('/').slice(0, -1).join('/') || '/';
  return (
    <Panel
      tag="SD"
      title="SD card"
      secondary
      right={
        <button className="icon-button" type="button" aria-label="Reload SD card files" onClick={() => setReload(reload + 1)}>
          <RefreshCw size={15} />
        </button>
      }
    >
      <div className="explorer-path mono"><code>{path}</code></div>
      <div className="explorer-shortcuts">
        {['/', '/model', '/cache'].map((directory) => (
          <button
            className="button"
            type="button"
            key={directory}
            aria-pressed={path === directory}
            onClick={() => setPath(directory)}
          >
            {directory}
          </button>
        ))}
        {path !== '/' && <button className="button" type="button" onClick={() => setPath(parent)}>Up</button>}
      </div>
      {error ? (
        <div className="panel-pad"><Notice>{error}</Notice></div>
      ) : entries === null ? (
        <p className="panel-pad muted" role="status">Loading…</p>
      ) : entries.length === 0 ? (
        <p className="panel-pad muted">Empty folder.</p>
      ) : (
        <ul className="file-list">
          {entries.map((item) => (
            <li key={item.path}>
              {item.is_directory ? (
                <button type="button" onClick={() => setPath(item.path)}>
                  <FolderClosed size={15} />
                  <span className="file-name">{item.name}</span>
                </button>
              ) : (
                <>
                  <span className="file-name" title={item.name}>{item.name}</span>
                  <code>{item.size_bytes.toLocaleString()} B</code>
                </>
              )}
            </li>
          ))}
        </ul>
      )}
    </Panel>
  );
}

function activePrint(phase?: Phase) {
  return phase === 'PAUSED' || phases.some((step) => step !== 'FINISH' && step === phase);
}

export function MonitorView({
  status,
  canControl,
  onStatus,
}: {
  status: PrinterStatus | null;
  canControl: boolean;
  onStatus: (status: PrinterStatus) => void;
}) {
  const [pending, setPending] = useState(false);
  const [stopping, setStopping] = useState(false);
  const [confirmStop, setConfirmStop] = useState(false);
  const [error, setError] = useState('');

  const control = async (action: Promise<PrinterStatus>, stop = false) => {
    const setBusy = stop ? setStopping : setPending;
    setBusy(true);
    setError('');
    try {
      onStatus(await action);
      if (stop) setConfirmStop(false);
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  };

  const setTemp = (kind: 'nozzle_c' | 'bed_c', value: number) => {
    if (canControl && !pending && !stopping) {
      void control(api.temperatures(kind === 'nozzle_c' ? { nozzle_c: value } : { bed_c: value }));
    }
  };
  const controlsDisabled = !canControl || pending || stopping;

  return (
    <>
      <PageTitle title="Printer Monitor">Live build plate feed, print telemetry, and hardware controls</PageTitle>
      {!!status?.hms_errors.length && (
        <Notice>
          <strong>HMS alerts ({status.hms_errors.length})</strong>
          <ul>
            {status.hms_errors.map((issue, index) => (
              <li key={index}><code>{JSON.stringify(issue)}</code></li>
            ))}
          </ul>
        </Notice>
      )}
      <div className="work-layout monitor-layout">
        <div className="panel-stack">
          <CameraPanel status={status} />
          <PrintProgress status={status} />
        </div>
        <div className="panel-stack">
          <Panel tag="CTL" title="Thermal & Motion" className="thermal-panel">
            <TemperatureRow
              label="Nozzle"
              kind="nozzle_c"
              actual={status?.nozzle_temp_c}
              target={status?.nozzle_target_c}
              max={300}
              disabled={controlsDisabled}
              onSet={setTemp}
            />
            <TemperatureRow
              label="Bed"
              kind="bed_c"
              actual={status?.bed_temp_c}
              target={status?.bed_target_c}
              max={80}
              disabled={controlsDisabled}
              onSet={setTemp}
            />
            <div className="motion-controls">
              <label className="speed-control">
                <span>Speed profile</span>
                <select
                  aria-label="Speed profile"
                  value={status?.speed_level ?? ''}
                  disabled={controlsDisabled}
                  onChange={(event) => void control(api.speed(Number(event.target.value) as SpeedLevel))}
                >
                  <option value="" disabled>—</option>
                  {speedLabels.map((label, index) => (
                    <option key={label} value={index + 1}>{index + 1} · {label}</option>
                  ))}
                </select>
              </label>
              <div className="motion-actions">
                <button
                  className="button"
                  type="button"
                  disabled={controlsDisabled || !activePrint(status?.phase) || status?.phase === 'PAUSED'}
                  onClick={() => void control(api.motion('pause'))}
                >
                  <Pause size={15} /> Pause
                </button>
                <button
                  className="button"
                  type="button"
                  disabled={controlsDisabled || status?.phase !== 'PAUSED'}
                  onClick={() => void control(api.motion('resume'))}
                >
                  <Play size={15} /> Resume
                </button>
              </div>
              <button
                className="button button-danger"
                type="button"
                disabled={stopping}
                onClick={() => { setError(''); setConfirmStop(true); }}
              >
                <CircleStop size={16} /> Emergency Stop
              </button>
              {error && !confirmStop && <Notice>{error}</Notice>}
            </div>
          </Panel>
          <Explorer />
        </div>
      </div>
      {confirmStop && (
        <Modal title="Emergency Stop" onClose={() => setConfirmStop(false)} busy={stopping}>
          <p>
            {status?.mode === 'mock'
              ? 'Stop the active mock print simulation immediately.'
              : 'Send an immediate stop command to the A1 mini. Any active print will be aborted.'}
          </p>
          {error && <Notice>{error}</Notice>}
          <div className="modal-actions">
            <button className="button" type="button" disabled={stopping} onClick={() => setConfirmStop(false)}>Cancel</button>
            <button
              className="button button-danger"
              type="button"
              disabled={stopping}
              onClick={() => void control(api.motion('stop'), true)}
            >
              {stopping ? 'Sending…' : 'Stop print'}
            </button>
          </div>
        </Modal>
      )}
    </>
  );
}
