import { Copy, Plus, Save, Trash2 } from 'lucide-react';
import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { api, errorMessage } from '../api/client';
import type { Preset, ProcessorDefinition, TemplatePreview, ThermalProfile } from '../types';
import { builtInPresets, CalibrationFields, defaultPreset, Modal, Notice, PageTitle, Panel, Toggle } from '../ui';
import { initializeSteps, ProcessorPipeline } from './ProcessorPipeline';

const thermalFields: { key: keyof ThermalProfile; title: string; max: number; min?: number }[] = [
  { key: 'nozzle_initial_layer_c', title: 'Initial nozzle (°C)', max: 300 },
  { key: 'nozzle_c', title: 'Nozzle (°C)', max: 300 },
  { key: 'bed_initial_layer_c', title: 'Initial bed (°C)', max: 80 },
  { key: 'bed_c', title: 'Bed (°C)', max: 80 },
  { key: 'flow_calibration_speed', title: 'Flow calibration speed (mm/s)', max: 20, min: 0.01 },
];

function StockPreview({ preset }: { preset: Preset }) {
  const [preview, setPreview] = useState<TemplatePreview | null>(null);
  const [error, setError] = useState('');
  const [copied, setCopied] = useState(false);
  const [finalZ, setFinalZ] = useState(0);
  const [active, setActive] = useState<'start_gcode' | 'end_gcode'>('start_gcode');
  const { calibration, thermal, ams_enabled } = preset;

  useEffect(() => {
    const controller = new AbortController();
    const task = window.setTimeout(() => {
      setError('');
      void api.templates(preset, finalZ, AbortSignal.any([controller.signal, AbortSignal.timeout(10_000)]))
        .then((response) => { if (!controller.signal.aborted) setPreview(response); })
        .catch((cause) => { if (!controller.signal.aborted) { setPreview(null); setError(errorMessage(cause)); } });
    }, 250);
    return () => { clearTimeout(task); controller.abort(); };
    // Only fields included in TemplateInput affect the stock preview.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [calibration, thermal, ams_enabled, finalZ]);

  const copyCode = async () => {
    const text = preview?.[active];
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      // Clipboard unavailable in headless/unfocused contexts.
    }
  };

  return (
    <Panel
      tag="GC"
      title="A1 mini Stock G-code"
      secondary
      right={
        <button className="button button-compact" type="button" disabled={!preview?.[active]} onClick={() => void copyCode()}>
          <Copy size={14} /> {copied ? 'Copied' : 'Copy'}
        </button>
      }
    >
      <div className="panel-pad form-stack">
        <p className="muted">Generated startup and end G-code for the active calibration and thermal profile.</p>
        <div className="gcode-toolbar">
          <div className="segmented">
            <button className="button" type="button" aria-pressed={active === 'start_gcode'} onClick={() => setActive('start_gcode')}>
              Start G-code
            </button>
            <button className="button" type="button" aria-pressed={active === 'end_gcode'} onClick={() => setActive('end_gcode')}>
              End G-code
            </button>
          </div>
          <label className="compact-inline-field">
            <span>Final Z (mm)</span>
            <input
              type="number"
              min="0"
              max="180"
              step="0.1"
              value={finalZ}
              onChange={(event) => {
                if (event.target.validity.valid && event.target.value !== '') setFinalZ(event.target.valueAsNumber);
              }}
            />
          </label>
        </div>
        {error ? (
          <Notice>{error}</Notice>
        ) : (
          <pre className="code-output" tabIndex={0} aria-label="Stock G-code preview">
            {preview?.[active] ?? 'Generating…'}
          </pre>
        )}
      </div>
    </Panel>
  );
}

export function RecipesView() {
  const [presets, setPresets] = useState<Preset[] | null>(null);
  const [definitions, setDefinitions] = useState<ProcessorDefinition[]>([]);
  const [selected, setSelected] = useState('');
  const [draft, setDraft] = useState<Preset | null>(null);
  const [steps, setSteps] = useState(() => initializeSteps([]));
  const [mapping, setMapping] = useState('');
  const [error, setError] = useState('');
  const [status, setStatus] = useState('');
  const [busy, setBusy] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);

  function open(preset: Preset, id = preset.id) {
    setSelected(id);
    setDraft(preset);
    setSteps(initializeSteps(preset.processors));
    setMapping(preset.ams_mapping?.join(', ') ?? '');
    setError('');
    setStatus('');
  }

  useEffect(() => {
    const controller = new AbortController();
    const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(12_000)]);
    void api.presets(signal)
      .then((values) => {
        if (controller.signal.aborted) return;
        setPresets(values);
        if (values.length) open(values.find((preset) => preset.id === 'pla_balanced_stock') ?? values[0]);
      })
      .catch((cause) => { if (!controller.signal.aborted) setError(errorMessage(cause)); });
    void api.processors(signal)
      .then((values) => {
        if (!controller.signal.aborted) setDefinitions(values);
      })
      .catch(() => {
        // Processor steps can still be inspected and edited as JSON.
      });
    return () => controller.abort();
  }, []);

  const builtIn = builtInPresets.has(selected);
  const duplicate = () => {
    if (draft) open({ ...draft, id: '', name: `${draft.name} (copy)` }, '');
  };

  async function save(event: FormEvent) {
    event.preventDefault();
    if (!draft || builtIn || busy) return;
    const amsMapping = mapping.trim() ? mapping.split(',').map((item) => item.trim()) : null;
    if (amsMapping?.some((item) => !/^-?\d+$/.test(item) || !Number.isSafeInteger(Number(item)))) {
      setError('Enter AMS mapping as comma-separated integers.');
      return;
    }
    const update: Preset = {
      ...draft,
      processors: steps.map(({ name, enabled, params }) => ({ name, enabled, params })),
      ams_mapping: amsMapping?.map(Number) ?? null,
    };
    setBusy(true);
    setError('');
    setStatus('');
    try {
      const saved = await (selected ? api.updatePreset(update) : api.createPreset(update));
      setPresets((values) => [...(values ?? []).filter((item) => item.id !== saved.id), saved].sort((a, b) => a.id.localeCompare(b.id)));
      open(saved);
      setStatus('Recipe saved.');
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    if (!selected || builtIn || busy) return;
    setBusy(true);
    setError('');
    try {
      await api.deletePreset(selected);
      const remaining = (presets ?? []).filter((item) => item.id !== selected);
      setPresets(remaining);
      open(remaining[0] ?? defaultPreset);
      setStatus('Recipe deleted.');
      setConfirmDelete(false);
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <PageTitle title="Print Recipes">Manage print profiles and inspect stock A1 mini startup and end G-code</PageTitle>
      {error && !confirmDelete && <Notice>{error}</Notice>}
      {status && <p className="status-message" role="status">{status}</p>}
      <div className="work-layout recipe-layout">
        <div className="panel-stack">
          <Panel
            tag="LIST"
            title="Presets"
            right={
              <button type="button" className="button button-compact" disabled={busy || !presets} onClick={() => open(defaultPreset)}>
                <Plus size={15} /> New
              </button>
            }
          >
            {presets === null && !error && <p className="panel-pad muted" role="status">Loading recipes…</p>}
            {presets?.length === 0 && <p className="panel-pad muted">No recipes saved.</p>}
            <ul className="preset-list">
              {presets?.map((preset) => (
                <li key={preset.id}>
                  <button type="button" aria-pressed={selected === preset.id} disabled={busy} onClick={() => open(preset)}>
                    <span>
                      {preset.name}
                      <small>{preset.filament.material} · {preset.layer_height_mm} mm</small>
                    </span>
                    {builtInPresets.has(preset.id) && <small className="mono stock-tag">STOCK</small>}
                  </button>
                </li>
              ))}
            </ul>
          </Panel>
          {draft && <StockPreview preset={draft} />}
        </div>
        {draft && (
          <Panel
            tag={builtIn ? 'READ ONLY' : 'EDIT'}
            title={builtIn ? draft.name : 'Recipe editor'}
            right={
              <div className="actions-wrap">
                {builtIn && <code className="panel-detail mono">{draft.id}</code>}
                <button className="button button-compact" type="button" disabled={busy} onClick={duplicate}>
                  <Copy size={14} /> Duplicate
                </button>
              </div>
            }
          >
            <form className="panel-pad form-stack" onSubmit={(event) => void save(event)}>
              {builtIn && (
                <p className="readonly-banner">
                  Built-in stock profile is locked. Click <strong>Duplicate</strong> to customize a copy.
                </p>
              )}
              <fieldset className="form-stack" disabled={builtIn || busy}>
                {!builtIn && (
                  <div className="form-grid">
                    <label>
                      Recipe name
                      <input required value={draft.name} onChange={(event) => setDraft({ ...draft, name: event.target.value })} />
                    </label>
                    <label>
                      Recipe ID
                      <input
                        className="mono"
                        required
                        readOnly={!!selected}
                        pattern="[a-z0-9][a-z0-9_\-]*"
                        value={draft.id}
                        onChange={(event) => setDraft({ ...draft, id: event.target.value })}
                        placeholder="my-a1-recipe"
                      />
                    </label>
                  </div>
                )}
                <label>
                  Description
                  <textarea value={draft.description} rows={2} onChange={(event) => setDraft({ ...draft, description: event.target.value })} />
                </label>
                <div className="form-grid form-grid-3">
                  <label>
                    Material
                    <input
                      required
                      value={draft.filament.material}
                      onChange={(event) => setDraft({ ...draft, filament: { ...draft.filament, material: event.target.value } })}
                    />
                  </label>
                  <label>
                    Layer height (mm)
                    <input
                      type="number"
                      required
                      min="0.001"
                      step="any"
                      value={Number.isNaN(draft.layer_height_mm) ? '' : draft.layer_height_mm}
                      onChange={(event) => setDraft({ ...draft, layer_height_mm: event.target.valueAsNumber })}
                    />
                  </label>
                  <label>
                    Filament color
                    <span className="color-picker-field">
                      <input
                        type="color"
                        aria-label="Filament color"
                        value={draft.filament.color}
                        onChange={(event) => setDraft({ ...draft, filament: { ...draft.filament, color: event.target.value } })}
                      />
                      <code className="mono">{draft.filament.color.toUpperCase()}</code>
                    </span>
                  </label>
                </div>
                <details className="recipe-section" open>
                  <summary>Thermal profile</summary>
                  <div className="form-grid">
                    {thermalFields.map(({ key, title, max, min }) => (
                      <label key={key}>
                        {title}
                        <input
                          type="number"
                          required
                          min={min ?? 0}
                          max={max}
                          step="any"
                          value={Number.isNaN(draft.thermal[key]) ? '' : draft.thermal[key]}
                          onChange={(event) => setDraft({ ...draft, thermal: { ...draft.thermal, [key]: event.target.valueAsNumber } })}
                        />
                      </label>
                    ))}
                  </div>
                </details>
                <details className="recipe-section">
                  <summary>Calibration</summary>
                  <CalibrationFields value={draft.calibration} onChange={(calibration) => setDraft({ ...draft, calibration })} />
                </details>
                <details className="recipe-section">
                  <summary>Processors</summary>
                  <ProcessorPipeline definitions={definitions} steps={steps} onChange={setSteps} />
                </details>
                <details className="recipe-section">
                  <summary>Advanced</summary>
                  <div className="form-stack">
                    <div className="form-grid">
                      <label>
                        Filament diameter (mm)
                        <input
                          type="number"
                          min="0.001"
                          step="any"
                          required
                          value={Number.isNaN(draft.filament.diameter_mm) ? '' : draft.filament.diameter_mm}
                          onChange={(event) => setDraft({ ...draft, filament: { ...draft.filament, diameter_mm: event.target.valueAsNumber } })}
                        />
                      </label>
                      <label>
                        Filament density (g/cm³)
                        <input
                          type="number"
                          min="0.001"
                          step="any"
                          required
                          value={Number.isNaN(draft.filament.density_g_cm3) ? '' : draft.filament.density_g_cm3}
                          onChange={(event) => setDraft({ ...draft, filament: { ...draft.filament, density_g_cm3: event.target.valueAsNumber } })}
                        />
                      </label>
                    </div>
                    <Toggle checked={draft.allow_nonplanar} onChange={(value) => setDraft({ ...draft, allow_nonplanar: value })}>
                      Allow non-planar extrusion
                    </Toggle>
                    <Toggle checked={draft.ams_enabled} onChange={(value) => setDraft({ ...draft, ams_enabled: value })}>
                      Enable AMS
                    </Toggle>
                    <label>
                      AMS mapping
                      <input className="mono" value={mapping} onChange={(event) => setMapping(event.target.value)} placeholder="0, 1, 2, 3" />
                    </label>
                    <label>
                      Custom start G-code
                      <textarea
                        className="mono"
                        rows={4}
                        value={draft.start_template ?? ''}
                        onChange={(event) => setDraft({ ...draft, start_template: event.target.value || null })}
                      />
                    </label>
                    <label>
                      Custom end G-code
                      <textarea
                        className="mono"
                        rows={4}
                        value={draft.end_template ?? ''}
                        onChange={(event) => setDraft({ ...draft, end_template: event.target.value || null })}
                      />
                    </label>
                  </div>
                </details>
              </fieldset>
              {!builtIn && (
                <div className="actions-wrap">
                  <button className="button button-primary" type="submit" disabled={busy}>
                    <Save size={15} /> Save recipe
                  </button>
                  {selected && (
                    <button
                      className="button button-danger-outline"
                      type="button"
                      disabled={busy}
                      onClick={() => { setError(''); setConfirmDelete(true); }}
                    >
                      <Trash2 size={15} /> Delete
                    </button>
                  )}
                </div>
              )}
            </form>
          </Panel>
        )}
      </div>
      {confirmDelete && (
        <Modal title="Delete recipe?" busy={busy} onClose={() => setConfirmDelete(false)}>
          <p>{draft?.name}</p>
          {error && <Notice>{error}</Notice>}
          <div className="modal-actions">
            <button className="button" type="button" disabled={busy} onClick={() => setConfirmDelete(false)}>Cancel</button>
            <button className="button button-danger" type="button" disabled={busy} onClick={() => void remove()}>Delete recipe</button>
          </div>
        </Modal>
      )}
    </>
  );
}
