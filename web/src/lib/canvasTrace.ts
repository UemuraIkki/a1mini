import type { FallbackGlyph, PointXY } from '../types';

function perpendicularDistance(pt: PointXY, start: PointXY, end: PointXY): number {
  const dx = end[0] - start[0];
  const dy = end[1] - start[1];
  const len = Math.hypot(dx, dy);
  if (len < 1e-9) return Math.hypot(pt[0] - start[0], pt[1] - start[1]);
  return Math.abs(dy * pt[0] - dx * pt[1] + end[0] * start[1] - end[1] * start[0]) / len;
}

export function simplifyPoints(points: PointXY[], toleranceMm: number): PointXY[] {
  if (points.length <= 2 || toleranceMm <= 0) return points;
  const keep = new Uint8Array(points.length);
  keep[0] = 1;
  keep[points.length - 1] = 1;
  const stack: [number, number][] = [[0, points.length - 1]];
  while (stack.length > 0) {
    const [startIdx, endIdx] = stack.pop()!;
    if (endIdx - startIdx <= 1) continue;
    let maxDist = -1;
    let maxIdx = -1;
    for (let i = startIdx + 1; i < endIdx; i += 1) {
      const dist = perpendicularDistance(points[i], points[startIdx], points[endIdx]);
      if (dist > maxDist) {
        maxDist = dist;
        maxIdx = i;
      }
    }
    if (maxDist > toleranceMm && maxIdx !== -1) {
      keep[maxIdx] = 1;
      stack.push([startIdx, maxIdx], [maxIdx, endIdx]);
    }
  }
  return points.filter((_, idx) => keep[idx] === 1);
}

export function estimateStrokeLength(strokes: PointXY[][]): number {
  let total = 0;
  for (const stroke of strokes) {
    for (let i = 1; i < stroke.length; i += 1) {
      total += Math.hypot(stroke[i][0] - stroke[i - 1][0], stroke[i][1] - stroke[i - 1][1]);
    }
  }
  return total;
}

type Segment = [[number, number], [number, number]];

const CELL_SEGMENTS: Record<number, Segment[]> = {
  0: [],
  1: [[[0, 0.5], [0.5, 1]]],
  2: [[[0.5, 1], [1, 0.5]]],
  3: [[[0, 0.5], [1, 0.5]]],
  4: [[[0.5, 0], [1, 0.5]]],
  5: [[[0, 0.5], [0.5, 0]], [[0.5, 1], [1, 0.5]]],
  6: [[[0.5, 0], [0.5, 1]]],
  7: [[[0, 0.5], [0.5, 0]]],
  8: [[[0, 0.5], [0.5, 0]]],
  9: [[[0.5, 0], [0.5, 1]]],
  10: [[[0, 0.5], [0.5, 1]], [[0.5, 0], [1, 0.5]]],
  11: [[[0.5, 0], [1, 0.5]]],
  12: [[[0, 0.5], [1, 0.5]]],
  13: [[[0.5, 1], [1, 0.5]]],
  14: [[[0, 0.5], [0.5, 1]]],
  15: [],
};

function pointKey(pt: [number, number]): string {
  return `${Math.round(pt[0] * 2)},${Math.round(pt[1] * 2)}`;
}

function chainSegments(segments: Segment[]): [number, number][][] {
  if (segments.length === 0) return [];
  const unused = new Set<number>(segments.map((_, idx) => idx));
  const byEndpoint = new Map<string, number[]>();

  const register = (key: string, idx: number) => {
    const list = byEndpoint.get(key);
    if (list) list.push(idx);
    else byEndpoint.set(key, [idx]);
  };

  segments.forEach(([a, b], idx) => {
    register(pointKey(a), idx);
    register(pointKey(b), idx);
  });

  const polylines: [number, number][][] = [];
  for (let startIdx = 0; startIdx < segments.length; startIdx += 1) {
    if (!unused.has(startIdx)) continue;
    unused.delete(startIdx);
    const poly: [number, number][] = [segments[startIdx][0], segments[startIdx][1]];

    const extend = (atEnd: boolean) => {
      while (true) {
        const tip = atEnd ? poly[poly.length - 1] : poly[0];
        const candidates = byEndpoint.get(pointKey(tip)) ?? [];
        let matched = false;
        for (const cand of candidates) {
          if (!unused.has(cand)) continue;
          const [a, b] = segments[cand];
          unused.delete(cand);
          const nextPt = pointKey(a) === pointKey(tip) ? b : a;
          if (atEnd) poly.push(nextPt);
          else poly.unshift(nextPt);
          matched = true;
          break;
        }
        if (!matched) break;
      }
    };

    extend(true);
    extend(false);
    if (poly.length >= 3) polylines.push(poly);
  }
  return polylines;
}

/**
 * Extract contour polylines for Kanji or symbols absent from the built-in vector font
 * by rendering onto an offscreen canvas and running Marching Squares.
 */
export function traceFallbackGlyphs(glyphs: FallbackGlyph[]): PointXY[][] {
  if (glyphs.length === 0 || typeof document === 'undefined') return [];
  const size = 72;
  const canvas = document.createElement('canvas');
  canvas.width = size;
  canvas.height = size;
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  if (!ctx) return [];

  const result: PointXY[][] = [];

  for (const glyph of glyphs) {
    ctx.clearRect(0, 0, size, size);
    ctx.fillStyle = '#000000';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.font = '600 54px "IBM Plex Sans JP", "Hiragino Sans", "Yu Gothic", sans-serif';
    ctx.fillText(glyph.char, size / 2, size * 0.52);

    const { data } = ctx.getImageData(0, 0, size, size);
    const inside = (x: number, y: number): number => {
      if (x <= 0 || y <= 0 || x >= size - 1 || y >= size - 1) return 0;
      return data[(y * size + x) * 4 + 3] >= 120 ? 1 : 0;
    };

    const segments: Segment[] = [];
    for (let y = 0; y < size - 1; y += 1) {
      for (let x = 0; x < size - 1; x += 1) {
        const mask =
          (inside(x, y) << 3) |
          (inside(x + 1, y) << 2) |
          (inside(x + 1, y + 1) << 1) |
          inside(x, y + 1);
        for (const [a, b] of CELL_SEGMENTS[mask]) {
          segments.push([
            [x + a[0], y + a[1]],
            [x + b[0], y + b[1]],
          ]);
        }
      }
    }

    const chains = chainSegments(segments);
    const tol = Math.max(0.2, Math.min(0.45, glyph.height * 0.015));
    for (const chain of chains) {
      const mapped: PointXY[] = chain.map(([px, py]) => [
        Number(Math.min(180, Math.max(0, glyph.x + (px / size) * glyph.width)).toFixed(2)),
        Number(Math.min(180, Math.max(0, glyph.y + (1 - py / size) * glyph.height)).toFixed(2)),
      ]);
      const simplified = simplifyPoints(mapped, tol);
      if (simplified.length >= 2) result.push(simplified);
    }
  }
  return result;
}
