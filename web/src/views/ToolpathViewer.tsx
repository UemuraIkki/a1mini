import { Box, Maximize2, Minus, Plus, RotateCcw, ScanLine } from 'lucide-react';
import { useEffect, useMemo, useRef, useState } from 'react';
import type { PointerEvent } from 'react';
import { api, errorMessage } from '../api/client';
import type { ToolpathLayer, ToolpathSegment } from '../types';
import { Notice } from '../ui';

type View = 'top' | 'iso';
type Color = 'feature_type' | 'temp' | 'nonplanar';
type Position = { x: number; y: number; zoom: number };
type FitBounds = { minX: number; maxX: number; minY: number; maxY: number; minZ: number; maxZ: number };

const origin: Position = { x: 0, y: 0, zoom: 1 };
const featureColors = ['#E05A00', '#0F8A47', '#3B6E8C', '#7A6855', '#2A7B6F', '#B45309'];

function computeBounds(layers: ToolpathLayer[]): FitBounds | null {
  let minX = Infinity;
  let maxX = -Infinity;
  let minY = Infinity;
  let maxY = -Infinity;
  let minZ = Infinity;
  let maxZ = -Infinity;
  for (const layer of layers) {
    for (const seg of layer.segments) {
      if (!seg.extruding) continue;
      if (seg.x1 < minX) minX = seg.x1;
      if (seg.x2 < minX) minX = seg.x2;
      if (seg.x1 > maxX) maxX = seg.x1;
      if (seg.x2 > maxX) maxX = seg.x2;
      if (seg.y1 < minY) minY = seg.y1;
      if (seg.y2 < minY) minY = seg.y2;
      if (seg.y1 > maxY) maxY = seg.y1;
      if (seg.y2 > maxY) maxY = seg.y2;
      if (seg.z1 < minZ) minZ = seg.z1;
      if (seg.z2 < minZ) minZ = seg.z2;
      if (seg.z1 > maxZ) maxZ = seg.z1;
      if (seg.z2 > maxZ) maxZ = seg.z2;
    }
  }
  if (!Number.isFinite(minX)) return null;
  return { minX, maxX, minY, maxY, minZ, maxZ };
}

function fitPositionFor(bounds: FitBounds | null, view: View, width: number, height: number): Position {
  if (!bounds || !width || !height) return origin;
  const cx = (bounds.minX + bounds.maxX) / 2;
  const cy = (bounds.minY + bounds.maxY) / 2;
  const cz = (bounds.minZ + bounds.maxZ) / 2;
  const spanX = Math.max(12, bounds.maxX - bounds.minX);
  const spanY = Math.max(12, bounds.maxY - bounds.minY);
  const spanZ = Math.max(4, bounds.maxZ - bounds.minZ);
  const baseScale = Math.min(width, height) / (view === 'iso' ? 285 : 230);

  if (view === 'top') {
    const desiredSpan = Math.max(spanX, spanY) * 1.65;
    const zoom = Math.max(1, Math.min(4.8, (Math.min(width, height) * 0.72) / (desiredSpan * baseScale)));
    const scale = baseScale * zoom;
    return {
      x: -(cx - 90) * scale,
      y: -(90 - cy) * scale,
      zoom,
    };
  }

  const isoSpanW = (spanX + spanY) * 0.71;
  const isoSpanH = (spanX + spanY) * 0.36 + spanZ * 1.45;
  const targetZoomW = (width * 0.62) / Math.max(1, isoSpanW * baseScale);
  const targetZoomH = (height * 0.58) / Math.max(1, isoSpanH * baseScale);
  const zoom = Math.max(1.1, Math.min(4.6, Math.min(targetZoomW, targetZoomH)));
  const scale = baseScale * zoom;
  const partScreenOffsetX = (cx - cy) * 0.71 * scale;
  const partScreenOffsetY = (cx + cy - 180) * 0.36 * scale - cz * 1.15 * scale;
  return {
    x: -partScreenOffsetX,
    y: height * 0.56 - (height * 0.64 + partScreenOffsetY),
    zoom,
  };
}

function segmentColor(segment: ToolpathSegment, mode: Color, colors: { travel: string; path: string; accent: string }) {
  if (!segment.extruding) return colors.travel;
  if (mode === 'nonplanar') return segment.nonplanar ? colors.accent : colors.path;
  if (mode === 'temp') {
    if (segment.temp <= 0) return colors.path;
    if (segment.temp < 180) return '#3B6E8C';
    if (segment.temp < 215) return '#0F8A47';
    if (segment.temp < 245) return '#E05A00';
    return '#C81E1E';
  }
  if (!segment.feature_type) return colors.path;
  let hash = 0;
  for (const char of segment.feature_type) hash = (hash * 31 + char.charCodeAt(0)) >>> 0;
  return featureColors[hash % featureColors.length];
}

function draw(
  canvas: HTMLCanvasElement,
  layers: ToolpathLayer[],
  last: number,
  view: View,
  mode: Color,
  position: Position,
) {
  const context = canvas.getContext('2d');
  const rect = canvas.getBoundingClientRect();
  if (!context || !rect.width || !rect.height) return;
  const ratio = Math.min(window.devicePixelRatio || 1, 2);
  canvas.width = Math.round(rect.width * ratio);
  canvas.height = Math.round(rect.height * ratio);
  context.scale(ratio, ratio);

  const css = getComputedStyle(canvas);
  const token = (key: string) => css.getPropertyValue(key).trim();
  const scale = (Math.min(rect.width, rect.height) * position.zoom) / (view === 'iso' ? 285 : 230);
  const project = (x: number, y: number, z = 0): [number, number] => {
    if (view === 'top') {
      return [
        rect.width / 2 + position.x + (x - 90) * scale,
        rect.height / 2 + position.y + (90 - y) * scale,
      ];
    }
    return [
      rect.width / 2 + position.x + (x - y) * 0.71 * scale,
      rect.height * 0.64 + position.y + (x + y - 180) * 0.36 * scale - z * 1.15 * scale,
    ];
  };

  function line(a: [number, number], b: [number, number]) {
    context!.moveTo(...a);
    context!.lineTo(...b);
  }

  // Build plate subtle grid
  context.strokeStyle = token('--border');
  context.lineWidth = 1;
  context.beginPath();
  for (let tick = 0; tick <= 180; tick += 10) {
    line(project(tick, 0), project(tick, 180));
    line(project(0, tick), project(180, tick));
  }
  context.stroke();

  // Build plate outer perimeter
  context.strokeStyle = token('--border-strong');
  context.lineWidth = 1.25;
  context.beginPath();
  line(project(0, 0), project(180, 0));
  line(project(180, 0), project(180, 180));
  line(project(180, 180), project(0, 180));
  line(project(0, 180), project(0, 0));
  context.stroke();

  // Origin axes (Z axis visible in isometric)
  if (view === 'iso') {
    context.strokeStyle = token('--accent');
    context.lineWidth = 1.5;
    context.beginPath();
    line(project(0, 0, 0), project(0, 0, 30));
    context.stroke();
  }

  context.fillStyle = token('--muted');
  context.font = '10px "IBM Plex Mono", monospace';
  const base = project(0, 0);
  const xEnd = project(180, 0);
  const yEnd = project(0, 180);
  context.fillText('0,0', base[0] + 4, base[1] + 13);
  context.fillText('X 180', xEnd[0] - 28, xEnd[1] + 13);
  context.fillText('Y 180', yEnd[0] + 4, yEnd[1] - 5);

  const colors = {
    travel: token('--border-strong'),
    path: token('--active'),
    accent: token('--accent'),
  };

  let currentStyle = '';
  for (let index = 0; index <= last && index < layers.length; index += 1) {
    const isTopLayer = index === last;
    for (const segment of layers[index].segments) {
      const style = isTopLayer && segment.extruding && mode === 'feature_type'
        ? colors.accent
        : segmentColor(segment, mode, colors);
      const opacity = segment.extruding
        ? isTopLayer
          ? 0.96
          : view === 'iso'
            ? 0.42 + (0.45 * index) / Math.max(1, last)
            : 0.34
        : 0.16;
      const width = segment.extruding ? (isTopLayer ? 1.8 : 1.25) : 0.65;
      const key = `${style}/${opacity.toFixed(2)}/${width}`;
      if (key !== currentStyle) {
        if (currentStyle) context.stroke();
        currentStyle = key;
        context.beginPath();
        context.strokeStyle = style;
        context.globalAlpha = opacity;
        context.lineWidth = width;
      }
      line(project(segment.x1, segment.y1, segment.z1), project(segment.x2, segment.y2, segment.z2));
    }
  }
  if (currentStyle) context.stroke();
  context.globalAlpha = 1;
}

export function ToolpathViewer({ jobId }: { jobId: string }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  const drag = useRef<{ x: number; y: number; position: Position } | null>(null);
  const [layers, setLayers] = useState<ToolpathLayer[]>([]);
  const [ready, setReady] = useState(false);
  const [error, setError] = useState('');
  const [view, setView] = useState<View>('iso');
  const [color, setColor] = useState<Color>('nonplanar');
  const [position, setPosition] = useState(origin);
  const [last, setLast] = useState(0);

  const bounds = useMemo(() => computeBounds(layers), [layers]);

  const applyFit = (nextView: View, nextBounds: FitBounds | null) => {
    const rect = canvas.current?.getBoundingClientRect();
    if (!rect || !rect.width || !rect.height) {
      setPosition(origin);
      return;
    }
    setPosition(fitPositionFor(nextBounds, nextView, rect.width, rect.height));
  };

  useEffect(() => {
    const controller = new AbortController();
    void api.toolpath(jobId, AbortSignal.any([controller.signal, AbortSignal.timeout(20_000)]))
      .then((data) => {
        if (controller.signal.aborted) return;
        const nextBounds = computeBounds(data);
        const hasNonplanar = data.some((layer) => layer.segments.some((seg) => seg.nonplanar));
        const initialView: View = data.length > 1 || hasNonplanar ? 'iso' : 'top';
        const initialColor: Color = hasNonplanar ? 'nonplanar' : 'feature_type';
        setLayers(data);
        setLast(Math.max(0, data.length - 1));
        setView(initialView);
        setColor(initialColor);
        setReady(true);
        requestAnimationFrame(() => applyFit(initialView, nextBounds));
      })
      .catch((cause) => { if (!controller.signal.aborted) setError(errorMessage(cause)); });
    return () => controller.abort();
  }, [jobId]);

  useEffect(() => {
    if (!canvas.current) return;
    const element = canvas.current;
    const paint = () => draw(element, layers, last, view, color, position);
    paint();
    const observer = new ResizeObserver(paint);
    const themeObserver = new MutationObserver(paint);
    observer.observe(element);
    themeObserver.observe(document.documentElement, { attributeFilter: ['data-theme'] });
    return () => {
      observer.disconnect();
      themeObserver.disconnect();
    };
  }, [layers, last, view, color, position]);

  useEffect(() => {
    if (!canvas.current) return;
    const element = canvas.current;
    const handleWheel = (event: WheelEvent) => {
      event.preventDefault();
      setPosition((value) => ({
        ...value,
        zoom: Math.max(0.5, Math.min(8, value.zoom * Math.exp(-event.deltaY * 0.002))),
      }));
    };
    element.addEventListener('wheel', handleWheel, { passive: false });
    return () => element.removeEventListener('wheel', handleWheel);
  }, []);

  const zoom = (amount: number) =>
    setPosition((value) => ({ ...value, zoom: Math.max(0.5, Math.min(8, value.zoom * amount)) }));

  const switchView = (value: View) => {
    setView(value);
    applyFit(value, bounds);
  };

  const start = (event: PointerEvent<HTMLCanvasElement>) => {
    if (!event.isPrimary || event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    drag.current = { x: event.clientX, y: event.clientY, position };
  };

  const pan = (event: PointerEvent<HTMLCanvasElement>) => {
    if (!drag.current || !event.isPrimary) return;
    const initial = drag.current;
    setPosition({
      ...initial.position,
      x: initial.position.x + event.clientX - initial.x,
      y: initial.position.y + event.clientY - initial.y,
    });
  };

  return (
    <div className="toolpath">
      {error && <Notice>{error}</Notice>}
      <div className="toolpath-toolbar">
        <div className="segmented" aria-label="Toolpath projection">
          <button className="button" type="button" aria-pressed={view === 'iso'} onClick={() => switchView('iso')}>
            <Box size={15} /> Isometric
          </button>
          <button className="button" type="button" aria-pressed={view === 'top'} onClick={() => switchView('top')}>
            <ScanLine size={15} /> Top down
          </button>
        </div>
        <select aria-label="Toolpath color mode" value={color} onChange={(event) => setColor(event.target.value as Color)}>
          <option value="nonplanar">Non-planar</option>
          <option value="feature_type">Feature type</option>
          <option value="temp">Temperature</option>
        </select>
      </div>
      <div className="canvas-stage">
        <canvas
          ref={canvas}
          tabIndex={0}
          aria-label="Toolpath canvas over 180 by 180 mm build plate. Drag or use arrow keys to pan."
          onPointerDown={start}
          onPointerMove={pan}
          onLostPointerCapture={() => { drag.current = null; }}
          onKeyDown={(event) => {
            const offsets: Record<string, [number, number]> = {
              ArrowLeft: [-12, 0],
              ArrowRight: [12, 0],
              ArrowUp: [0, -12],
              ArrowDown: [0, 12],
            };
            const offset = offsets[event.key];
            if (!offset) return;
            event.preventDefault();
            setPosition((value) => ({ ...value, x: value.x + offset[0], y: value.y + offset[1] }));
          }}
        />
        {bounds && (
          <div className="canvas-hud mono">
            Z {bounds.minZ.toFixed(2)}–{bounds.maxZ.toFixed(2)} mm · {layers.length} layers
          </div>
        )}
        <div className="canvas-controls">
          <button className="icon-button" type="button" title="Fit print" aria-label="Fit print to view" onClick={() => applyFit(view, bounds)}>
            <Maximize2 size={15} />
          </button>
          <button className="icon-button" type="button" title="Zoom in" aria-label="Zoom in" onClick={() => zoom(1.25)}>
            <Plus size={15} />
          </button>
          <button className="icon-button" type="button" title="Zoom out" aria-label="Zoom out" onClick={() => zoom(1 / 1.25)}>
            <Minus size={15} />
          </button>
          <button className="icon-button" type="button" title="Full 180 mm bed" aria-label="Reset to full bed" onClick={() => setPosition(origin)}>
            <RotateCcw size={14} />
          </button>
        </div>
        {!error && (!ready || layers.length === 0) && (
          <div className="canvas-empty" role="status">{ready ? 'No toolpath segments' : 'Loading toolpath…'}</div>
        )}
      </div>
      <div className="layer-control">
        <label htmlFor="toolpath-layer">Layer</label>
        <input
          id="toolpath-layer"
          type="range"
          min="0"
          max={Math.max(0, layers.length - 1)}
          value={last}
          disabled={layers.length < 2}
          onChange={(event) => setLast(event.target.valueAsNumber)}
        />
        <code className="mono">{layers[last] ? `#${layers[last].index + 1} / ${layers.length} · Z ${layers[last].z.toFixed(2)} mm` : '—'}</code>
      </div>
      {color === 'temp' && (
        <p className="muted legend-note">Nozzle temperature (°C) <span className="mono">&lt;180 Blue · 180–214 Green · 215–244 Orange · ≥245 Red</span></p>
      )}
      {color === 'nonplanar' && (
        <p className="muted legend-note">Orange strokes indicate non-planar Z-interpolated extrusion; green indicates planar paths.</p>
      )}
    </div>
  );
}
