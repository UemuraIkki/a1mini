import type {
  BuildJobResult, BuildOptions, CameraListResponse, ConnectionDiagnostics, ConnectionInput,
  DiscoveredPrinter, PlanarTraceInput, PlanarTracePlan, Preset, PrinterStatus, PrintSummary,
  ProcessorDefinition, PublicSettings, SampleKind, SDFile, SettingsInput, SlicerInfo, SpeedLevel,
  TemplatePreview, TextPathsResponse, TextPrintRequest, ToolpathLayer, TraceJobStatus,
} from '../types';

export class ApiError extends Error {
  constructor(public status: number, public data: unknown) {
    const detail = data && typeof data === 'object' && 'detail' in data ? data.detail : null;
    const validationMessage = Array.isArray(detail)
      ? detail.map((issue) => [issue?.loc?.join('.'), issue?.msg].filter(Boolean).join(' ')).join(' / ')
      : '';
    super(typeof detail === 'string' ? detail : validationMessage || `Request failed (HTTP ${status})`);
  }
}

async function request<T>(path: string, options: RequestInit = {}, acceptedStatus?: number): Promise<T> {
  const response = await fetch(`/api${path}`, {
    ...options,
    signal: options.signal ?? AbortSignal.timeout(20_000),
    cache: 'no-store',
  });
  if (response.status === 204) return undefined as T;
  const data: unknown = await response.json().catch(() => null);
  if (!response.ok && response.status !== acceptedStatus) throw new ApiError(response.status, data);
  if (data === null) throw new Error('Invalid JSON response from controller API.');
  return data as T;
}

function json(body: object, method = 'POST', signal?: AbortSignal): RequestInit {
  return { method, headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal };
}

const jobPath = (id: string) => `/jobs/${encodeURIComponent(id)}`;

export const api = {
  status: (signal?: AbortSignal) => request<PrinterStatus>('/status', { signal }),
  cameras: (signal?: AbortSignal) => request<CameraListResponse>('/cameras', { signal }),
  files: (path: string, signal?: AbortSignal) => request<SDFile[]>(`/files?${new URLSearchParams({ path })}`, { signal }),
  motion: (action: 'pause' | 'resume' | 'stop') => request<PrinterStatus>(`/control/${action}`, { method: 'POST' }),
  temperatures: (body: { nozzle_c: number } | { bed_c: number }) =>
    request<PrinterStatus>('/control/temperatures', json(body)),
  speed: (speed_level: SpeedLevel) => request<PrinterStatus>('/control/speed', json({ speed_level })),
  light: (on: boolean) => request<PrinterStatus>('/control/light', json({ on })),
  presets: (signal?: AbortSignal) => request<Preset[]>('/presets', { signal }),
  createPreset: (preset: Preset) => request<Preset>('/presets', json(preset)),
  updatePreset: (preset: Preset) => request<Preset>(`/presets/${encodeURIComponent(preset.id)}`, json(preset, 'PUT')),
  deletePreset: (id: string) => request<void>(`/presets/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  processors: (signal?: AbortSignal) => request<ProcessorDefinition[]>('/processors', { signal }),
  build(options: BuildOptions, source: string | File, direct: boolean) {
    const signal = AbortSignal.timeout(600_000);
    if (typeof source === 'string') {
      return request<BuildJobResult>('/jobs/build', json({ ...options, direct, gcode: source }, 'POST', signal));
    }
    const form = new FormData();
    form.set('file', source);
    form.set('options', JSON.stringify({ ...options, direct }));
    return request<BuildJobResult>('/jobs/build', { method: 'POST', body: form, signal });
  },
  sample: (kind: SampleKind, options: BuildOptions) =>
    request<BuildJobResult>('/jobs/sample', json({ ...options, kind }, 'POST', AbortSignal.timeout(120_000))),
  textPrint: (body: TextPrintRequest) =>
    request<BuildJobResult>('/jobs/text', json(body, 'POST', AbortSignal.timeout(120_000))),
  toolpath: (id: string, signal?: AbortSignal) => request<ToolpathLayer[]>(`${jobPath(id)}/toolpath`, { signal }),
  download: (id: string) => `/api${jobPath(id)}/download`,
  async printPreview(id: string) {
    const data = await request<PrintSummary>(
      `${jobPath(id)}/print`, json({ confirm_safety_checked: false }), 409,
    );
    if (data.status !== 'confirmation_required' || data.job_id !== id) {
      throw new Error('Could not load pre-print safety summary.');
    }
    return data;
  },
  print: (id: string) => request<PrintSummary>(
    `${jobPath(id)}/print`, json({ confirm_safety_checked: true }, 'POST', AbortSignal.timeout(120_000)), 422,
  ),
  templates: (preset: Preset, final_z: number, signal: AbortSignal) => request<TemplatePreview>(
    '/templates/preview', json({
      calibration: preset.calibration, thermal: preset.thermal, ams_enabled: preset.ams_enabled, final_z,
    }, 'POST', signal),
  ),
  settings: (signal?: AbortSignal) => request<PublicSettings>('/settings', { signal }),
  saveSettings: (body: Partial<SettingsInput>) => request<PublicSettings>('/settings', json(body, 'PUT')),
  connectionTest: (body: ConnectionInput) => request<ConnectionDiagnostics>('/connection/test', json(body)),
  discover: () => request<DiscoveredPrinter[]>('/connection/discover'),
  slicer: (signal?: AbortSignal) => request<SlicerInfo>('/slicer/info', { signal }),
  textPaths: (
    body: {
      text: string;
      char_height_mm: number;
      letter_spacing_ratio: number;
      line_spacing_ratio?: number;
      margin_mm?: number;
    },
    signal?: AbortSignal,
  ) => request<TextPathsResponse>('/motion/text-paths', json(body, 'POST', signal)),
  tracePreview: (body: PlanarTraceInput, signal?: AbortSignal) =>
    request<PlanarTracePlan>('/motion/trace/preview', json(body, 'POST', signal)),
  traceStart: (body: PlanarTraceInput & { confirm_safety_checked: boolean }) =>
    request<TraceJobStatus>('/motion/trace/start', json(body, 'POST')),
  traceStatus: (signal?: AbortSignal) => request<TraceJobStatus>('/motion/trace/status', { signal }),
  traceStop: () => request<TraceJobStatus>('/motion/trace/stop', { method: 'POST' }),
};

export function errorMessage(error: unknown): string {
  if (error instanceof Error && error.name === 'TimeoutError') return 'Request timed out.';
  return error instanceof Error ? error.message : 'Operation failed.';
}
