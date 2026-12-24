import {
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import { Loader2, MonitorOff, PauseCircle, WifiOff, ZoomIn, ZoomOut } from 'lucide-react';
import { clamp } from '../../lib/format';
import { streamStore } from '../../state/streamStore';

export type DesktopMode = 'touchpad' | 'screen' | 'view';
export type PlaceholderKind = 'paused' | 'offline' | 'connecting';

interface ScreenViewProps {
  mode: DesktopMode;
  /** Stream is requested and the app is connected to an online agent. */
  live: boolean;
  /** Input may be sent (connected + agent online + remote enabled). */
  enabled: boolean;
  sendInput: (payload: Record<string, unknown> & { kind: string }) => boolean;
  placeholderKind: PlaceholderKind | null;
  placeholderTitle: string;
  placeholderHint: string;
}

interface View {
  s: number;
  tx: number;
  ty: number;
}

interface Rect {
  x: number;
  y: number;
  w: number;
  h: number;
}

interface Size {
  w: number;
  h: number;
}

interface PointerInfo {
  x: number;
  y: number;
}

type Gesture =
  | { kind: 'none' }
  | { kind: 'pending'; id: number; startT: number }
  | { kind: 'pan'; id: number; lastX: number; lastY: number; startT: number; totalMove: number }
  | {
      kind: 'pinch';
      idA: number;
      idB: number;
      startDist: number;
      startMidX: number;
      startMidY: number;
      startView: View;
      startT: number;
      moved: boolean;
    }
  | { kind: 'drag'; id: number }
  | { kind: 'suppress' };

const MIN_SCALE = 1;
const MAX_SCALE = 4;
const TAP_MOVE = 8;
const TAP_MS = 350;
const DRAG_START_MOVE = 6;
const DRAG_START_MS = 150;

function clampView(view: View, vp: Size, base: Rect | null): View {
  const s = clamp(view.s, MIN_SCALE, MAX_SCALE);
  if (!base || vp.w <= 0 || vp.h <= 0) return { s: 1, tx: 0, ty: 0 };
  if (s <= 1.001) return { s: 1, tx: 0, ty: 0 };
  const axis = (t: number, start: number, size: number, vpSize: number): number => {
    const scaled = size * s;
    if (scaled >= vpSize) {
      const min = vpSize - (start + size) * s;
      const max = -start * s;
      return Math.min(max, Math.max(min, t));
    }
    return (vpSize - scaled) / 2 - start * s;
  };
  return { s, tx: axis(view.tx, base.x, base.w, vp.w), ty: axis(view.ty, base.y, base.h, vp.h) };
}

function sameView(a: View, b: View): boolean {
  return Math.abs(a.s - b.s) < 0.0005 && Math.abs(a.tx - b.tx) < 0.05 && Math.abs(a.ty - b.ty) < 0.05;
}

/**
 * Live desktop image with zoom/pan and pointer gestures.
 * - view / touchpad modes: pinch, pan (when zoomed), double-tap 1× ↔ 2×.
 * - screen mode ("Экран"): direct touch (tap = move+click, drag = hold+move, 2-finger tap = right click),
 *   pinch/pan still control the view.
 */
export const ScreenView = memo(function ScreenView({
  mode,
  live,
  enabled,
  sendInput,
  placeholderKind,
  placeholderTitle,
  placeholderHint,
}: ScreenViewProps) {
  const snapshot = useSyncExternalStore(streamStore.subscribe, streamStore.getSnapshot);
  const frame = snapshot.frame;

  const viewportRef = useRef<HTMLDivElement | null>(null);
  const baseRef = useRef<Rect | null>(null);
  const vpRef = useRef<Size>({ w: 0, h: 0 });
  const viewRef = useRef<View>({ s: 1, tx: 0, ty: 0 });
  const frameRef = useRef(frame);
  frameRef.current = frame;
  const modeRef = useRef(mode);
  modeRef.current = mode;
  const enabledRef = useRef(enabled);
  enabledRef.current = enabled;
  const sendRef = useRef(sendInput);
  sendRef.current = sendInput;

  const [vp, setVp] = useState<Size>({ w: 0, h: 0 });
  const [view, setView] = useState<View>({ s: 1, tx: 0, ty: 0 });
  const [decodeMs, setDecodeMs] = useState<number | null>(null);
  const [, setTick] = useState(0);

  const imgW = frame?.header.w ?? 0;
  const imgH = frame?.header.h ?? 0;

  const base = useMemo<Rect | null>(() => {
    if (!imgW || !imgH || vp.w <= 0 || vp.h <= 0) return null;
    const fit = Math.min(vp.w / imgW, vp.h / imgH);
    const w = imgW * fit;
    const h = imgH * fit;
    return { x: (vp.w - w) / 2, y: (vp.h - h) / 2, w, h };
  }, [imgW, imgH, vp.w, vp.h]);
  baseRef.current = base;
  vpRef.current = vp;

  /* ---- viewport measurement ---- */
  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;
    const measure = () => {
      const rect = el.getBoundingClientRect();
      const w = Math.round(rect.width);
      const h = Math.round(rect.height);
      setVp((prev) => (prev.w === w && prev.h === h ? prev : { w, h }));
    };
    measure();
    let observer: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      observer = new ResizeObserver(measure);
      observer.observe(el);
    }
    window.addEventListener('orientationchange', measure);
    window.addEventListener('resize', measure);
    return () => {
      observer?.disconnect();
      window.removeEventListener('orientationchange', measure);
      window.removeEventListener('resize', measure);
    };
  }, []);

  /* ---- keep the transform valid when the layout changes ---- */
  useEffect(() => {
    const next = clampView(viewRef.current, vp, base);
    if (!sameView(next, viewRef.current)) {
      viewRef.current = next;
      setView(next);
    }
  }, [vp, base]);

  const applyView = useCallback((next: View) => {
    const clamped = clampView(next, vpRef.current, baseRef.current);
    if (sameView(clamped, viewRef.current)) return;
    viewRef.current = clamped;
    setView(clamped);
  }, []);

  /* ---- gesture refs ---- */
  const pointersRef = useRef<Map<number, PointerInfo>>(new Map());
  const gestureRef = useRef<Gesture>({ kind: 'none' });
  const dragPosRef = useRef<{ x: number; y: number } | null>(null);
  const dragRafRef = useRef<number | null>(null);
  const lastTapRef = useRef<{ t: number; x: number; y: number }>({ t: 0, x: 0, y: 0 });
  const decodeUpdateRef = useRef(0);

  /* ---- live / staleness ---- */
  const liveSinceRef = useRef<number | null>(null);
  useEffect(() => {
    liveSinceRef.current = live ? performance.now() : null;
    if (!live) return;
    const timer = window.setInterval(() => setTick((value) => (value + 1) % 1000000), 1000);
    return () => window.clearInterval(timer);
  }, [live]);

  /* ---- native non-passive touch handlers (block mobile browser scroll / pinch-zoom) ---- */
  useEffect(() => {
    const el = viewportRef.current;
    if (!el) return;
    const prevent = (event: Event) => {
      if (event.cancelable) event.preventDefault();
    };
    el.addEventListener('touchmove', prevent, { passive: false });
    el.addEventListener('gesturestart', prevent, { passive: false } as AddEventListenerOptions);
    el.addEventListener('gesturechange', prevent, { passive: false } as AddEventListenerOptions);
    return () => {
      el.removeEventListener('touchmove', prevent);
      el.removeEventListener('gesturestart', prevent);
      el.removeEventListener('gesturechange', prevent);
    };
  }, []);

  /* ---- helpers ---- */
  const viewportPoint = useCallback((clientX: number, clientY: number) => {
    const el = viewportRef.current;
    if (!el) return { x: 0, y: 0 };
    const rect = el.getBoundingClientRect();
    return { x: clientX - rect.left, y: clientY - rect.top };
  }, []);

  /** Viewport px → normalized image coordinates (may be outside 0..1). */
  const toImageNorm = useCallback((px: number, py: number) => {
    const b = baseRef.current;
    if (!b) return null;
    const v = viewRef.current;
    const bx = (px - v.tx) / v.s;
    const by = (py - v.ty) / v.s;
    return { x: (bx - b.x) / b.w, y: (by - b.y) / b.h };
  }, []);

  const toClampedNorm = useCallback(
    (px: number, py: number) => {
      const norm = toImageNorm(px, py);
      if (!norm) return null;
      return { x: clamp(norm.x, 0, 1), y: clamp(norm.y, 0, 1) };
    },
    [toImageNorm],
  );

  const zoomAt = useCallback(
    (px: number, py: number, target: number) => {
      const v = viewRef.current;
      const s2 = clamp(target, MIN_SCALE, MAX_SCALE);
      const bx = (px - v.tx) / v.s;
      const by = (py - v.ty) / v.s;
      applyView({ s: s2, tx: px - s2 * bx, ty: py - s2 * by });
    },
    [applyView],
  );

  /** 1× ↔ 2× around the viewport centre — the always-visible zoom chip. */
  const toggleZoom = useCallback(() => {
    const v = viewRef.current;
    if (v.s > 1.05) {
      applyView({ s: 1, tx: 0, ty: 0 });
      return;
    }
    const size = vpRef.current;
    zoomAt(size.w / 2, size.h / 2, 2);
  }, [applyView, zoomAt]);

  const cancelDragFrame = useCallback(() => {
    if (dragRafRef.current !== null) {
      cancelAnimationFrame(dragRafRef.current);
      dragRafRef.current = null;
    }
  }, []);

  const scheduleDragMove = useCallback(() => {
    if (dragRafRef.current !== null) return;
    dragRafRef.current = requestAnimationFrame(() => {
      dragRafRef.current = null;
      const pos = dragPosRef.current;
      if (pos) sendRef.current({ kind: 'move_abs', x: pos.x, y: pos.y });
    });
  }, []);

  /* ---- release held mouse button if unmounted mid-drag ---- */
  useEffect(() => {
    return () => {
      if (dragRafRef.current !== null) cancelAnimationFrame(dragRafRef.current);
      if (gestureRef.current.kind === 'drag') {
        sendRef.current({ kind: 'button', button: 'left', action: 'up' });
      }
      pointersRef.current.clear();
      gestureRef.current = { kind: 'none' };
    };
  }, []);

  /* ---- pointer handlers ---- */
  const onPointerDown = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => {
      if (event.pointerType === 'mouse' && event.button !== 0) return;
      const el = viewportRef.current;
      if (!el) return;
      try {
        el.setPointerCapture(event.pointerId);
      } catch {
        /* ignore */
      }
      const pt = viewportPoint(event.clientX, event.clientY);
      const pointers = pointersRef.current;
      pointers.set(event.pointerId, pt);
      const count = pointers.size;
      const direct = modeRef.current === 'screen' && enabledRef.current;
      const now = performance.now();

      if (count === 1) {
        if (direct) {
          gestureRef.current = { kind: 'pending', id: event.pointerId, startT: now };
        } else {
          gestureRef.current = {
            kind: 'pan',
            id: event.pointerId,
            lastX: pt.x,
            lastY: pt.y,
            startT: now,
            totalMove: 0,
          };
        }
        return;
      }

      if (count === 2) {
        const gesture = gestureRef.current;
        if (gesture.kind === 'drag') {
          // Second finger interrupts a direct-touch drag: release the mouse button first.
          cancelDragFrame();
          dragPosRef.current = null;
          sendRef.current({ kind: 'button', button: 'left', action: 'up' });
        }
        const entries = Array.from(pointers.entries());
        const [idA, a] = entries[0];
        const [idB, b] = entries[1];
        const dist = Math.hypot(a.x - b.x, a.y - b.y);
        gestureRef.current = {
          kind: 'pinch',
          idA,
          idB,
          startDist: Math.max(1, dist),
          startMidX: (a.x + b.x) / 2,
          startMidY: (a.y + b.y) / 2,
          startView: viewRef.current,
          startT: now,
          moved: false,
        };
        return;
      }

      // 3+ pointers: ignore input but keep tracking so cleanup is correct.
    },
    [cancelDragFrame, viewportPoint],
  );

  const onPointerMove = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => {
      const pointers = pointersRef.current;
      const current = pointers.get(event.pointerId);
      if (!current) return;
      const pt = viewportPoint(event.clientX, event.clientY);
      current.x = pt.x;
      current.y = pt.y;
      const gesture = gestureRef.current;
      const direct = modeRef.current === 'screen' && enabledRef.current;

      switch (gesture.kind) {
        case 'pending': {
          if (gesture.id !== event.pointerId) return;
          if (!direct) return;
          const info = pendingStartRef.current;
          if (!info) return;
          const dist = Math.hypot(pt.x - info.x, pt.y - info.y);
          const elapsed = performance.now() - gesture.startT;
          if (dist > DRAG_START_MOVE || elapsed > DRAG_START_MS) {
            const norm = toClampedNorm(pt.x, pt.y);
            if (norm) {
              sendRef.current({ kind: 'move_abs', x: norm.x, y: norm.y });
              sendRef.current({ kind: 'button', button: 'left', action: 'down' });
              dragPosRef.current = norm;
              gestureRef.current = { kind: 'drag', id: event.pointerId };
            } else {
              gestureRef.current = { kind: 'none' };
            }
          }
          return;
        }
        case 'drag': {
          if (gesture.id !== event.pointerId) return;
          const norm = toClampedNorm(pt.x, pt.y);
          if (norm) {
            dragPosRef.current = norm;
            scheduleDragMove();
          }
          return;
        }
        case 'pan': {
          if (gesture.id !== event.pointerId) return;
          const dx = pt.x - gesture.lastX;
          const dy = pt.y - gesture.lastY;
          gesture.lastX = pt.x;
          gesture.lastY = pt.y;
          gesture.totalMove += Math.abs(dx) + Math.abs(dy);
          const v = viewRef.current;
          if (v.s > 1.001) applyView({ s: v.s, tx: v.tx + dx, ty: v.ty + dy });
          return;
        }
        case 'pinch': {
          if (event.pointerId !== gesture.idA && event.pointerId !== gesture.idB) return;
          const a = pointers.get(gesture.idA);
          const b = pointers.get(gesture.idB);
          if (!a || !b) return;
          const dist = Math.max(1, Math.hypot(a.x - b.x, a.y - b.y));
          const midX = (a.x + b.x) / 2;
          const midY = (a.y + b.y) / 2;
          const start = gesture.startView;
          const s2 = clamp((start.s * dist) / gesture.startDist, MIN_SCALE, MAX_SCALE);
          const bx = (gesture.startMidX - start.tx) / start.s;
          const by = (gesture.startMidY - start.ty) / start.s;
          applyView({ s: s2, tx: midX - s2 * bx, ty: midY - s2 * by });
          if (
            Math.abs(dist - gesture.startDist) > 10 ||
            Math.hypot(midX - gesture.startMidX, midY - gesture.startMidY) > 10
          ) {
            gesture.moved = true;
          }
          return;
        }
        default:
          return;
      }
    },
    [applyView, scheduleDragMove, toClampedNorm, viewportPoint],
  );

  const pendingStartRef = useRef<{ x: number; y: number } | null>(null);

  const onPointerDownWithOrigin = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => {
      onPointerDown(event);
      const pt = viewportPoint(event.clientX, event.clientY);
      const gesture = gestureRef.current;
      if (gesture.kind === 'pending') {
        pendingStartRef.current = { x: pt.x, y: pt.y };
      }
    },
    [onPointerDown, viewportPoint],
  );

  const finishPointer = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>, cancelled: boolean) => {
      const pointers = pointersRef.current;
      if (!pointers.has(event.pointerId)) return;
      const pt = viewportPoint(event.clientX, event.clientY);
      const existing = pointers.get(event.pointerId);
      if (existing) {
        existing.x = pt.x;
        existing.y = pt.y;
      }
      pointers.delete(event.pointerId);
      const gesture = gestureRef.current;
      const now = performance.now();
      const direct = modeRef.current === 'screen' && enabledRef.current;

      switch (gesture.kind) {
        case 'pending': {
          if (gesture.id !== event.pointerId) return;
          const info = pendingStartRef.current;
          const elapsed = now - gesture.startT;
          const dist = info ? Math.hypot(pt.x - info.x, pt.y - info.y) : 999;
          gestureRef.current = { kind: 'none' };
          if (!cancelled && direct && dist < TAP_MOVE && elapsed < TAP_MS) {
            const norm = toClampedNorm(pt.x, pt.y);
            if (norm) {
              sendRef.current({ kind: 'move_abs', x: norm.x, y: norm.y });
              sendRef.current({ kind: 'button', button: 'left', action: 'click' });
            }
          }
          return;
        }
        case 'drag': {
          if (gesture.id !== event.pointerId) return;
          cancelDragFrame();
          const last = dragPosRef.current;
          if (last) sendRef.current({ kind: 'move_abs', x: last.x, y: last.y });
          dragPosRef.current = null;
          // Release the held button in every case (normal end, cancel or pointer loss).
          sendRef.current({ kind: 'button', button: 'left', action: 'up' });
          gestureRef.current = { kind: 'none' };
          return;
        }
        case 'pan': {
          if (gesture.id !== event.pointerId) return;
          if (pointers.size > 0) {
            gestureRef.current = { kind: 'suppress' };
            return;
          }
          gestureRef.current = { kind: 'none' };
          const elapsed = now - gesture.startT;
          if (!cancelled && gesture.totalMove < TAP_MOVE && elapsed < TAP_MS) {
            if (direct) return;
            const lastTap = lastTapRef.current;
            const isDouble = now - lastTap.t < 320 && Math.hypot(pt.x - lastTap.x, pt.y - lastTap.y) < 28;
            if (isDouble) {
              lastTapRef.current = { t: 0, x: 0, y: 0 };
              if (viewRef.current.s > 1.05) {
                applyView({ s: 1, tx: 0, ty: 0 });
              } else {
                zoomAt(pt.x, pt.y, 2);
              }
            } else {
              lastTapRef.current = { t: now, x: pt.x, y: pt.y };
            }
          }
          return;
        }
        case 'pinch': {
          if (pointers.size >= 2) return;
          if (pointers.size > 0) return; // wait for the remaining finger
          const elapsed = now - gesture.startT;
          gestureRef.current = { kind: 'none' };
          if (!cancelled && direct && !gesture.moved && elapsed < TAP_MS) {
            const norm = toClampedNorm(gesture.startMidX, gesture.startMidY);
            if (norm) {
              sendRef.current({ kind: 'move_abs', x: norm.x, y: norm.y });
              sendRef.current({ kind: 'button', button: 'right', action: 'click' });
            }
          }
          return;
        }
        case 'suppress': {
          if (pointers.size === 0) gestureRef.current = { kind: 'none' };
          return;
        }
        default:
          return;
      }
    },
    [applyView, cancelDragFrame, toClampedNorm, viewportPoint, zoomAt],
  );

  const onPointerUp = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => finishPointer(event, false),
    [finishPointer],
  );
  const onPointerCancel = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => finishPointer(event, true),
    [finishPointer],
  );

  const onDoubleClick = useCallback(
    (event: React.MouseEvent<HTMLDivElement>) => {
      // Mouse convenience on desktop browsers; touch uses the tap tracker.
      if (modeRef.current === 'screen' && enabledRef.current) return;
      const pt = viewportPoint(event.clientX, event.clientY);
      if (viewRef.current.s > 1.05) applyView({ s: 1, tx: 0, ty: 0 });
      else zoomAt(pt.x, pt.y, 2);
    },
    [applyView, viewportPoint, zoomAt],
  );

  /* ---- derived render data ---- */
  const now = performance.now();
  const cursor = frame?.header.cursor;
  const zoomed = view.s > 1.05;
  const hasFrame = frame !== null && base !== null;
  const waiting = live && !frame && liveSinceRef.current !== null && now - liveSinceRef.current > 4000;
  const stale = live && frame !== null && now - frame.receivedAt > 4000;
  const recvFps = live ? streamStore.recvFps() : 0;

  return (
    <div
      ref={viewportRef}
      className={`screen-viewport ${zoomed ? 'is-zoomed' : ''}`}
      data-mode={mode}
      onPointerDown={onPointerDownWithOrigin}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerCancel}
      onDoubleClick={onDoubleClick}
      onContextMenu={(event) => event.preventDefault()}
    >
      <div
        className="screen-stage"
        style={{ transform: `translate3d(${view.tx}px, ${view.ty}px, 0) scale(${view.s})` }}
      >
        {hasFrame && frame && base ? (
          <img
            className="screen-img"
            src={frame.url}
            alt="Экран компьютера"
            draggable={false}
            decoding="async"
            style={{ left: base.x, top: base.y, width: base.w, height: base.h }}
            onLoad={() => {
              const f = frameRef.current;
              if (!f || typeof performance === 'undefined') return;
              const nowMs = performance.now();
              // Throttle the title update to ~1×/s: a state update on every frame
              // would add a second React render per frame at 60 fps.
              if (nowMs - decodeUpdateRef.current < 1000) return;
              decodeUpdateRef.current = nowMs;
              setDecodeMs(Math.max(0, Math.round(nowMs - f.receivedAt)));
            }}
          />
        ) : null}
        {hasFrame && cursor && cursor.visible ? (
          <div
            className="cursor-dot"
            aria-hidden="true"
            style={{
              left: base.x + cursor.x * base.w,
              top: base.y + cursor.y * base.h,
              transform: `translate(-50%, -50%) scale(${1 / view.s})`,
            }}
          />
        ) : null}
      </div>

      {/* top-left stream stats */}
      {hasFrame && live ? (
        <div className="screen-chip chip-stats" title={decodeMs !== null ? `Декодирование: ${decodeMs} мс` : undefined}>
          <span className="live-dot" aria-hidden="true" />
          <span>{recvFps} fps</span>
          <span className="chip-sep">·</span>
          <span>{frame?.header.q ?? 0}%</span>
          <span className="chip-sep">·</span>
          <span className="chip-dim">{frame?.header.w}×{frame?.header.h}</span>
        </div>
      ) : null}

      {hasFrame ? (
        <button
          type="button"
          className={`screen-chip chip-zoom ${zoomed ? 'is-zoomed' : ''}`}
          onClick={(event) => {
            event.stopPropagation();
            toggleZoom();
          }}
          onPointerDown={(event) => event.stopPropagation()}
          onPointerUp={(event) => event.stopPropagation()}
          onPointerCancel={(event) => event.stopPropagation()}
          onDoubleClick={(event) => event.stopPropagation()}
          aria-label={
            zoomed ? `Сбросить масштаб (сейчас ${view.s.toFixed(1)}×)` : 'Увеличить изображение до 2×'
          }
          title={zoomed ? 'Сбросить масштаб до 1×' : 'Увеличить до 2× (щипок тоже работает)'}
        >
          {zoomed ? (
            <ZoomOut size={15} strokeWidth={2.3} aria-hidden="true" />
          ) : (
            <ZoomIn size={15} strokeWidth={2.3} aria-hidden="true" />
          )}
          <span>{zoomed ? `Сбросить · ${view.s.toFixed(1)}×` : 'Увеличить'}</span>
        </button>
      ) : null}

      {stale ? (
        <div className="screen-stale" role="status">
          <Loader2 size={14} className="spin" aria-hidden="true" />
          Изображение не поступает…
        </div>
      ) : null}

      {waiting ? (
        <div className="screen-empty" role="status">
          <div className="screen-empty-icon">
            <Loader2 size={26} className="spin" aria-hidden="true" />
          </div>
          <div className="screen-empty-title">Ожидание изображения…</div>
          <div className="screen-empty-hint">Запрашиваем поток экрана у компьютера</div>
        </div>
      ) : null}

      {(!hasFrame && !live) || placeholderKind ? (
        <div className="screen-empty" role="status">
          <div className={`screen-empty-icon ${placeholderKind === 'paused' ? 'is-warn' : ''}`}>
            {placeholderKind === 'paused' ? (
              <PauseCircle size={30} strokeWidth={1.8} aria-hidden="true" />
            ) : placeholderKind === 'connecting' ? (
              <Loader2 size={28} className="spin" aria-hidden="true" />
            ) : (
              <MonitorOff size={30} strokeWidth={1.8} aria-hidden="true" />
            )}
          </div>
          <div className="screen-empty-title">{placeholderTitle}</div>
          <div className="screen-empty-hint">{placeholderHint}</div>
          {placeholderKind === 'offline' ? (
            <WifiOff size={16} className="screen-empty-mark" aria-hidden="true" />
          ) : null}
        </div>
      ) : null}

      {placeholderKind === null && live && !hasFrame && !waiting ? (
        <div className="screen-empty screen-empty-soft" role="status">
          <Loader2 size={22} className="spin" aria-hidden="true" />
        </div>
      ) : null}
    </div>
  );
});
