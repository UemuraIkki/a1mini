import { ArrowDownToLine, ClipboardCheck, Layers3, Send, Upload } from 'lucide-react';
import { useEffect, useId, useRef, useState } from 'react';
import type { FormEvent } from 'react';
import { api, errorMessage } from '../api/client';
import type {
  BuildJobResult, BuildOptions, Mode, Preset, PrintSummary, ProcessorDefinition,
  SampleKind, ValidationIssue, ValidationReport,
} from '../types';
import {
  boundsLabel, CalibrationFields, calibrationFields, defaultCalibration, formatJobTitle,
  formatTime, Modal, Notice, PageTitle, Panel, plateLabels, Toggle,
} from '../ui';
import { initializeSteps, ProcessorPipeline } from './ProcessorPipeline';
import type { PipelineStep } from './ProcessorPipeline';
import { ToolpathViewer } from './ToolpathViewer';

const sampleTitles: Record<SampleKind, string> = {
  fullcontrol_wave_vase: 'Non-planar Wave Vase',
  temp_tower: 'Temperature Tower',
};

function IssueList({ items }: { items: ValidationIssue[] }) {
  return (
    <ul className="validation-list">
      {items.map((item, index) => (
        <li key={index}>
          <code>{item.line_number == null ? item.code : `L${item.line_number} · ${item.code}`}</code>
          <span>{item.message}</span>
        </li>
      ))}
    </ul>
  );
}

function Report({ report }: { report: ValidationReport }) {
  return (
    <div className="validation-report">
      {report.errors.length > 0 && (
        <Notice>
          <strong>Blocking errors ({report.errors.length})</strong>
          <IssueList items={report.errors} />
        </Notice>
      )}
      {report.warnings.length > 0 && (
        <Notice warning>
          <strong>Warnings ({report.warnings.length})</strong>
          <IssueList items={report.warnings} />
        </Notice>
      )}
      {report.is_valid && (
        <div className="validation-pass">
          <ClipboardCheck size={16} /> Validation passed
        </div>
      )}
    </div>
  );
}

function SafetyGate({
  summary,
  mode,
  onClose,
  onResult,
}: {
  summary: PrintSummary;
  mode?: Mode;
  onClose: () => void;
  onResult: (text: string) => void;
}) {
  const [checked, setChecked] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [currentSummary, setCurrentSummary] = useState(summary);
  const changedMode = mode !== undefined && mode !== summary.mode;
  const jobMeta = formatJobTitle(currentSummary.filename, 'Print job');

  useEffect(() => {
    if (changedMode) setChecked(false);
  }, [changedMode]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!checked || !currentSummary.report.is_valid || currentSummary.report.errors.length || busy || changedMode) return;
    setBusy(true);
    setError('');
    try {
      const latest = await api.settings();
      if (latest.mode !== summary.mode) {
        setChecked(false);
        setError('Connection mode changed. Close this dialog and re-run the pre-print check.');
        return;
      }
      const result = await api.print(summary.job_id);
      if (result.status === 'submitted') {
        onResult(result.mode === 'lan' ? 'Print job dispatched to A1 mini.' : 'Mock print simulation started.');
      } else if (result.status === 'cancelled') {
        onResult('Print dispatch was cancelled.');
      } else if (result.status === 'validation_failed') {
        setCurrentSummary(result);
        setChecked(false);
      } else {
        setError('Controller rejected print request. Check printer status.');
      }
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal title="Pre-print safety check" busy={busy} onClose={onClose}>
      <form className="safety-form" onSubmit={(event) => void submit(event)}>
        {currentSummary.mode === 'lan' ? (
          <Notice>
            <strong>LAN mode drives physical hardware.</strong> Confirming will heat the A1 mini and start motion.
          </Notice>
        ) : (
          <p className="muted">MOCK mode will start a local print simulation without touching hardware.</p>
        )}
        <div className="safety-filename mono">
          {jobMeta.title}{jobMeta.subtitle ? ` · ${jobMeta.subtitle}` : ''}
        </div>
        <dl className="detail-list">
          <div>
            <dt>Mode / Plate</dt>
            <dd>{currentSummary.mode.toUpperCase()} / #{currentSummary.plate} · {plateLabels[currentSummary.active_calibrations.plate_type]}</dd>
          </div>
          <div>
            <dt>Peak temps</dt>
            <dd>Nozzle {currentSummary.max_nozzle_temp_c} °C / Bed {currentSummary.max_bed_temp_c} °C</dd>
          </div>
          <div>
            <dt>Build volume</dt>
            <dd>{boundsLabel(currentSummary.bounding_box)}</dd>
          </div>
          <div>
            <dt>Est. time</dt>
            <dd>{formatTime(currentSummary.estimated_print_time_s)}</dd>
          </div>
          <div>
            <dt>Calibrations</dt>
            <dd>{calibrationFields.filter(([key]) => currentSummary.active_calibrations[key]).map(([, label]) => label).join(', ') || 'None'}</dd>
          </div>
          <div>
            <dt>Z offset</dt>
            <dd>{currentSummary.active_calibrations.z_offset_mm == null ? 'Plate default' : `${currentSummary.active_calibrations.z_offset_mm} mm`}</dd>
          </div>
        </dl>
        <Report report={currentSummary.report} />
        {changedMode && <Notice>Connection mode changed. Re-open pre-print check before sending.</Notice>}
        {error && <Notice>{error}</Notice>}
        <label className="confirmation-check">
          <input
            type="checkbox"
            checked={checked}
            disabled={!currentSummary.report.is_valid || changedMode || busy}
            onChange={(event) => setChecked(event.target.checked)}
          />
          I have verified temperatures, bounds, and build plate setup.
        </label>
        <div className="modal-actions">
          <button type="button" className="button" disabled={busy} onClick={onClose}>Cancel</button>
          <button
            type="submit"
            className={`button ${currentSummary.mode === 'lan' ? 'button-danger' : 'button-primary'}`}
            disabled={!checked || !currentSummary.report.is_valid || changedMode || busy}
          >
            <Send size={15} /> {busy ? 'Sending…' : 'Start print'}
          </button>
        </div>
      </form>
    </Modal>
  );
}

const defaultPresetId = 'pla_balanced_stock';
const acceptedFile = /\.(?:gcode(?:\.3mf)?|stl)$/i;

export function ComposerView({ mode }: { mode?: Mode }) {
  const [source, setSource] = useState<'file' | 'paste'>('file');
  const [file, setFile] = useState<File | null>(null);
  const [gcode, setGcode] = useState('');
  const [activeSample, setActiveSample] = useState<SampleKind | null>(null);
  const [mobileTab, setMobileTab] = useState<'build' | 'preview'>('build');
  const [direct, setDirect] = useState(false);
  const [dragging, setDragging] = useState(false);
  const [calibration, setCalibration] = useState(defaultCalibration);
  const [presets, setPresets] = useState<Preset[]>([]);
  const [definitions, setDefinitions] = useState<ProcessorDefinition[]>([]);
  const [presetId, setPresetId] = useState(defaultPresetId);
  const [steps, setSteps] = useState<PipelineStep[]>([]);
  const [job, setJob] = useState<BuildJobResult | null>(null);
  const [error, setError] = useState('');
  const [sourceError, setSourceError] = useState('');
  const [catalogError, setCatalogError] = useState('');
  const [catalogVersion, setCatalogVersion] = useState(0);
  const [result, setResult] = useState('');
  const [busy, setBusy] = useState<'build' | 'sample' | 'preview' | null>(null);
  const [summary, setSummary] = useState<PrintSummary | null>(null);
  const filePicker = useRef<HTMLInputElement>(null);
  const dirty = useRef(false);
  const composeForm = useId();
  const supportsDirect = source === 'paste' || !file || /\.gcode$/i.test(file.name);

  useEffect(() => {
    const controller = new AbortController();
    let loaded = true;
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(12_000)]);
    const presetRequest = api.presets(signal).then((values) => {
      if (!loaded) return;
      setPresets(values);
      const initial = values.find((preset) => preset.id === defaultPresetId);
      if (initial && !dirty.current) {
        setCalibration(initial.calibration);
        setSteps(initializeSteps(initial.processors));
      }
    });
    const processorRequest = api.processors(signal).then((values) => { if (loaded) setDefinitions(values); });
    void Promise.allSettled([presetRequest, processorRequest]).then((responses) => {
      if (loaded) {
        setCatalogError(
          responses
            .filter((response) => response.status === 'rejected')
            .map((response) => errorMessage(response.reason))
            .join(' / '),
        );
      }
    });
    return () => { loaded = false; controller.abort(); };
  }, [catalogVersion]);

  const applyPreset = (id: string) => {
    const preset = presets.find((item) => item.id === id);
    if (!preset) return;
    dirty.current = true;
    setPresetId(id);
    setCalibration(preset.calibration);
    setSteps(initializeSteps(preset.processors));
  };

  const useFile = (incoming?: File) => {
    if (!incoming) return;
    if (!acceptedFile.test(incoming.name) || incoming.size > 128 * 1024 * 1024) {
      setSourceError('Choose a .gcode, .gcode.3mf, or .stl file under 128 MiB.');
      return;
    }
    setFile(incoming);
    setActiveSample(null);
    if (!/\.gcode$/i.test(incoming.name)) setDirect(false);
    setSourceError('');
  };

  async function build(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    const options: BuildOptions = {
      preset_id: presetId,
      calibration,
      processors: steps.map(({ name, enabled, params }) => ({ name, enabled, params })),
    };
    const input = source === 'file' ? file : gcode.trim();
    if (!input) {
      if (activeSample) {
        await runBuild('build', () => api.sample(activeSample, options));
        return;
      }
      setSourceError('Select a file, paste G-code, or pick a quick sample.');
      document.getElementById(composeForm)?.scrollIntoView({ block: 'start' });
      return;
    }
    await runBuild('build', () => api.build(options, input, direct && supportsDirect));
  }

  async function runBuild(kind: 'build' | 'sample', action: () => Promise<BuildJobResult>) {
    if (busy) return;
    setBusy(kind);
    setError('');
    setSourceError('');
    setResult('');
    setJob(null);
    try {
      setJob(await action());
      if (window.matchMedia('(max-width: 739px)').matches) {
        setMobileTab('preview');
        window.scrollTo(0, 0);
      }
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(null);
    }
  }

  const sample = (kind: SampleKind) => {
    setActiveSample(kind);
    setFile(null);
    const recommendedPreset = kind === 'fullcontrol_wave_vase' ? 'fullcontrol_nonplanar' : 'pla_temp_tower_gradient';
    const matched = presets.find((item) => item.id === recommendedPreset);
    if (matched) {
      dirty.current = true;
      setPresetId(matched.id);
      setCalibration(matched.calibration);
      setSteps(initializeSteps(matched.processors));
    }
    void runBuild('sample', () => api.sample(kind, {}));
  };

  const preview = async () => {
    if (!job?.archive_path || !job.report.is_valid || job.report.errors.length || busy) return;
    setBusy('preview');
    setError('');
    setResult('');
    try {
      setSummary(await api.printPreview(job.job_id));
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(null);
    }
  };

  return (
    <>
      <PageTitle title="Job Composer">
        Assemble custom G-code pipelines, inspect toolpaths, and validate A1 mini limits
      </PageTitle>
      {catalogError && (
        <Notice warning>
          Could not load presets or processors. {catalogError}
          <button
            className="button"
            type="button"
            onClick={() => { setCatalogError(''); setCatalogVersion((value) => value + 1); }}
          >
            Retry
          </button>
        </Notice>
      )}
      <div className="mobile-workbench-tabs segmented" role="tablist" aria-label="Composer sections">
        <button
          className="button"
          type="button"
          role="tab"
          aria-selected={mobileTab === 'build'}
          aria-pressed={mobileTab === 'build'}
          onClick={() => setMobileTab('build')}
        >
          Build setup
        </button>
        <button
          className="button"
          type="button"
          role="tab"
          aria-selected={mobileTab === 'preview'}
          aria-pressed={mobileTab === 'preview'}
          onClick={() => setMobileTab('preview')}
        >
          Preview {job ? (job.report.is_valid ? '· PASS' : '· ERR') : ''}
        </button>
      </div>
      <div className={`work-layout composer-layout mobile-tab-${mobileTab}`}>
        <form className="panel-stack composer-form" id={composeForm} onSubmit={(event) => void build(event)}>
          <Panel tag="01" title="Input">
            <div className="panel-pad form-stack">
              <div className="segmented">
                <button className="button" type="button" aria-pressed={source === 'file'} onClick={() => setSource('file')}>
                  File upload
                </button>
                <button className="button" type="button" aria-pressed={source === 'paste'} onClick={() => setSource('paste')}>
                  Paste G-code
                </button>
              </div>
              {source === 'file' ? (
                <div
                  className={`dropzone ${dragging ? 'drag-active' : ''}`}
                  onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
                  onDragLeave={() => setDragging(false)}
                  onDrop={(event) => { event.preventDefault(); setDragging(false); useFile(event.dataTransfer.files[0]); }}
                >
                  <input
                    ref={filePicker}
                    type="file"
                    accept=".gcode,.3mf,.stl"
                    hidden
                    onChange={(event) => {
                      useFile(event.target.files?.[0]);
                      event.target.value = '';
                    }}
                  />
                  <Upload size={20} aria-hidden="true" />
                  <strong>{file?.name ?? 'Drop print file here'}</strong>
                  <span className="muted mono">.gcode · .gcode.3mf · .stl</span>
                  <button type="button" className="button" onClick={() => filePicker.current?.click()}>Browse file</button>
                </div>
              ) : (
                <label>
                  Raw G-code
                  <textarea
                    className="mono"
                    value={gcode}
                    rows={7}
                    spellCheck={false}
                    placeholder="; Paste G-code here"
                    onChange={(event) => { setGcode(event.target.value); setActiveSample(null); }}
                  />
                </label>
              )}
              {sourceError && <Notice>{sourceError}</Notice>}
              <Toggle
                checked={direct && supportsDirect}
                disabled={!supportsDirect}
                onChange={setDirect}
                detail="Keep raw motion moves for .gcode uploads or pasted input"
              >
                Direct G-code
              </Toggle>
              <label>
                Recipe
                <select value={presetId} onChange={(event) => applyPreset(event.target.value)}>
                  {presets.length > 0 ? (
                    presets.map((preset) => <option key={preset.id} value={preset.id}>{preset.name}</option>)
                  ) : (
                    <option value={defaultPresetId}>PLA balanced stock</option>
                  )}
                </select>
              </label>
              <div className="sample-actions">
                <div className="readout-label">Quick samples</div>
                <div className="actions-wrap segmented">
                  <button
                    className="button"
                    type="button"
                    aria-pressed={activeSample === 'fullcontrol_wave_vase'}
                    disabled={!!busy}
                    onClick={() => sample('fullcontrol_wave_vase')}
                  >
                    Non-planar Wave Vase
                  </button>
                  <button
                    className="button"
                    type="button"
                    aria-pressed={activeSample === 'temp_tower'}
                    disabled={!!busy}
                    onClick={() => sample('temp_tower')}
                  >
                    Temperature Tower
                  </button>
                </div>
                <small className="muted">
                  {activeSample
                    ? `Active sample: ${sampleTitles[activeSample]}. Adjust processors or calibration and run Build & Validate.`
                    : 'Generates a verified sample build with recommended A1 mini defaults.'}
                </small>
              </div>
            </div>
          </Panel>
          <Panel tag="02" title="Processor pipeline">
            <div className="panel-pad">
              <ProcessorPipeline
                definitions={definitions}
                steps={steps}
                onChange={(items) => { dirty.current = true; setSteps(items); }}
              />
            </div>
          </Panel>
          <Panel tag="03" title="A1 mini calibration" secondary>
            <div className="panel-pad">
              <CalibrationFields
                value={calibration}
                onChange={(value) => { dirty.current = true; setCalibration(value); }}
              />
            </div>
          </Panel>
          <button type="submit" className="button button-primary" disabled={!!busy}>
            <ClipboardCheck size={16} />
            {busy === 'build' ? 'Building…' : 'Build & Validate'}
          </button>
        </form>
        <div className="panel-stack composer-output">
          <Panel tag="OUT" title="Validation & output">
            <div className="panel-pad form-stack">
              {error && <Notice>{error}</Notice>}
              {result && <p role="status" className="status-message">{result}</p>}
              {!job && (
                <p className="muted" role="status">
                  {busy ? 'Building job…' : 'Run Build & Validate or load a sample to inspect validation results.'}
                </p>
              )}
              {job && (
                <>
                  <Report report={job.report} />
                  <dl className="detail-list">
                    <div><dt>Build volume</dt><dd>{boundsLabel(job.analysis.bounding_box)}</dd></div>
                    <div><dt>Filament</dt><dd>{job.analysis.total_extruded_mm.toFixed(1)} mm · {job.analysis.estimated_weight_g.toFixed(2)} g</dd></div>
                    <div><dt>Est. time</dt><dd>{formatTime(job.analysis.estimated_print_time_s)}</dd></div>
                    <div><dt>Non-planar / Max slope</dt><dd>{job.analysis.nonplanar_segment_count} segs · {job.analysis.max_slope_degrees.toFixed(1)}°</dd></div>
                    <div><dt>Layers</dt><dd>{job.analysis.layer_count}</dd></div>
                  </dl>
                  {job.archive_path && job.report.is_valid && (
                    <div className="actions-wrap">
                      <a href={api.download(job.job_id)} className="button" download>
                        <ArrowDownToLine size={15} /> .gcode.3mf
                      </a>
                      <button type="button" className="button button-primary" disabled={!!busy} onClick={() => void preview()}>
                        <Send size={15} /> {busy === 'preview' ? 'Checking…' : 'Send & Print'}
                      </button>
                    </div>
                  )}
                </>
              )}
            </div>
          </Panel>
          <Panel tag="3D" title="Toolpath" right={<code className="panel-detail mono">180 × 180 mm</code>}>
            {job ? (
              <ToolpathViewer key={job.job_id} jobId={job.job_id} />
            ) : (
              <div className="toolpath-placeholder">
                <Layers3 size={28} strokeWidth={1.4} />
                <span>Toolpath preview renders after validation</span>
              </div>
            )}
          </Panel>
        </div>
      </div>
      {summary && (
        <SafetyGate
          key={summary.job_id}
          summary={summary}
          mode={mode}
          onClose={() => setSummary(null)}
          onResult={(message) => { setResult(message); setSummary(null); }}
        />
      )}
    </>
  );
}
