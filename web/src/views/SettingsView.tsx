import { Check, CircleX, Copy, EthernetPort, Radar, RefreshCw, Save } from 'lucide-react';
import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { api, errorMessage } from '../api/client';
import type {
  CameraSource, ConnectionDiagnostics, ConnectionInput, DiscoveredPrinter, PublicSettings,
  SlicerInfo, WebcamRotation,
} from '../types';
import { Notice, PageTitle, Panel } from '../ui';

const mcpArgs = ['--directory', '/path/to/a1mini', 'run', 'a1mini', 'mcp'];
const mcpCommand = `uv ${mcpArgs.join(' ')}`;
const mcpConfig = JSON.stringify({ mcpServers: { a1mini: { command: 'uv', args: mcpArgs } } }, null, 2);

function Diagnostics({ diagnostics }: { diagnostics: ConnectionDiagnostics }) {
  const channels = [
    { name: 'MQTT', port: 8883, ok: diagnostics.mqtt_connected, detail: diagnostics.mqtt_detail },
    { name: 'FTPS', port: 990, ok: diagnostics.ftps_connected, detail: diagnostics.ftps_detail },
    { name: 'Camera', port: 6000, ok: diagnostics.camera_connected, detail: diagnostics.camera_detail },
  ];
  return (
    <div className="form-stack">
      <p role="status">
        {diagnostics.message} <span className="mono muted">· {diagnostics.mode.toUpperCase()}</span>
      </p>
      <ul className="diagnostic-list">
        {channels.map(({ name, port, ok, detail }) => (
          <li key={name}>
            <div>
              <strong>{name} <code>:{port}</code></strong>
              <span className={`diagnostic-state ${ok ? 'text-safe' : 'text-error'}`}>
                {ok ? <Check size={14} /> : <CircleX size={14} />}
                {ok ? 'PASS' : 'FAIL'}
              </span>
            </div>
            <p className="muted">{detail || '—'}</p>
          </li>
        ))}
      </ul>
      <div>
        <strong>Local IPv4</strong>
        <p className="mono muted">{diagnostics.local_ips.join(' / ') || '—'}</p>
      </div>
      {diagnostics.troubleshooting.length > 0 && (
        <ul className="tips">
          {diagnostics.troubleshooting.map((tip) => <li key={tip}>{tip}</li>)}
        </ul>
      )}
    </div>
  );
}

export function SettingsView() {
  const [saved, setSaved] = useState<PublicSettings | null>(null);
  const [draft, setDraft] = useState<PublicSettings | null>(null);
  const [accessCode, setAccessCode] = useState('');
  const [slicer, setSlicer] = useState<SlicerInfo | null>(null);
  const [slicerError, setSlicerError] = useState('');
  const [usbCameras, setUsbCameras] = useState<CameraSource[]>([]);
  const [cameraScanBusy, setCameraScanBusy] = useState(false);
  const [diagnostics, setDiagnostics] = useState<ConnectionDiagnostics | null>(null);
  const [discovered, setDiscovered] = useState<DiscoveredPrinter[] | null>(null);
  const [error, setError] = useState('');
  const [diagnosticError, setDiagnosticError] = useState('');
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState<'save' | 'test' | 'discover' | null>(null);
  const [copyStatus, setCopyStatus] = useState('');

  useEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(15_000)]);
    void api.settings(signal)
      .then((value) => {
        if (!controller.signal.aborted) { setSaved(value); setDraft(value); }
      })
      .catch((cause) => { if (!controller.signal.aborted) setError(errorMessage(cause)); });
    void api.slicer(signal)
      .then((value) => {
        if (!controller.signal.aborted) setSlicer(value);
      })
      .catch((cause) => { if (!controller.signal.aborted) setSlicerError(errorMessage(cause)); });
    void api.cameras(signal)
      .then((value) => {
        if (!controller.signal.aborted) {
          setUsbCameras(value.cameras.filter((cam) => cam.kind === 'usb'));
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) setUsbCameras([]);
      });
    return () => controller.abort();
  }, []);

  async function rescanCameras() {
    if (cameraScanBusy) return;
    setCameraScanBusy(true);
    try {
      const value = await api.cameras();
      setUsbCameras(value.cameras.filter((cam) => cam.kind === 'usb'));
    } catch {
      setUsbCameras([]);
    } finally {
      setCameraScanBusy(false);
    }
  }

  const connection = (): ConnectionInput | null =>
    draft && {
      mode: draft.mode,
      host: draft.host.trim(),
      serial: draft.serial.trim(),
      ...(accessCode.trim() ? { access_code: accessCode.trim() } : {}),
    };

  async function save(event: FormEvent) {
    event.preventDefault();
    const config = connection();
    if (!config || !draft || busy) return;
    setBusy('save');
    setError('');
    setStatus('');
    try {
      const value = await api.saveSettings({
        ...config,
        slicer_path: draft.slicer_path.trim(),
        webcam_device: draft.webcam_device.trim(),
        webcam_resolution: draft.webcam_resolution,
        webcam_fps: draft.webcam_fps,
        webcam_rotation: draft.webcam_rotation,
      });
      setSaved(value);
      setDraft(value);
      setAccessCode('');
      setStatus('Settings saved.');
      setSlicerError('');
      void api.slicer().then(setSlicer).catch((cause) => setSlicerError(errorMessage(cause)));
      void api.cameras()
        .then((result) => setUsbCameras(result.cameras.filter((cam) => cam.kind === 'usb')))
        .catch(() => setUsbCameras([]));
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(null);
    }
  }

  async function test() {
    const config = connection();
    if (!config || busy) return;
    setBusy('test');
    setDiagnosticError('');
    setDiagnostics(null);
    try {
      setDiagnostics(await api.connectionTest(config));
    } catch (cause) {
      setDiagnosticError(errorMessage(cause));
    } finally {
      setBusy(null);
    }
  }

  async function discover() {
    if (busy) return;
    setBusy('discover');
    setDiagnosticError('');
    setDiscovered(null);
    try {
      setDiscovered(await api.discover());
    } catch (cause) {
      setDiagnosticError(errorMessage(cause));
    } finally {
      setBusy(null);
    }
  }

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopyStatus('Copied to clipboard.');
    } catch {
      setCopyStatus('Clipboard blocked. Select and copy the text manually.');
    }
  }

  return (
    <>
      <PageTitle title="Controller Settings">Connection mode, LAN credentials, slicer binary, and read-only diagnostics</PageTitle>
      <div className="work-layout settings-layout">
        <div className="panel-stack">
          <Panel tag="NET" title="Printer connection">
            <div className="panel-pad form-stack">
              {error && <Notice>{error}</Notice>}
              {status && <p role="status" className="status-message">{status}</p>}
              {!draft && !error && <p role="status" className="muted">Loading settings…</p>}
              {draft && (
                <form className="form-stack" onSubmit={(event) => void save(event)}>
                  <fieldset className="form-stack" disabled={busy === 'save'}>
                    <label>
                      Connection mode
                      <select
                        value={draft.mode}
                        onChange={(event) => setDraft({ ...draft, mode: event.target.value === 'lan' ? 'lan' : 'mock' })}
                      >
                        <option value="mock">MOCK · Simulation</option>
                        <option value="lan">LAN · Physical printer</option>
                      </select>
                    </label>
                    {draft.mode === 'lan' && (
                      <Notice warning>LAN mode dispatches temperature changes and print jobs to the physical A1 mini.</Notice>
                    )}
                    <div className="form-grid">
                      <label>
                        Host IP
                        <input
                          className="mono"
                          value={draft.host}
                          placeholder="192.168.1.20"
                          autoCapitalize="none"
                          onChange={(event) => setDraft({ ...draft, host: event.target.value })}
                        />
                      </label>
                      <label>
                        Serial number
                        <input
                          className="mono"
                          value={draft.serial}
                          autoCapitalize="none"
                          onChange={(event) => setDraft({ ...draft, serial: event.target.value })}
                        />
                      </label>
                    </div>
                    <label>
                      Access code
                      <input
                        type="password"
                        className="mono"
                        autoComplete="new-password"
                        maxLength={32}
                        value={accessCode}
                        placeholder={saved?.access_code || 'Not set'}
                        onChange={(event) => setAccessCode(event.target.value)}
                      />
                      <small className="muted">
                        Stored: {saved?.has_access_code ? saved.access_code : 'Not set'} · Leave blank to keep current code.
                      </small>
                    </label>
                    <label>
                      Slicer path
                      <input
                        className="mono"
                        value={draft.slicer_path}
                        placeholder="Auto-detect"
                        onChange={(event) => setDraft({ ...draft, slicer_path: event.target.value })}
                      />
                    </label>
                    <div className="form-stack webcam-settings-section">
                      <div className="webcam-settings-head">
                        <strong>Host USB webcam</strong>
                        <button
                          className="button button-compact"
                          type="button"
                          disabled={cameraScanBusy || !!busy}
                          onClick={() => void rescanCameras()}
                        >
                          <RefreshCw size={13} /> {cameraScanBusy ? 'Scanning…' : 'Rescan'}
                        </button>
                      </div>
                      <label>
                        Camera device
                        <select
                          className="mono"
                          value={draft.webcam_device}
                          onChange={(event) => setDraft({ ...draft, webcam_device: event.target.value })}
                        >
                          <option value="">Auto-detect (Recommended)</option>
                          {usbCameras.map((cam) => (
                            cam.device ? (
                              <option key={cam.id} value={cam.device}>
                                {cam.label} ({cam.available ? 'Ready' : 'Unavailable'})
                              </option>
                            ) : null
                          ))}
                          {draft.webcam_device
                            && draft.webcam_device !== 'off'
                            && !usbCameras.some((cam) => cam.device === draft.webcam_device) && (
                              <option value={draft.webcam_device}>Custom: {draft.webcam_device}</option>
                            )}
                          <option value="off">Disabled</option>
                        </select>
                      </label>
                      <div className="form-grid form-grid-3">
                        <label>
                          Resolution
                          <select
                            className="mono"
                            value={draft.webcam_resolution}
                            onChange={(event) => setDraft({ ...draft, webcam_resolution: event.target.value })}
                          >
                            <option value="1280x720">1280×720</option>
                            <option value="960x720">960×720</option>
                            <option value="800x600">800×600</option>
                            <option value="640x480">640×480</option>
                          </select>
                        </label>
                        <label>
                          Frame rate
                          <select
                            className="mono"
                            value={draft.webcam_fps}
                            onChange={(event) => setDraft({ ...draft, webcam_fps: Number(event.target.value) })}
                          >
                            <option value={5}>5 fps</option>
                            <option value={10}>10 fps</option>
                            <option value={15}>15 fps</option>
                            <option value={20}>20 fps</option>
                            <option value={30}>30 fps</option>
                          </select>
                        </label>
                        <label>
                          Rotation
                          <select
                            className="mono"
                            value={draft.webcam_rotation}
                            onChange={(event) => setDraft({ ...draft, webcam_rotation: Number(event.target.value) as WebcamRotation })}
                          >
                            <option value={0}>0°</option>
                            <option value={90}>90°</option>
                            <option value={180}>180°</option>
                            <option value={270}>270°</option>
                          </select>
                        </label>
                      </div>
                      <small className="muted">
                        {usbCameras.length > 0
                          ? `Detected: ${usbCameras.map((cam) => `${cam.label} (${cam.available ? cam.detail : cam.detail || 'Unavailable'})`).join(', ')}`
                          : 'No USB webcam detected on this host.'}
                      </small>
                    </div>
                    <div>
                      <button className="button button-primary" type="submit" disabled={!!busy}>
                        <Save size={15} /> {busy === 'save' ? 'Saving…' : 'Save settings'}
                      </button>
                    </div>
                  </fieldset>
                </form>
              )}
            </div>
          </Panel>
          <Panel tag="CLI" title="Slicer & MCP" secondary>
            <div className="panel-pad form-stack">
              <div>
                <strong>Slicer</strong>
                {slicerError ? (
                  <Notice>{slicerError}</Notice>
                ) : (
                  <p className="muted">
                    {slicer?.available ? `Detected · ${slicer.path}` : slicer ? `Not detected · ${slicer.detail ?? ''}` : 'Detecting…'}
                  </p>
                )}
              </div>
              <div className="form-stack">
                <strong>MCP server command</strong>
                <pre className="code-output command-output" tabIndex={0}>{mcpCommand}</pre>
                <div className="actions-wrap">
                  <button className="button" type="button" onClick={() => void copy(mcpCommand)}>
                    <Copy size={15} /> Copy command
                  </button>
                  <button className="button" type="button" onClick={() => void copy(mcpConfig)}>
                    <Copy size={15} /> Copy JSON
                  </button>
                </div>
                <details className="recipe-section">
                  <summary>Configuration JSON</summary>
                  <pre className="code-output command-output" tabIndex={0}>{mcpConfig}</pre>
                </details>
                {copyStatus && <p role="status" className="muted">{copyStatus}</p>}
              </div>
            </div>
          </Panel>
        </div>
        <Panel tag="DIAG" title="Connection diagnostics">
          <div className="panel-pad form-stack">
            <p className="muted">Run a read-only probe against MQTT (8883), FTPS (990), and Camera (6000).</p>
            <div className="actions-wrap">
              <button className="button button-primary" type="button" disabled={!!busy || !draft} onClick={() => void test()}>
                <EthernetPort size={15} /> {busy === 'test' ? 'Testing…' : 'Test connection'}
              </button>
              <button className="button" type="button" disabled={!!busy} onClick={() => void discover()}>
                <Radar size={15} /> {busy === 'discover' ? 'Scanning…' : 'Discover printers'}
              </button>
            </div>
            {diagnosticError && <Notice>{diagnosticError}</Notice>}
            {diagnostics && <Diagnostics diagnostics={diagnostics} />}
            {discovered && (
              <div className="form-stack">
                <strong>Discovered printers</strong>
                {discovered.length === 0 ? (
                  <p className="muted">No printers discovered on LAN. Enter host IP and serial manually.</p>
                ) : (
                  <ul className="discovery-list">
                    {discovered.map((printer) => (
                      <li key={printer.serial}>
                        <span>
                          <strong>{printer.name || printer.model || 'A1 mini'}</strong>
                          <br />
                          <code>{printer.host} · {printer.serial}</code>
                        </span>
                        <button
                          className="button"
                          type="button"
                          disabled={!draft}
                          onClick={() => {
                            if (draft) setDraft({ ...draft, host: printer.host, serial: printer.serial, mode: 'lan' });
                          }}
                        >
                          Use printer
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )}
            <div className="connection-tips">
              <strong>Troubleshooting</strong>
              <ul className="tips">
                <li>Ensure the A1 mini is on 2.4 GHz Wi-Fi on the same local subnet as this workstation.</li>
                <li>Guest Wi-Fi or mobile hotspots often block peer-to-peer LAN traffic.</li>
                <li>Verify LAN-Only Mode is enabled, the access code matches, and an SD card is seated.</li>
              </ul>
            </div>
          </div>
        </Panel>
      </div>
    </>
  );
}
