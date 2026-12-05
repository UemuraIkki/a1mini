import { Layers3, PenTool, Play, RotateCcw, Square, Trash2, Type } from 'lucide-react';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import type { PointerEvent as ReactPointerEvent } from 'react';
import { api, errorMessage } from '../api/client';
import { estimateStrokeLength, simplifyPoints, traceFallbackGlyphs } from '../lib/canvasTrace';
import type { Mode, PlanarTracePlan, PointXY, TraceJobStatus } from '../types';
import { Notice, PageTitle, Panel, Toggle } from '../ui';

const BED_MM = 180;
const BED_PADDING_MM = 10;

function clampBed(value: number): number {
  return Number(Math.min(BED_MM, Math.max(0, value)).toFixed(2));
}

function positionAtProgress(strokes: PointXY[][], progress: number): PointXY | null {
  if (strokes.length === 0) return null;
  const segments: { from: PointXY; to: PointXY; len: number }[] = [];
  let total = 0;
  for (const stroke of strokes) {
    for (let i = 1; i < stroke.length; i += 1) {
      const len = Math.hypot(stroke[i][0] - stroke[i - 1][0], stroke[i][1] - stroke[i - 1][1]);
      if (len > 0) {
        segments.push({ from: stroke[i - 1], to: stroke[i], len });
        total += len;
      }
    }
  }
  if (segments.length === 0 || total === 0) return strokes[0]?.[0] ?? null;
  const target = Math.min(total, Math.max(0, progress * total));
  let walked = 0;
  for (const seg of segments) {
    if (walked + seg.len >= target) {
      const t = (target - walked) / seg.len;
      return [
        seg.from[0] + (seg.to[0] - seg.from[0]) * t,
        seg.from[1] + (seg.to[1] - seg.from[1]) * t,
      ];
    }
    walked += seg.len;
  }
  return segments[segments.length - 1].to;
}

export function TraceView({
  mode,
  connected,
  onNavigate,
}: {
  mode?: Mode;
  connected: boolean;
  onNavigate?: (path: string) => void;
}) {
  const [inputMode, setInputMode] = useState<'draw' | 'text'>('draw');
  const [drawStrokes, setDrawStrokes] = useState<PointXY[][]>([]);
  const [textInput, setTextInput] = useState('A1mini');
  const [charHeightMm, setCharHeightMm] = useState(26);
  const [letterSpacing, setLetterSpacing] = useState(0.22);
  const [textStrokes, setTextStrokes] = useState<PointXY[][]>([]);
  const [hasFallbackKanji, setHasFallbackKanji] = useState(false);

  const [drawSpeedMmS, setDrawSpeedMmS] = useState(40);
  const [travelSpeedMmS, setTravelSpeedMmS] = useState(80);
  const [simplifyMm, setSimplifyMm] = useState(0.6);
  const [homeXy, setHomeXy] = useState(true);
  const [returnToCenter, setReturnToCenter] = useState(false);
  const [safetyChecked, setSafetyChecked] = useState(false);

  const [plan, setPlan] = useState<PlanarTracePlan | null>(null);
  const [traceStatus, setTraceStatus] = useState<TraceJobStatus | null>(null);
  const [simPlaying, setSimPlaying] = useState(false);
  const [simHead, setSimHead] = useState<PointXY | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');

  const canvasRef = useRef<HTMLCanvasElement>(null);
  const activeStrokeRef = useRef<PointXY[] | null>(null);
  const drawingPointerRef = useRef<number | null>(null);
  const [liveDrawingTick, setLiveDrawingTick] = useState(0);

  const activeStrokes = useMemo(
    () => (inputMode === 'draw' ? drawStrokes : textStrokes),
    [inputMode, drawStrokes, textStrokes],
  );
  const isRunning = traceStatus?.state === 'running';

  // Fetch initial / running trace status on mount and while running
  useEffect(() => {
    let active = true;
    const poll = () => {
      const controller = new AbortController();
      void api.traceStatus(controller.signal)
        .then((next) => {
          if (!active) return;
          setTraceStatus(next);
          if (next.state === 'completed') {
            setNotice('XY軌跡の実行が完了しました（Z軸移動なし）。');
          }
        })
        .catch(() => {
          // Status polling will retry cleanly while running
        });
      return () => controller.abort();
    };
    const cleanup = poll();
    if (!isRunning) return () => { active = false; cleanup(); };
    const timer = window.setInterval(poll, 350);
    return () => {
      active = false;
      cleanup();
      window.clearInterval(timer);
    };
  }, [isRunning]);

  // Compile text -> single-stroke + Kanji Marching Squares outlines whenever text settings change
  useEffect(() => {
    if (inputMode !== 'text') return;
    if (!textInput.trim()) {
      setTextStrokes([]);
      setHasFallbackKanji(false);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void api
        .textPaths(
          { text: textInput, char_height_mm: charHeightMm, letter_spacing_ratio: letterSpacing },
          controller.signal,
        )
        .then((res) => {
          const fallback = traceFallbackGlyphs(res.fallback_glyphs);
          setHasFallbackKanji(res.fallback_glyphs.length > 0);
          setTextStrokes([...res.strokes, ...fallback]);
          setError('');
        })
        .catch((cause) => {
          if (!controller.signal.aborted) setError(errorMessage(cause));
        });
    }, 120);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [inputMode, textInput, charHeightMm, letterSpacing]);

  // Compile exact Zero-Z planar trace plan whenever strokes or speed parameters change
  useEffect(() => {
    if (activeStrokes.length === 0) {
      setPlan(null);
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => {
      void api
        .tracePreview(
          {
            strokes: activeStrokes,
            draw_speed_mm_s: drawSpeedMmS,
            travel_speed_mm_s: travelSpeedMmS,
            simplify_mm: simplifyMm,
            home_xy: homeXy,
            return_to_center: returnToCenter,
          },
          controller.signal,
        )
        .then((compiled) => {
          setPlan(compiled);
          setError('');
        })
        .catch((cause) => {
          if (!controller.signal.aborted) {
            setPlan(null);
            setError(errorMessage(cause));
          }
        });
    }, 100);
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [activeStrokes, drawSpeedMmS, travelSpeedMmS, simplifyMm, homeXy, returnToCenter]);

  // Dry-run browser animation (simulates toolhead without moving hardware)
  useEffect(() => {
    if (!simPlaying || !plan || plan.strokes.length === 0) {
      if (!simPlaying) setSimHead(null);
      return;
    }
    const totalMs = Math.max(1200, Math.min(8000, plan.estimated_duration_s * 350));
    const start = performance.now();
    let raf = 0;
    const step = (now: number) => {
      const ratio = Math.min(1, (now - start) / totalMs);
      setSimHead(positionAtProgress(plan.strokes, ratio));
      if (ratio < 1) {
        raf = requestAnimationFrame(step);
      } else {
        setSimPlaying(false);
        setSimHead(null);
      }
    };
    raf = requestAnimationFrame(step);
    return () => cancelAnimationFrame(raf);
  }, [simPlaying, plan]);

  const drawCanvas = useCallback(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    if (rect.width < 10 || rect.height < 10) return;

    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const targetW = Math.round(rect.width * dpr);
    const targetH = Math.round(rect.height * dpr);
    if (canvas.width !== targetW || canvas.height !== targetH) {
      canvas.width = targetW;
      canvas.height = targetH;
    }

    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    const styles = getComputedStyle(document.documentElement);
    const tok = (name: string, fallback: string) => styles.getPropertyValue(name).trim() || fallback;

    const size = Math.min(rect.width, rect.height);
    const mmToPx = (mm: number) => (mm / BED_MM) * size;
    const bedToCanvas = (pt: PointXY): [number, number] => [
      mmToPx(pt[0]),
      size - mmToPx(pt[1]),
    ];

    ctx.save();
    ctx.scale(dpr, dpr);

    // Background bed surface
    ctx.fillStyle = tok('--page', '#F4F4F0');
    ctx.fillRect(0, 0, size, size);

    // 10mm minor and 30mm major grid
    for (let mm = 10; mm < BED_MM; mm += 10) {
      const p = mmToPx(mm);
      const isMajor = mm % 30 === 0;
      ctx.strokeStyle = isMajor ? tok('--border-strong', '#87897E') + '55' : tok('--border', '#D6D7CE');
      ctx.lineWidth = isMajor ? 1 : 0.65;
      ctx.beginPath();
      ctx.moveTo(p, 0);
      ctx.lineTo(p, size);
      ctx.moveTo(0, p);
      ctx.lineTo(size, p);
      ctx.stroke();
    }

    // Safe inner margin box (10..170 mm)
    const pad = mmToPx(BED_PADDING_MM);
    ctx.strokeStyle = tok('--border-strong', '#87897E') + '77';
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.strokeRect(pad, pad, size - pad * 2, size - pad * 2);
    ctx.setLineDash([]);

    // Bed center crosshairs (90, 90)
    const [cx, cy] = bedToCanvas([90, 90]);
    ctx.strokeStyle = tok('--border-strong', '#87897E');
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(cx - 7, cy);
    ctx.lineTo(cx + 7, cy);
    ctx.moveTo(cx, cy - 7);
    ctx.lineTo(cx, cy + 7);
    ctx.stroke();

    // Axis corner hints
    ctx.fillStyle = tok('--muted', '#62645C');
    ctx.font = '600 10px "IBM Plex Mono", monospace';
    ctx.fillText('0,0', 6, size - 6);
    ctx.fillText('180,180', size - 48, 14);

    // Choose strokes to render (compiled if available, else raw + live active stroke)
    const rendered = plan && !activeStrokeRef.current ? plan.strokes : activeStrokes;
    const allStrokes = activeStrokeRef.current ? [...rendered, activeStrokeRef.current] : rendered;

    // Rapid XY travel lines (dashed)
    if (allStrokes.length > 0) {
      ctx.strokeStyle = tok('--border-strong', '#87897E');
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 4]);
      let prev: PointXY = homeXy ? [0, 0] : [90, 90];
      ctx.beginPath();
      for (const stroke of allStrokes) {
        if (stroke.length === 0) continue;
        const [x1, y1] = bedToCanvas(prev);
        const [x2, y2] = bedToCanvas(stroke[0]);
        ctx.moveTo(x1, y1);
        ctx.lineTo(x2, y2);
        prev = stroke[stroke.length - 1];
      }
      ctx.stroke();
      ctx.setLineDash([]);
    }

    // Active XY trajectory strokes
    ctx.strokeStyle = tok('--accent', '#E05A00');
    ctx.lineWidth = 2.4;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    for (const stroke of allStrokes) {
      if (stroke.length < 2) continue;
      ctx.beginPath();
      const [sx, sy] = bedToCanvas(stroke[0]);
      ctx.moveTo(sx, sy);
      for (let i = 1; i < stroke.length; i += 1) {
        const [px, py] = bedToCanvas(stroke[i]);
        ctx.lineTo(px, py);
      }
      ctx.stroke();
    }

    // Start marker on stroke 1
    if (allStrokes[0]?.[0]) {
      const [sx, sy] = bedToCanvas(allStrokes[0][0]);
      ctx.fillStyle = tok('--active', '#0F8A47');
      ctx.beginPath();
      ctx.arc(sx, sy, 4.5, 0, Math.PI * 2);
      ctx.fill();
    }

    // Playhead: live printer position while running, or browser preview animation
    const headPt: PointXY | null = isRunning && traceStatus
      ? [traceStatus.current_x, traceStatus.current_y]
      : simHead;
    if (headPt) {
      const [hx, hy] = bedToCanvas(headPt);
      ctx.strokeStyle = tok('--ink', '#181816');
      ctx.fillStyle = tok('--active', '#0F8A47');
      ctx.lineWidth = 2;
      ctx.beginPath();
      ctx.arc(hx, hy, 7, 0, Math.PI * 2);
      ctx.fill();
      ctx.stroke();
    }

    ctx.restore();
  }, [activeStrokes, plan, homeXy, isRunning, traceStatus, simHead, liveDrawingTick]);

  useEffect(() => {
    drawCanvas();
  }, [drawCanvas]);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const observer = new ResizeObserver(() => drawCanvas());
    observer.observe(canvas);
    return () => observer.disconnect();
  }, [drawCanvas]);

  const eventToBed = (event: ReactPointerEvent<HTMLCanvasElement>): PointXY => {
    const rect = event.currentTarget.getBoundingClientRect();
    const rx = (event.clientX - rect.left) / Math.max(rect.width, 1);
    const ry = 1 - (event.clientY - rect.top) / Math.max(rect.height, 1);
    return [clampBed(rx * BED_MM), clampBed(ry * BED_MM)];
  };

  const onPointerDown = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (inputMode !== 'draw' || isRunning || event.button > 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    drawingPointerRef.current = event.pointerId;
    const pt = eventToBed(event);
    activeStrokeRef.current = [pt];
    setSimPlaying(false);
    setNotice('');
    setLiveDrawingTick((n) => n + 1);
  };

  const onPointerMove = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (drawingPointerRef.current !== event.pointerId || !activeStrokeRef.current) return;
    const pt = eventToBed(event);
    const cur = activeStrokeRef.current;
    const last = cur[cur.length - 1];
    if (Math.hypot(pt[0] - last[0], pt[1] - last[1]) >= 0.45) {
      cur.push(pt);
      setLiveDrawingTick((n) => n + 1);
    }
  };

  const finishPointerStroke = (event: ReactPointerEvent<HTMLCanvasElement>) => {
    if (drawingPointerRef.current !== event.pointerId) return;
    drawingPointerRef.current = null;
    const finished = activeStrokeRef.current;
    activeStrokeRef.current = null;
    if (finished && finished.length >= 2) {
      const simplified = simplifyPoints(finished, 0.25);
      if (simplified.length >= 2) {
        setDrawStrokes((prev) => [...prev, simplified]);
      }
    }
    setLiveDrawingTick((n) => n + 1);
  };

  const startTrace = async () => {
    if (!plan || isRunning || busy) return;
    if (mode === 'lan' && !safetyChecked) return;
    setBusy(true);
    setError('');
    setNotice('');
    setSimPlaying(false);
    try {
      const status = await api.traceStart({
        strokes: activeStrokes,
        draw_speed_mm_s: drawSpeedMmS,
        travel_speed_mm_s: travelSpeedMmS,
        simplify_mm: simplifyMm,
        home_xy: homeXy,
        return_to_center: returnToCenter,
        confirm_safety_checked: mode === 'lan' ? safetyChecked : true,
      });
      setTraceStatus(status);
      setNotice(
        status.mode === 'lan'
          ? '実機 A1 mini へ平面 XY 移動を開始しました（Z軸移動なし）。'
          : 'モックプリンターで XY 軌跡シミュレーションを開始しました。',
      );
    } catch (cause) {
      setError(errorMessage(cause));
    } finally {
      setBusy(false);
    }
  };

  const stopTrace = async () => {
    setError('');
    try {
      const stopped = await api.traceStop();
      setTraceStatus(stopped);
      setNotice('XY 軌跡移動を停止しました。');
    } catch (cause) {
      setError(errorMessage(cause));
    }
  };

  const liveLengthMm = estimateStrokeLength(activeStrokes);

  return (
    <div className="trace-page">
      <PageTitle
        title="Planar XY Trace"
        right={(
          <span className="trace-badge mono">
            Z-AXIS LOCKED · XY ONLY · NO HEAT · NO EXTRUDE
          </span>
        )}
      >
        手描きイラストや文字入力の軌跡そのままに A1 mini のヘッドを平面移動させます（Z軸の上下運動なし）。
      </PageTitle>

      {error && <Notice>{error}</Notice>}
      {notice && <p className="status-message" role="status">{notice}</p>}

      <div className="work-layout trace-layout">
        <Panel
          title="180 × 180 mm XY Bed Canvas"
          tag={inputMode === 'draw' ? 'SKETCH' : 'TEXT'}
          right={(
            <div className="segmented" role="group" aria-label="入力モード">
              <button
                type="button"
                className="button button-compact"
                aria-pressed={inputMode === 'draw'}
                onClick={() => setInputMode('draw')}
              >
                <PenTool size={14} /> 手描き
              </button>
              <button
                type="button"
                className="button button-compact"
                aria-pressed={inputMode === 'text'}
                onClick={() => setInputMode('text')}
              >
                <Type size={14} /> 文字入力
              </button>
            </div>
          )}
        >
          <div className="trace-canvas-wrap">
            {inputMode === 'text' && (
              <div className="trace-text-controls form-stack">
                <div className="trace-text-top">
                  <label>
                    <span>なぞる文字（英数字・ひらがな・カタカナ・漢字・複数行）</span>
                    <textarea
                      rows={2}
                      maxLength={200}
                      placeholder="例: A1mini / こんにちは / テスト"
                      value={textInput}
                      onChange={(event) => setTextInput(event.target.value)}
                    />
                  </label>
                  <div className="trace-presets">
                    {['A1mini', 'こんにちは', 'テスト', '★ OK ★'].map((sample) => (
                      <button
                        key={sample}
                        type="button"
                        className="button button-compact"
                        onClick={() => setTextInput(sample)}
                      >
                        {sample}
                      </button>
                    ))}
                  </div>
                </div>
                <div className="form-grid">
                  <label>
                    文字サイズ ({charHeightMm} mm)
                    <input
                      type="range"
                      min={10}
                      max={60}
                      step={2}
                      value={charHeightMm}
                      onChange={(event) => setCharHeightMm(event.target.valueAsNumber)}
                    />
                  </label>
                  <label>
                    文字間隔 ({letterSpacing.toFixed(2)})
                    <input
                      type="range"
                      min={0.05}
                      max={0.6}
                      step={0.05}
                      value={letterSpacing}
                      onChange={(event) => setLetterSpacing(event.target.valueAsNumber)}
                    />
                  </label>
                </div>
                <div className="actions-wrap">
                  <button
                    type="button"
                    className="button button-compact"
                    disabled={textStrokes.length === 0 || isRunning}
                    onClick={() => {
                      setDrawStrokes((prev) => [...prev, ...textStrokes]);
                      setInputMode('draw');
                      setNotice('文字軌跡を手描きキャンバスへ追加しました。続けて線を書き足せます。');
                    }}
                  >
                    手描きキャンバスへ追加して追記
                  </button>
                  {onNavigate && (
                    <button
                      type="button"
                      className="button button-compact"
                      disabled={!textInput.trim()}
                      onClick={() => {
                        const params = new URLSearchParams({
                          source: 'text',
                          text: textInput,
                          size: String(charHeightMm),
                        });
                        onNavigate(`/composer?${params.toString()}`);
                      }}
                    >
                      <Layers3 size={14} /> この文字を3D印刷する
                    </button>
                  )}
                  {hasFallbackKanji && (
                    <span className="muted" style={{ fontSize: '12px' }}>
                      漢字・特殊文字はアウトライン輪郭を自動抽出して軌跡化しています
                    </span>
                  )}
                </div>
              </div>
            )}

            <div className="trace-canvas-frame">
              <canvas
                ref={canvasRef}
                className={inputMode === 'draw' ? 'trace-canvas is-drawable' : 'trace-canvas'}
                aria-label="A1 mini 180x180 mm XY trajectory canvas"
                onPointerDown={onPointerDown}
                onPointerMove={onPointerMove}
                onPointerUp={finishPointerStroke}
                onPointerCancel={finishPointerStroke}
              />
              {activeStrokes.length === 0 && liveDrawingTick >= 0 && !activeStrokeRef.current && (
                <div className="canvas-empty">
                  <span>
                    {inputMode === 'draw'
                      ? 'ここを指やマウスでなぞって線を描いてください（原点 0,0 は左手前）'
                      : '上の入力欄に文字を入れるとここに軌跡が表示されます'}
                  </span>
                </div>
              )}
            </div>

            <div className="trace-toolbar">
              <div className="actions-wrap">
                {inputMode === 'draw' && (
                  <>
                    <button
                      type="button"
                      className="button button-compact"
                      disabled={drawStrokes.length === 0 || isRunning}
                      onClick={() => setDrawStrokes((prev) => prev.slice(0, -1))}
                    >
                      <RotateCcw size={14} /> 1画戻す
                    </button>
                    <button
                      type="button"
                      className="button button-compact"
                      disabled={drawStrokes.length === 0 || isRunning}
                      onClick={() => {
                        setDrawStrokes([]);
                        setSimPlaying(false);
                      }}
                    >
                      <Trash2 size={14} /> 全消去
                    </button>
                  </>
                )}
                <button
                  type="button"
                  className="button button-compact"
                  disabled={!plan || plan.strokes.length === 0 || isRunning}
                  onClick={() => setSimPlaying((playing) => !playing)}
                >
                  <Play size={14} /> {simPlaying ? 'プレビュー停止' : '軌道プレビュー再生'}
                </button>
              </div>
              <span className="mono muted" style={{ fontSize: '11.5px' }}>
                {activeStrokes.length} strokes · {Math.round(plan?.draw_distance_mm ?? liveLengthMm)} mm
              </span>
            </div>
          </div>
        </Panel>

        <div className="panel-stack">
          <Panel title="Zero-Z Motion Control" tag={mode?.toUpperCase() ?? 'CTRL'}>
            <div className="panel-pad form-stack">
              <Notice warning>
                <strong>Z軸上下なし（XY平面移動のみ）</strong>
                ノズル・ベッド加熱、フィラメント押出、Z軸ホーミングは一切行いません。
              </Notice>

              <div className="form-grid">
                <label>
                  描画移動速度 ({drawSpeedMmS} mm/s)
                  <input
                    type="range"
                    min={10}
                    max={150}
                    step={5}
                    value={drawSpeedMmS}
                    disabled={isRunning}
                    onChange={(event) => setDrawSpeedMmS(event.target.valueAsNumber)}
                  />
                </label>
                <label>
                  空走移動速度 ({travelSpeedMmS} mm/s)
                  <input
                    type="range"
                    min={20}
                    max={200}
                    step={5}
                    value={travelSpeedMmS}
                    disabled={isRunning}
                    onChange={(event) => setTravelSpeedMmS(event.target.valueAsNumber)}
                  />
                </label>
              </div>

              <label>
                軌跡の簡略化 ({simplifyMm.toFixed(1)} mm)
                <input
                  type="range"
                  min={0.1}
                  max={2.0}
                  step={0.1}
                  value={simplifyMm}
                  disabled={isRunning}
                  onChange={(event) => setSimplifyMm(event.target.valueAsNumber)}
                />
              </label>

              <Toggle
                checked={homeXy}
                disabled={isRunning}
                detail="開始前に G28 X Y を実行（Z軸は動かしません）"
                onChange={setHomeXy}
              >
                X/Y のみ原点復帰する
              </Toggle>

              <Toggle
                checked={returnToCenter}
                disabled={isRunning}
                detail="完了後にヘッドをベッド中央 (90, 90) へ退避"
                onChange={setReturnToCenter}
              >
                終了後に中央へ移動
              </Toggle>

              {plan && (
                <dl className="detail-list">
                  <div>
                    <dt>画数 / 点数</dt>
                    <dd className="mono">{plan.stroke_count} strokes / {plan.point_count} pts</dd>
                  </div>
                  <div>
                    <dt>移動距離</dt>
                    <dd className="mono">描画 {plan.draw_distance_mm} mm + 空走 {plan.travel_distance_mm} mm</dd>
                  </div>
                  <div>
                    <dt>推定所要時間</dt>
                    <dd className="mono">約 {plan.estimated_duration_s} 秒</dd>
                  </div>
                  <div>
                    <dt>XY 範囲</dt>
                    <dd className="mono">
                      X {plan.bounds_xy.x_min}–{plan.bounds_xy.x_max} · Y {plan.bounds_xy.y_min}–{plan.bounds_xy.y_max} mm
                    </dd>
                  </div>
                </dl>
              )}

              {traceStatus && traceStatus.state !== 'idle' && (
                <div className="trace-progress-box">
                  <div className="trace-progress-top">
                    <strong className="mono">{traceStatus.state.toUpperCase()}</strong>
                    <span className="mono">
                      X {traceStatus.current_x.toFixed(1)} · Y {traceStatus.current_y.toFixed(1)} · {traceStatus.progress_percent.toFixed(0)}%
                    </span>
                  </div>
                  <progress max={100} value={traceStatus.progress_percent} />
                </div>
              )}

              {mode === 'lan' && (
                <label className="confirmation-check">
                  <input
                    type="checkbox"
                    checked={safetyChecked}
                    disabled={isRunning}
                    onChange={(event) => setSafetyChecked(event.target.checked)}
                  />
                  <span>
                    現在の Z 高さのままでベッド上に干渉物がないことを確認しました（LAN 実機動作）
                  </span>
                </label>
              )}

              <div className="motion-actions">
                <button
                  type="button"
                  className="button button-primary"
                  disabled={
                    !plan ||
                    isRunning ||
                    busy ||
                    (mode === 'lan' && (!connected || !safetyChecked))
                  }
                  onClick={() => void startTrace()}
                >
                  <Play size={15} /> {busy ? '送信中…' : '軌跡通りに動かす'}
                </button>
                <button
                  type="button"
                  className="button button-danger"
                  disabled={!isRunning}
                  onClick={() => void stopTrace()}
                >
                  <Square size={15} /> 停止 (STOP)
                </button>
              </div>

              {mode === 'lan' && !connected && (
                <Notice>
                  プリンターが Offline のため送信できません。Settings で接続状態を確認してください。
                </Notice>
              )}

              {plan && (
                <details className="recipe-section">
                  <summary>生成 G-code を確認 ({plan.command_count} 行 · Zなし)</summary>
                  <pre className="code-output mono">{plan.gcode}</pre>
                </details>
              )}
            </div>
          </Panel>
        </div>
      </div>
    </div>
  );
}
