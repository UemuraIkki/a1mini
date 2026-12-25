import {
  Camera, CircleStop, FolderClosed, Lightbulb, Pause, Play, RefreshCw, RotateCw, Timer,
} from 'lucide-react';
import { useCallback, useEffect, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { api, errorMessage } from '../api/client';
import type {
  CameraListResponse, CameraSource, Phase, PrinterStatus, SDFile, SpeedLevel, WebcamRotation,
} from '../types';
import {
  formatJobTitle, formatNozzleType, formatTime, Modal, Notice, PageTitle, Panel, phaseLabels,
} from '../ui';

type CameraMode = 'poll' | 'stream' | 'off';
const CAMERA_VIEW_KEY = 'a1mini-camera-view';
const phases = ['PREHEATING', 'VIBRATION_CALIBRATION', 'BED_LEVELING', 'FLOW_CALIBRATION', 'PRINTING', 'FINISH'] as const;
const speedLabels = ['Silent', 'Standard', 'Sport', 'Ludicrous'];

const fallbackCameras: CameraListResponse = {
  default_camera_id: 'printer',
  cameras: [
    {
      id: 'printer',
      label: 'A1 mini Built-in',
      kind: 'printer',
      available: true,
      device: null,
      detail: '',
      recommended_mode: 'poll',
      fps: 1,
    },
  ],
};

function cameraQuery(sourceId: string): string {
  return `source=${encodeURIComponent(sourceId)}`;
}

function CameraStageFeed({
  sourceId,
  alt,
  mode,
  badge,
  streamVersion = 0,
  onStateChange,
}: {
  sourceId: string;
  alt: string;
  mode: CameraMode;
  badge?: string;
  streamVersion?: number;
  onStateChange?: (state: { active: boolean; error: string }) => void;
}) {
  const [frame, setFrame] = useState('');
  const [error, setError] = useState('');
  const [streamAttempt, setStreamAttempt] = useState(0);
  const streamImgRef = useRef<HTMLImageElement | null>(null);

  useEffect(() => {
    setFrame('');
    setError('');
    setStreamAttempt(0);
  }, [sourceId, mode, streamVersion]);

  useEffect(() => {
    if (mode !== 'poll') return;
    const controller = new AbortController();
    let timer: number | undefined;
    let objectUrl = '';
    const update = async () => {
      const start = Date.now();
      try {
        const response = await fetch(`/api/camera/frame?${cameraQuery(sourceId)}`, {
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
  }, [mode, sourceId, streamVersion]);

  useEffect(() => {
    if (mode !== 'stream') return;
    const element = streamImgRef.current;
    return () => {
      if (element) {
        element.src = '';
        element.removeAttribute('src');
      }
    };
  }, [mode, sourceId, streamAttempt, streamVersion]);

  useEffect(() => {
    if (mode !== 'stream' || !error) return;
    const retry = window.setTimeout(() => setStreamAttempt((value) => value + 1), 2500);
    return () => clearTimeout(retry);
  }, [mode, error, streamAttempt]);

  const image = mode === 'stream'
    ? `/api/camera/stream?${cameraQuery(sourceId)}&v=${streamVersion}&attempt=${streamAttempt}`
    : mode === 'poll'
      ? frame
      : '';

  useEffect(() => {
    onStateChange?.({ active: Boolean(image && !error && mode !== 'off'), error });
  }, [image, error, mode, onStateChange]);

  return (
    <div className="camera-tile">
      {image && (
        <img
          ref={mode === 'stream' ? streamImgRef : undefined}
          className={mode === 'stream' && error ? 'camera-unavailable' : ''}
          src={image}
          alt={alt}
          onLoad={() => { if (mode === 'stream') setError(''); }}
          onError={() => { if (mode === 'stream') setError('Camera stream unavailable. Reconnecting…'); }}
        />
      )}
      {badge && <span className="camera-feed-badge mono">{badge}</span>}
      {(!image || error) && (
        <div className="camera-empty">
          <Camera size={22} />
          <span>{error || (mode === 'off' ? 'Camera paused' : 'Connecting to camera…')}</span>
        </div>
      )}
    </div>
  );
}

function readSavedCameraView(): string | null {
  try {
    return localStorage.getItem(CAMERA_VIEW_KEY);
  } catch {
    return null;
  }
}

function CameraPanel({ status }: { status: PrinterStatus | null }) {
  const [catalog, setCatalog] = useState<CameraListResponse | null>(null);
  const [selectedView, setSelectedView] = useState<string>('');
  const [mode, setMode] = useState<CameraMode>('poll');
  const [feedOnline, setFeedOnline] = useState(false);
  const [snapshotError, setSnapshotError] = useState('');
  const [snapshotPending, setSnapshotPending] = useState(false);
  const [usbRotation, setUsbRotation] = useState<WebcamRotation>(0);
  const [flipPending, setFlipPending] = useState(false);
  const [streamVersion, setStreamVersion] = useState(0);

  const handlePrimaryState = useCallback((state: { active: boolean; error: string }) => {
    setFeedOnline(state.active);
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void api.cameras(AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]))
      .catch(() => fallbackCameras)
      .then((response) => {
        if (controller.signal.aborted) return;
        setCatalog(response);
        const saved = readSavedCameraView();
        const availableUsb = response.cameras.find((cam) => cam.kind === 'usb' && cam.available);
        if (availableUsb?.rotation === 90 || availableUsb?.rotation === 180 || availableUsb?.rotation === 270) {
          setUsbRotation(availableUsb.rotation);
        } else {
          setUsbRotation(0);
        }
        const printerCam = response.cameras.find((cam) => cam.id === 'printer');
        const savedValid = Boolean(
          saved
          && (
            (saved === 'dual' && availableUsb && printerCam)
            || response.cameras.some((cam) => cam.id === saved && cam.available)
          ),
        );
        const initialView = savedValid && saved ? saved : response.default_camera_id;
        setSelectedView(initialView);
        const initialCam = response.cameras.find((cam) => cam.id === initialView);
        setMode(initialView === 'dual' ? 'stream' : (initialCam?.recommended_mode ?? 'poll'));
      });
    return () => controller.abort();
  }, []);

  const cameras = catalog?.cameras ?? [];
  const unavailableUsb = cameras.filter((cam) => cam.kind === 'usb' && !cam.available);
  const primaryUsb = cameras.find((cam) => cam.kind === 'usb' && cam.available) ?? null;
  const printerCamera = cameras.find((cam) => cam.id === 'printer') ?? null;
  const canDual = Boolean(primaryUsb && printerCamera);
  const isDual = selectedView === 'dual' && canDual;
  const activeCamera: CameraSource | null = isDual
    ? null
    : cameras.find((cam) => cam.id === selectedView) ?? primaryUsb ?? printerCamera;

  const chooseView = (nextView: string) => {
    setSelectedView(nextView);
    setFeedOnline(false);
    try {
      localStorage.setItem(CAMERA_VIEW_KEY, nextView);
    } catch {
      // Ignore storage errors in private browsing.
    }
    if (mode !== 'off') {
      if (nextView === 'dual') {
        setMode('stream');
      } else {
        const target = cameras.find((cam) => cam.id === nextView);
        setMode(target?.recommended_mode ?? 'poll');
      }
    }
  };

  const snapshotSourceId = isDual
    ? (primaryUsb?.id ?? 'printer')
    : (activeCamera?.id ?? 'printer');

  const saveSnapshot = async () => {
    setSnapshotPending(true);
    setSnapshotError('');
    try {
      const response = await fetch(`/api/camera/frame?${cameraQuery(snapshotSourceId)}`, {
        cache: 'no-store',
        signal: AbortSignal.timeout(8000),
      });
      if (!response.ok) throw new Error('Could not capture snapshot.');
      const url = URL.createObjectURL(await response.blob());
      const download = document.createElement('a');
      download.href = url;
      const prefix = snapshotSourceId === 'printer' ? 'a1mini' : snapshotSourceId;
      download.download = `${prefix}-${Date.now()}.jpg`;
      download.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (cause) {
      setSnapshotError(errorMessage(cause));
    } finally {
      setSnapshotPending(false);
    }
  };

  const toggleFlip180 = async () => {
    if (flipPending) return;
    const nextRotation: WebcamRotation = usbRotation === 180 ? 0 : 180;
    setFlipPending(true);
    setSnapshotError('');
    try {
      const updated = await api.saveSettings({ webcam_rotation: nextRotation });
      setUsbRotation(updated.webcam_rotation);
      setFeedOnline(false);
      setStreamVersion((value) => value + 1);
    } catch (cause) {
      setSnapshotError(errorMessage(cause));
    } finally {
      setFlipPending(false);
    }
  };

  const spool = status?.external_spool;
  const spoolMaterial = typeof spool?.material === 'string' ? spool.material : '';
  const spoolColor = typeof spool?.color === 'string' && /^#[0-9a-f]{6}$/i.test(spool.color) ? spool.color : undefined;
  const nozzle = [
    status?.nozzle_diameter_mm != null ? `${status.nozzle_diameter_mm.toFixed(2)} mm` : '',
    formatNozzleType(status?.nozzle_type),
  ].filter(Boolean).join(' · ');
  const phase = status?.phase ?? 'UNKNOWN';

  const panelTag = isDual ? '2× CAM' : activeCamera?.kind === 'usb' ? 'USB CAM' : 'CAM';
  const panelTitle = isDual
    ? 'Dual camera view'
    : activeCamera?.kind === 'usb'
      ? activeCamera.label
      : 'Build plate camera';
  const statusLabel = mode === 'off'
    ? 'OFF'
    : isDual
      ? (mode === 'stream' ? 'LIVE + 1 HZ' : '1 HZ')
      : mode === 'stream'
        ? (activeCamera?.kind === 'usb' && activeCamera.fps ? `MJPEG · ${activeCamera.fps} FPS` : 'MJPEG')
        : '1 HZ';

  return (
    <Panel
      tag={panelTag}
      title={panelTitle}
      className="camera-panel"
      right={
        <span className="camera-header-status">
          <span className={`state-dot ${mode !== 'off' && feedOnline ? 'state-online' : ''}`} />
          {statusLabel}
        </span>
      }
    >
      {unavailableUsb.length > 0 && (
        <div className="panel-pad camera-notice-wrap">
          {unavailableUsb.map((cam) => (
            <Notice key={cam.id} warning>
              <strong>{cam.label}</strong>
              <span>{cam.detail || 'Camera unavailable.'}</span>
            </Notice>
          ))}
        </div>
      )}
      {isDual && primaryUsb && printerCamera ? (
        <div className="camera-stage camera-stage-dual">
          <CameraStageFeed
            sourceId={primaryUsb.id}
            alt={primaryUsb.label}
            mode={mode === 'off' ? 'off' : mode}
            badge={primaryUsb.label}
            streamVersion={streamVersion}
            onStateChange={handlePrimaryState}
          />
          <CameraStageFeed
            sourceId={printerCamera.id}
            alt="A1 mini build plate"
            mode={mode === 'off' ? 'off' : 'poll'}
            badge="A1 mini"
          />
        </div>
      ) : activeCamera ? (
        <div className="camera-stage">
          <CameraStageFeed
            sourceId={activeCamera.id}
            alt={activeCamera.kind === 'usb' ? activeCamera.label : 'A1 mini build plate'}
            mode={mode}
            streamVersion={activeCamera.kind === 'usb' ? streamVersion : 0}
            onStateChange={handlePrimaryState}
          />
        </div>
      ) : (
        <div className="camera-stage">
          <div className="camera-tile">
            <div className="camera-empty">
              <Camera size={22} />
              <span>Detecting cameras…</span>
            </div>
          </div>
        </div>
      )}
      {cameras.length > 1 && (
        <div className="camera-source-bar" role="group" aria-label="Camera source">
          <div className="segmented">
            {cameras.map((cam) => (
              <button
                key={cam.id}
                type="button"
                className="button button-compact"
                aria-pressed={!isDual && activeCamera?.id === cam.id}
                disabled={!cam.available}
                title={!cam.available ? cam.detail : cam.detail || undefined}
                onClick={() => chooseView(cam.id)}
              >
                {cam.id === 'printer' ? 'A1 mini' : cam.label}
              </button>
            ))}
            {canDual && (
              <button
                type="button"
                className="button button-compact"
                aria-pressed={isDual}
                onClick={() => chooseView('dual')}
              >
                Dual
              </button>
            )}
          </div>
        </div>
      )}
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
            setFeedOnline(false);
            setMode(event.target.value as CameraMode);
          }}
        >
          <option value="stream">{isDual ? 'Live + 1s poll' : 'MJPEG stream'}</option>
          <option value="poll">Poll · 1s</option>
          <option value="off">Camera off</option>
        </select>
        <div className="camera-control-actions">
          {primaryUsb && (isDual || activeCamera?.kind === 'usb') && (
            <button
              className="button"
              type="button"
              aria-pressed={usbRotation === 180}
              title="Flip USB camera 180°"
              onClick={() => void toggleFlip180()}
              disabled={flipPending}
            >
              <RotateCw size={15} /> 180°
            </button>
          )}
          <button
            className="button"
            type="button"
            onClick={() => void saveSnapshot()}
            disabled={snapshotPending || (!activeCamera && !isDual)}
          >
            <Camera size={15} /> Snapshot
          </button>
        </div>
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
              <button
                className="button"
                type="button"
                disabled={controlsDisabled}
                onClick={() => void control(api.light(!(status?.chamber_light ?? false)))}
              >
                <Lightbulb size={15} />
                Chamber light: {status?.chamber_light ? 'ON' : 'OFF'}
              </button>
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
