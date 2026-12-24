import {
  memo,
  useCallback,
  useEffect,
  useRef,
  useState,
  type PointerEvent as ReactPointerEvent,
} from 'react';
import { Hand, MousePointer2, MoveVertical, ScrollText, SlidersHorizontal, X } from 'lucide-react';
import {
  loadSensitivity,
  saveSensitivity,
  SENSITIVITY_DEFAULT,
  SENSITIVITY_MAX,
  SENSITIVITY_MIN,
} from '../../lib/preferences';

interface TouchpadProps {
  enabled: boolean;
  /** Screen aspect ratio (width / height) so vertical movement is 1:1 with horizontal on the PC. */
  aspect: number;
  sendInput: (payload: Record<string, unknown> & { kind: string }) => boolean;
}

type PadMode = 'none' | 'single' | 'move' | 'drag' | 'scroll' | 'suppress';
type PadVisual = 'idle' | 'move' | 'drag' | 'scroll';

interface PointerInfo {
  x: number;
  y: number;
  startX: number;
  startY: number;
  startT: number;
}

const SENSITIVITY_STEP = 0.1;
const TAP_MS = 300;
const TAP_MOVE = 8;
const LONG_MS = 450;
const SCROLL_TAP_MOVE = 8;
const WHEEL_FACTOR = 0.011;

/**
 * Virtual touchpad (relative pointer control):
 *  - one-finger drag → move_rel (coalesced to one message per animation frame)
 *  - tap → left click
 *  - two-finger tap → right click
 *  - two-finger drag → wheel
 *  - long press (~450 ms) then drag → hold left button + move_rel, release on finger up
 */
export const Touchpad = memo(function Touchpad({ enabled, aspect, sendInput }: TouchpadProps) {
  const padRef = useRef<HTMLDivElement | null>(null);
  const [visual, setVisual] = useState<PadVisual>('idle');
  const [sensitivity, setSensitivity] = useState<number>(() => loadSensitivity());
  const [settingsOpen, setSettingsOpen] = useState(false);
  const sensRef = useRef(sensitivity);
  sensRef.current = sensitivity;

  const enabledRef = useRef(enabled);
  enabledRef.current = enabled;
  const aspectRef = useRef(aspect);
  aspectRef.current = aspect;
  const sendRef = useRef(sendInput);
  sendRef.current = sendInput;

  const padWidthRef = useRef(320);
  const pointersRef = useRef<Map<number, PointerInfo>>(new Map());
  const modeRef = useRef<PadMode>('none');
  const primaryIdRef = useRef<number | null>(null);
  const singleMovedRef = useRef(false);
  const longTimerRef = useRef<number | null>(null);
  const scrollRef = useRef<{ lastAvgX: number; lastAvgY: number; startT: number; moved: boolean; moveTotal: number } | null>(
    null,
  );
  const pendMoveRef = useRef({ dx: 0, dy: 0 });
  const pendWheelRef = useRef({ dx: 0, dy: 0 });
  const rafRef = useRef<number | null>(null);

  const flush = useCallback(() => {
    rafRef.current = null;
    const send = sendRef.current;
    const move = pendMoveRef.current;
    if (move.dx !== 0 || move.dy !== 0) {
      pendMoveRef.current = { dx: 0, dy: 0 };
      send({ kind: 'move_rel', dx: move.dx, dy: move.dy });
    }
    const wheel = pendWheelRef.current;
    if (wheel.dx !== 0 || wheel.dy !== 0) {
      pendWheelRef.current = { dx: 0, dy: 0 };
      send({ kind: 'wheel', dx: wheel.dx, dy: wheel.dy });
    }
  }, []);

  const ensureRaf = useCallback(() => {
    if (rafRef.current !== null) return;
    rafRef.current = requestAnimationFrame(flush);
  }, [flush]);

  /** Applies + persists the touchpad pointer gain (clamped to 0.4–3.0). */
  const applySensitivity = useCallback((value: number) => {
    const next = saveSensitivity(value);
    sensRef.current = next;
    setSensitivity(next);
  }, []);

  const clearLongTimer = useCallback(() => {
    if (longTimerRef.current !== null) {
      window.clearTimeout(longTimerRef.current);
      longTimerRef.current = null;
    }
  }, []);

  const resetPad = useCallback(() => {
    clearLongTimer();
    modeRef.current = 'none';
    primaryIdRef.current = null;
    scrollRef.current = null;
    setVisual('idle');
  }, [clearLongTimer]);

  /* ---- cleanup on unmount ---- */
  useEffect(() => {
    return () => {
      if (rafRef.current !== null) cancelAnimationFrame(rafRef.current);
      if (longTimerRef.current !== null) window.clearTimeout(longTimerRef.current);
      if (modeRef.current === 'drag') {
        sendRef.current({ kind: 'button', button: 'left', action: 'up' });
      }
      pointersRef.current.clear();
    };
  }, []);

  /* ---- abort when controls get disabled mid-gesture ---- */
  useEffect(() => {
    if (enabled) return;
    if (modeRef.current === 'drag') {
      flush();
      sendRef.current({ kind: 'button', button: 'left', action: 'up' });
    }
    pointersRef.current.clear();
    pendMoveRef.current = { dx: 0, dy: 0 };
    pendWheelRef.current = { dx: 0, dy: 0 };
    resetPad();
    setSettingsOpen(false);
  }, [enabled, flush, resetPad]);

  /* ---- block mobile browser scrolling / page pinch-zoom / selection ---- */
  useEffect(() => {
    const el = padRef.current;
    if (!el) return;
    const prevent = (event: Event) => {
      // Let the sensitivity controls handle their own touch gestures (slider drag).
      if (event.target instanceof Element && event.target.closest('.touchpad-controls')) return;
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

  /* ---- tapping anywhere outside the sensitivity panel closes it ---- */
  useEffect(() => {
    if (!settingsOpen) return;
    const onDocumentPointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (target instanceof Element && target.closest('.touchpad-controls')) return;
      setSettingsOpen(false);
    };
    document.addEventListener('pointerdown', onDocumentPointerDown, true);
    return () => document.removeEventListener('pointerdown', onDocumentPointerDown, true);
  }, [settingsOpen]);

  const accumulateMove = useCallback(
    (dxPx: number, dyPx: number) => {
      const k = sensRef.current / Math.max(80, padWidthRef.current);
      pendMoveRef.current.dx += dxPx * k;
      pendMoveRef.current.dy += dyPx * k * aspectRef.current;
      ensureRaf();
    },
    [ensureRaf],
  );

  const onPointerDown = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => {
      if (!enabledRef.current) return;
      // Controls layered over the pad (sensitivity button / panel) never move the cursor.
      if (event.target instanceof Element && event.target.closest('.touchpad-controls, .touchpad-sens-btn')) return;
      event.preventDefault();
      const el = event.currentTarget;
      try {
        el.setPointerCapture(event.pointerId);
      } catch {
        /* ignore */
      }
      const rect = el.getBoundingClientRect();
      if (rect.width > 0) padWidthRef.current = rect.width;
      const pointers = pointersRef.current;
      const now = performance.now();
      const info: PointerInfo = {
        x: event.clientX,
        y: event.clientY,
        startX: event.clientX,
        startY: event.clientY,
        startT: now,
      };
      pointers.set(event.pointerId, info);
      const count = pointers.size;

      if (count === 1) {
        modeRef.current = 'single';
        primaryIdRef.current = event.pointerId;
        singleMovedRef.current = false;
        clearLongTimer();
        setVisual('idle');
        longTimerRef.current = window.setTimeout(() => {
          longTimerRef.current = null;
          if (
            modeRef.current === 'single' &&
            pointersRef.current.size === 1 &&
            pointersRef.current.has(event.pointerId) &&
            !singleMovedRef.current
          ) {
            modeRef.current = 'drag';
            setVisual('drag');
            sendRef.current({ kind: 'button', button: 'left', action: 'down' });
          }
        }, LONG_MS);
        return;
      }

      if (count === 2) {
        if (modeRef.current === 'drag') return; // extra fingers are ignored while dragging
        clearLongTimer();
        const list = Array.from(pointers.values());
        const avgX = (list[0].x + list[1].x) / 2;
        const avgY = (list[0].y + list[1].y) / 2;
        modeRef.current = 'scroll';
        scrollRef.current = {
          lastAvgX: avgX,
          lastAvgY: avgY,
          startT: now,
          moved: singleMovedRef.current,
          moveTotal: 0,
        };
        setVisual('scroll');
      }
    },
    [clearLongTimer],
  );

  const onPointerMove = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => {
      const pointers = pointersRef.current;
      const info = pointers.get(event.pointerId);
      if (!info) return;
      const dxPx = event.clientX - info.x;
      const dyPx = event.clientY - info.y;
      info.x = event.clientX;
      info.y = event.clientY;
      if (dxPx === 0 && dyPx === 0) return;
      const mode = modeRef.current;

      if (mode === 'single' || mode === 'move') {
        if (primaryIdRef.current !== event.pointerId) return;
        if (mode === 'single') {
          const dist = Math.hypot(event.clientX - info.startX, event.clientY - info.startY);
          if (dist <= TAP_MOVE) return;
          singleMovedRef.current = true;
          clearLongTimer();
          modeRef.current = 'move';
          setVisual('move');
        }
        accumulateMove(dxPx, dyPx);
        return;
      }

      if (mode === 'drag') {
        if (primaryIdRef.current !== event.pointerId) return;
        accumulateMove(dxPx, dyPx);
        return;
      }

      if (mode === 'scroll') {
        const scroll = scrollRef.current;
        if (!scroll || pointers.size !== 2) return;
        const list = Array.from(pointers.values());
        const avgX = (list[0].x + list[1].x) / 2;
        const avgY = (list[0].y + list[1].y) / 2;
        const moveX = avgX - scroll.lastAvgX;
        const moveY = avgY - scroll.lastAvgY;
        scroll.lastAvgX = avgX;
        scroll.lastAvgY = avgY;
        scroll.moveTotal += Math.abs(moveX) + Math.abs(moveY);
        if (scroll.moveTotal > SCROLL_TAP_MOVE) scroll.moved = true;
        if (moveX !== 0 || moveY !== 0) {
          // Two-finger drag: fingers down → positive dy → wheel up (natural scrolling).
          pendWheelRef.current.dx += -moveX * WHEEL_FACTOR;
          pendWheelRef.current.dy += moveY * WHEEL_FACTOR;
          ensureRaf();
        }
      }
    },
    [accumulateMove, clearLongTimer, ensureRaf],
  );

  const finish = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>, cancelled: boolean) => {
      const pointers = pointersRef.current;
      if (!pointers.has(event.pointerId)) return;
      const info = pointers.get(event.pointerId);
      pointers.delete(event.pointerId);
      const mode = modeRef.current;
      const now = performance.now();

      if (mode === 'single' || mode === 'move') {
        if (primaryIdRef.current !== event.pointerId) return;
        clearLongTimer();
        if (mode === 'single' && !cancelled && info) {
          const dist = Math.hypot(event.clientX - info.startX, event.clientY - info.startY);
          const elapsed = now - info.startT;
          if (dist < TAP_MOVE && elapsed < TAP_MS) {
            sendRef.current({ kind: 'button', button: 'left', action: 'click' });
          }
        }
        if (pointers.size === 0) {
          resetPad();
        } else {
          modeRef.current = 'suppress';
        }
        return;
      }

      if (mode === 'drag') {
        if (primaryIdRef.current !== event.pointerId) return;
        flush();
        sendRef.current({ kind: 'button', button: 'left', action: 'up' });
        if (pointers.size === 0) resetPad();
        else modeRef.current = 'suppress';
        return;
      }

      if (mode === 'scroll') {
        if (pointers.size > 0) return; // wait until every finger is up
        const scroll = scrollRef.current;
        flush();
        if (!cancelled && scroll && !scroll.moved && scroll.moveTotal < SCROLL_TAP_MOVE) {
          const elapsed = now - scroll.startT;
          if (elapsed < TAP_MS) {
            sendRef.current({ kind: 'button', button: 'right', action: 'click' });
          }
        }
        resetPad();
        return;
      }

      if (mode === 'suppress') {
        if (pointers.size === 0) resetPad();
      }
    },
    [clearLongTimer, flush, resetPad],
  );

  const onPointerUp = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => finish(event, false),
    [finish],
  );
  const onPointerCancel = useCallback(
    (event: ReactPointerEvent<HTMLDivElement>) => finish(event, true),
    [finish],
  );

  const label =
    visual === 'drag'
      ? 'Перетаскивание'
      : visual === 'scroll'
        ? 'Прокрутка'
        : visual === 'move'
          ? 'Курсор'
          : 'Тачпад';
  const Icon = visual === 'drag' ? Hand : visual === 'scroll' ? MoveVertical : MousePointer2;

  return (
    <div
      ref={padRef}
      className={`touchpad ${enabled ? '' : 'is-disabled'}`}
      data-state={visual}
      role="application"
      aria-label="Виртуальный тачпад"
      onPointerDown={onPointerDown}
      onPointerMove={onPointerMove}
      onPointerUp={onPointerUp}
      onPointerCancel={onPointerCancel}
      onContextMenu={(event) => event.preventDefault()}
    >
      <div className="touchpad-head">
        <div className="touchpad-label">
          <span className="touchpad-glyph" aria-hidden="true">
            <Icon size={15} strokeWidth={2.3} />
          </span>
          {label}
          {visual === 'drag' ? <span className="touchpad-rec">ЛКМ удерживается</span> : null}
        </div>
        <div className="touchpad-head-right">
          <div className="touchpad-hint">
            <ScrollText size={13} strokeWidth={2.1} aria-hidden="true" />
            2 пальца — прокрутка
          </div>
          <button
            type="button"
            className={`touchpad-sens-btn ${settingsOpen ? 'is-active' : ''}`}
            aria-label={`Настройка чувствительности тачпада (сейчас ${sensitivity.toFixed(1)}×)`}
            aria-haspopup="dialog"
            aria-expanded={settingsOpen}
            title="Чувствительность тачпада"
            onPointerDown={(event) => event.stopPropagation()}
            onPointerUp={(event) => event.stopPropagation()}
            onPointerCancel={(event) => event.stopPropagation()}
            onClick={(event) => {
              event.stopPropagation();
              setSettingsOpen((open) => !open);
            }}
          >
            <SlidersHorizontal size={14} strokeWidth={2.2} aria-hidden="true" />
            <span>{sensitivity.toFixed(1)}×</span>
          </button>
        </div>
      </div>
      <div className="touchpad-grid" aria-hidden="true" />
      {settingsOpen ? (
        <div
          className="touchpad-controls"
          role="dialog"
          aria-label="Чувствительность тачпада"
          onPointerDown={(event) => event.stopPropagation()}
          onPointerMove={(event) => event.stopPropagation()}
          onPointerUp={(event) => event.stopPropagation()}
          onPointerCancel={(event) => event.stopPropagation()}
          onClick={(event) => event.stopPropagation()}
          onContextMenu={(event) => event.preventDefault()}
        >
          <div className="touchpad-sens-head">
            <span className="touchpad-sens-title">
              <SlidersHorizontal size={14} strokeWidth={2.2} aria-hidden="true" />
              Чувствительность
            </span>
            <span className="touchpad-sens-readout" aria-live="polite">
              {sensitivity.toFixed(1)}×
            </span>
            <button
              type="button"
              className="touchpad-sens-close"
              aria-label="Закрыть настройки чувствительности"
              onClick={() => setSettingsOpen(false)}
            >
              <X size={16} strokeWidth={2.4} aria-hidden="true" />
            </button>
          </div>
          <input
            className="touchpad-sens-slider"
            type="range"
            min={SENSITIVITY_MIN}
            max={SENSITIVITY_MAX}
            step={SENSITIVITY_STEP}
            value={sensitivity}
            aria-label="Чувствительность тачпада"
            aria-valuetext={`${sensitivity.toFixed(1)}×`}
            onChange={(event) => applySensitivity(Number(event.currentTarget.value))}
          />
          <div className="touchpad-sens-foot">
            <span className="touchpad-sens-scale">медленнее · быстрее</span>
            <button
              type="button"
              className="touchpad-sens-reset"
              aria-label={`Сбросить чувствительность к ${SENSITIVITY_DEFAULT.toFixed(1)}×`}
              onClick={() => applySensitivity(SENSITIVITY_DEFAULT)}
            >
              Сбросить · {SENSITIVITY_DEFAULT.toFixed(1)}×
            </button>
          </div>
        </div>
      ) : null}
      {!enabled ? (
        <div className="touchpad-off">Управление недоступно</div>
      ) : (
        <div className="touchpad-tip" aria-hidden="true">
          Ведите — курсор · касание — клик · долгое нажатие — перетаскивание · 2 пальца (касание) — ПКМ
        </div>
      )}
    </div>
  );
});
