// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { FrameHeader } from '../../../lib/types';
import { streamStore } from '../../../state/streamStore';
import { ScreenView } from '../ScreenView';

type SentInput = Record<string, unknown> & { kind: string };

function header(seq: number): FrameHeader {
  return {
    t: 'frame',
    seq,
    ts: 1700000000000 + seq,
    w: 800,
    h: 400,
    q: 62,
    fps: 30,
    cursor: { x: 0.5, y: 0.5, visible: true },
    screen: { width: 1920, height: 1080 },
  };
}

/**
 * Viewport 342×400, frame 800×400 → the image fits to 342×171 at x=0, y=114.5.
 * Viewport (171, 200) = image centre (0.5, 0.5); (85.5, 200) = (0.25, 0.5);
 * (256.5, 200) = (0.75, 0.5).
 */
const VIEWPORT_RECT = {
  x: 0,
  y: 0,
  left: 0,
  top: 0,
  right: 342,
  bottom: 400,
  width: 342,
  height: 400,
  toJSON: () => ({}),
} as DOMRect;

// jsdom has no PointerEvent; a MouseEvent subclass carries clientX/Y + pointerId/pointerType.
if (typeof window !== 'undefined' && typeof window.PointerEvent === 'undefined') {
  class PointerEventPolyfill extends window.MouseEvent {
    readonly pointerId: number;
    readonly pointerType: string;
    constructor(type: string, init: PointerEventInit = {}) {
      super(type, init);
      this.pointerId = init.pointerId ?? 0;
      this.pointerType = init.pointerType ?? '';
    }
  }
  const w = window as unknown as { PointerEvent: typeof PointerEvent };
  w.PointerEvent = PointerEventPolyfill as unknown as typeof PointerEvent;
}

function touch(pointerId: number, x: number, y: number) {
  return { pointerId, pointerType: 'touch', clientX: x, clientY: y, button: 0 };
}

describe('ScreenView — direct-touch screen controller', () => {
  let queue: Map<number, FrameRequestCallback>;
  let nextId: number;
  let created: number;
  let nowMs: number;

  beforeEach(() => {
    queue = new Map();
    nextId = 1;
    created = 0;
    nowMs = 1000;
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      const id = nextId;
      nextId += 1;
      queue.set(id, cb);
      return id;
    });
    vi.stubGlobal('cancelAnimationFrame', (id: number) => {
      queue.delete(id);
    });
    vi.stubGlobal(
      'ResizeObserver',
      class {
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue(VIEWPORT_RECT);
    vi.spyOn(performance, 'now').mockImplementation(() => nowMs);
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      writable: true,
      value: vi.fn(() => {
        created += 1;
        return `blob:frame/${created}`;
      }),
    });
    Object.defineProperty(URL, 'revokeObjectURL', {
      configurable: true,
      writable: true,
      value: vi.fn(),
    });
    streamStore.dispose();
  });

  afterEach(() => {
    cleanup();
    streamStore.dispose();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function renderView(overrides: { enabled?: boolean; live?: boolean; rttMs?: number | null } = {}) {
    const sendInput = vi.fn((_payload: SentInput) => true);
    render(
      <ScreenView
        live={overrides.live ?? true}
        enabled={overrides.enabled ?? true}
        sendInput={sendInput}
        rttMs={overrides.rttMs ?? null}
        placeholderKind={null}
        placeholderTitle=""
        placeholderHint=""
      />,
    );
    return { sendInput };
  }

  function flushFrames(rounds = 1) {
    for (let round = 0; round < rounds; round += 1) {
      const callbacks = Array.from(queue.values());
      queue.clear();
      act(() => {
        for (const cb of callbacks) cb(0);
      });
    }
  }

  function pushFrame(seq: number) {
    act(() => {
      streamStore.push(header(seq), new Uint8Array([1, 2, 3]));
    });
    flushFrames();
  }

  function viewport(): HTMLElement {
    return document.querySelector('.screen-viewport') as HTMLElement;
  }

  function tap(id: number, x: number, y: number, atMs?: number) {
    if (atMs !== undefined) nowMs = atMs;
    fireEvent.pointerDown(viewport(), touch(id, x, y));
    fireEvent.pointerUp(viewport(), touch(id, x, y));
  }

  it('shows the always-available zoom button and toggles 1× ↔ 2×, also showing RTT in the stats chip', () => {
    const { sendInput } = renderView({ rttMs: 17 });
    expect(screen.queryByRole('button', { name: 'Увеличить изображение до 2×' })).toBeNull();

    pushFrame(1);
    expect(screen.getByAltText('Экран компьютера')).toBeTruthy();
    expect(document.querySelector('.chip-stats')?.textContent).toContain('17 мс');
    const zoomIn = screen.getByRole('button', { name: 'Увеличить изображение до 2×' });
    expect(zoomIn.textContent).toContain('Увеличить');

    fireEvent.click(zoomIn);
    const reset = screen.getByRole('button', { name: /Сбросить масштаб \(сейчас 2\.0×\)/ });
    expect(reset.textContent).toContain('Сбросить · 2.0×');
    // The new frame keeps flowing while zoomed — button stays available.
    pushFrame(2);
    expect(screen.getByRole('button', { name: /Сбросить масштаб/ })).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /Сбросить масштаб/ }));
    expect(screen.getByRole('button', { name: 'Увеличить изображение до 2×' })).toBeTruthy();
    expect(sendInput).not.toHaveBeenCalled();
  });

  it('does not treat a tap on the zoom button as a viewport gesture', () => {
    const { sendInput } = renderView();
    pushFrame(1);
    const zoomIn = screen.getByRole('button', { name: 'Увеличить изображение до 2×' });
    fireEvent.pointerDown(zoomIn, touch(7, 300, 20));
    fireEvent.pointerUp(zoomIn, touch(7, 300, 20));
    fireEvent.click(zoomIn);
    expect(screen.getByRole('button', { name: /Сбросить масштаб \(сейчас 2\.0×\)/ })).toBeTruthy();
    expect(sendInput).not.toHaveBeenCalled();
  });

  it('maps a single tap to a left click at the image point, including while zoomed', () => {
    const { sendInput } = renderView();
    pushFrame(1);

    tap(1, 85.5, 200, 1000); // (0.25, 0.5)
    expect(sendInput.mock.calls.map(([p]) => p)).toEqual([
      { kind: 'move_abs', x: 0.25, y: 0.5 },
      { kind: 'button', button: 'left', action: 'click' },
    ]);

    // Zoom 2× around the viewport centre and tap the centre again → still (0.5, 0.5).
    fireEvent.click(screen.getByRole('button', { name: 'Увеличить изображение до 2×' }));
    sendInput.mockClear();
    tap(2, 171, 200, 1400);
    const move = sendInput.mock.calls.find(([p]) => p.kind === 'move_abs')?.[0] as
      | { x: number; y: number }
      | undefined;
    expect(move?.x).toBeCloseTo(0.5, 5);
    expect(move?.y).toBeCloseTo(0.5, 5);
    expect(sendInput).toHaveBeenCalledWith({ kind: 'button', button: 'left', action: 'click' });

    // Another visible point while zoomed: viewport (100, 300) → image (≈0.396, ≈0.792).
    sendInput.mockClear();
    tap(3, 100, 300, 1700);
    const move2 = sendInput.mock.calls.find(([p]) => p.kind === 'move_abs')?.[0] as
      | { x: number; y: number }
      | undefined;
    expect(move2?.x).toBeCloseTo(135.5 / 342, 4);
    expect(move2?.y).toBeCloseTo((250 - 114.5) / 171, 4);
  });

  it('single-finger drag holds the left button, sends move_abs and releases', () => {
    const { sendInput } = renderView();
    pushFrame(1);

    fireEvent.pointerDown(viewport(), touch(1, 85.5, 200)); // (0.25, 0.5)
    fireEvent.pointerMove(viewport(), touch(1, 171, 200)); // (0.5, 0.5) → drag starts
    fireEvent.pointerMove(viewport(), touch(1, 256.5, 200)); // (0.75, 0.5) → coalesced move
    flushFrames();
    fireEvent.pointerUp(viewport(), touch(1, 256.5, 200));

    const calls = sendInput.mock.calls.map(([p]) => p);
    expect(calls).toEqual([
      { kind: 'move_abs', x: 0.5, y: 0.5 },
      { kind: 'button', button: 'left', action: 'down' },
      { kind: 'move_abs', x: 0.75, y: 0.5 },
      { kind: 'move_abs', x: 0.75, y: 0.5 },
      { kind: 'button', button: 'left', action: 'up' },
    ]);
  });

  it('holding still sends a right click and ignores the rest of the touch', () => {
    vi.useFakeTimers();
    const { sendInput } = renderView();
    pushFrame(1);

    nowMs = 1000;
    fireEvent.pointerDown(viewport(), touch(1, 171, 200));
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(sendInput).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(160);
    });
    expect(sendInput.mock.calls.map(([p]) => p)).toEqual([
      { kind: 'move_abs', x: 0.5, y: 0.5 },
      { kind: 'button', button: 'right', action: 'click' },
    ]);

    fireEvent.pointerMove(viewport(), touch(1, 260, 260));
    nowMs = 1600;
    fireEvent.pointerUp(viewport(), touch(1, 260, 260));
    expect(sendInput).toHaveBeenCalledTimes(2);
  });

  it('two-finger tap sends a right click at the midpoint', () => {
    const { sendInput } = renderView();
    pushFrame(1);

    nowMs = 1000;
    fireEvent.pointerDown(viewport(), touch(1, 85.5, 200));
    fireEvent.pointerDown(viewport(), touch(2, 256.5, 200)); // midpoint (171, 200) = (0.5, 0.5)
    nowMs = 1080;
    fireEvent.pointerUp(viewport(), touch(1, 85.5, 200));
    fireEvent.pointerUp(viewport(), touch(2, 256.5, 200));

    expect(sendInput.mock.calls.map(([p]) => p)).toEqual([
      { kind: 'move_abs', x: 0.5, y: 0.5 },
      { kind: 'button', button: 'right', action: 'click' },
    ]);
  });

  it('two-finger drag at 1× scrolls the PC screen (wheel) without zooming', () => {
    const { sendInput } = renderView();
    pushFrame(1);

    fireEvent.pointerDown(viewport(), touch(1, 150, 200));
    fireEvent.pointerDown(viewport(), touch(2, 250, 200));

    // Move both fingers down together in two frames (parallel drag → scroll, not pinch).
    fireEvent.pointerMove(viewport(), touch(1, 150, 220));
    fireEvent.pointerMove(viewport(), touch(2, 250, 220));
    flushFrames(3);
    fireEvent.pointerMove(viewport(), touch(1, 150, 240));
    fireEvent.pointerMove(viewport(), touch(2, 250, 240));
    flushFrames(3);

    const wheels = sendInput.mock.calls.map(([p]) => p).filter((p) => p.kind === 'wheel');
    expect(wheels.length).toBeGreaterThanOrEqual(1);
    const totalDy = wheels.reduce((sum, p) => sum + Number(p.dy), 0);
    expect(totalDy).toBeCloseTo(40 * 0.011, 5);
    expect(wheels.every((p) => Number(p.dx) === 0)).toBe(true);
    // Still at 1× — the zoom button did not change.
    expect(screen.getByRole('button', { name: 'Увеличить изображение до 2×' })).toBeTruthy();
    expect(sendInput.mock.calls.some(([p]) => p.kind === 'move_abs' || p.kind === 'button')).toBe(false);

    nowMs = 1500;
    fireEvent.pointerUp(viewport(), touch(1, 150, 240));
    fireEvent.pointerUp(viewport(), touch(2, 250, 240));
    // No right click after a scroll gesture.
    expect(sendInput.mock.calls.some(([p]) => p.kind === 'button')).toBe(false);
  });

  it('pinch-out at 1× zooms in and a two-finger drag while zoomed pans the view', () => {
    const { sendInput } = renderView();
    pushFrame(1);

    fireEvent.pointerDown(viewport(), touch(1, 121, 200));
    fireEvent.pointerDown(viewport(), touch(2, 221, 200)); // distance 100, midpoint (171, 200)

    // Spread to 140 px in one frame → switches from 1× to pinch zoom (re-based at 140 px).
    fireEvent.pointerMove(viewport(), touch(1, 101, 200));
    fireEvent.pointerMove(viewport(), touch(2, 241, 200));
    flushFrames(2);

    // Spread further to 200 px → scale 200/140 ≈ 1.43 around the midpoint.
    fireEvent.pointerMove(viewport(), touch(1, 71, 200));
    fireEvent.pointerMove(viewport(), touch(2, 271, 200));
    flushFrames(2);
    expect(screen.getByRole('button', { name: /Сбросить масштаб \(сейчас 1\.4×\)/ })).toBeTruthy();
    const stage = document.querySelector('.screen-stage') as HTMLElement;
    const zoomedTransform = stage.style.transform;
    expect(zoomedTransform).toContain('scale(1.4285');

    // Move both fingers 20 px to the right (same distance) → pan right by 20 px, same scale.
    fireEvent.pointerMove(viewport(), touch(1, 91, 200));
    fireEvent.pointerMove(viewport(), touch(2, 291, 200));
    flushFrames(2);
    const pannedTransform = stage.style.transform;
    expect(pannedTransform).not.toBe(zoomedTransform);
    expect(pannedTransform).toContain('scale(1.4285');

    nowMs = 1800;
    fireEvent.pointerUp(viewport(), touch(1, 91, 200));
    fireEvent.pointerUp(viewport(), touch(2, 291, 200));
    expect(sendInput.mock.calls.some(([p]) => p.kind === 'button' || p.kind === 'move_abs')).toBe(false);
  });

  it('double tap toggles zoom 1× → 2× → 1× while both taps still click', () => {
    const { sendInput } = renderView();
    pushFrame(1);

    tap(1, 171, 200, 1000);
    tap(2, 171, 200, 1100); // second tap within 300 ms → zoom in to 2×
    expect(screen.getByRole('button', { name: /Сбросить масштаб \(сейчас 2\.0×\)/ })).toBeTruthy();
    const clicks = () => sendInput.mock.calls.filter(([p]) => p.kind === 'button' && p.action === 'click');
    expect(clicks()).toHaveLength(2);

    tap(3, 171, 200, 2000);
    tap(4, 171, 200, 2100); // double tap again → back to 1×
    expect(screen.getByRole('button', { name: 'Увеличить изображение до 2×' })).toBeTruthy();
    expect(clicks()).toHaveLength(4);
    // All four clicks are at the image centre (mapping stays correct under zoom).
    for (const [payload] of sendInput.mock.calls.filter(([p]) => p.kind === 'move_abs')) {
      expect(Number(payload.x)).toBeCloseTo(0.5, 5);
      expect(Number(payload.y)).toBeCloseTo(0.5, 5);
    }
  });
});
