// @vitest-environment jsdom
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { streamAck } from '../../lib/streamAck';
import type { FrameHeader } from '../../lib/types';
import { streamStore } from '../../state/streamStore';
import { DesktopTab } from '../DesktopTab';

const { sendMock, sendInputMock } = vi.hoisted(() => ({
  sendMock: vi.fn((_message: Record<string, unknown>) => true),
  sendInputMock: vi.fn((_payload: Record<string, unknown>) => true),
}));

vi.mock('../../state/ExityProvider', () => ({
  useExity: () => ({
    state: {
      connection: 'connected',
      agentOnline: true,
      remoteEnabled: true,
      remoteKnown: true,
      screen: { width: 1920, height: 1080 },
      rttMs: 12,
    },
    enabled: true,
    send: sendMock,
    sendInput: sendInputMock,
  }),
}));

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

type Outgoing = Record<string, unknown> & { t: string };

function sent(type: string): Outgoing[] {
  return sendMock.mock.calls.map(([message]) => message as Outgoing).filter((message) => message.t === type);
}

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

describe('DesktopTab — stream lifecycle (stable 30 FPS)', () => {
  let nowMs = 0;

  beforeEach(() => {
    nowMs = 0;
    sendMock.mockClear();
    sendInputMock.mockClear();
    vi.useFakeTimers();
    vi.spyOn(performance, 'now').mockImplementation(() => nowMs);
    // 390×844 viewport at dpr 2 → 936×800 LAN request (jsdom hostname is localhost).
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 390 });
    Object.defineProperty(window, 'devicePixelRatio', { configurable: true, value: 2 });
    localStorage.clear();
    streamAck.stop();
  });

  afterEach(() => {
    cleanup();
    streamAck.stop();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    streamStore.dispose();
  });

  it('requests 30 fps, quality 62 and 936×800 with flow control, and reports targetFps 30 in feedback', () => {
    render(<DesktopTab active />);

    const starts = sent('stream_start');
    expect(starts).toHaveLength(1);
    expect(starts[0]).toMatchObject({
      t: 'stream_start',
      maxWidth: 936,
      maxHeight: 800,
      quality: 62,
      maxFps: 30,
      ackFlow: true,
    });
    expect(typeof starts[0].requestId).toBe('string');

    nowMs = 1000;
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    const feedback = sent('stream_feedback');
    expect(feedback).toHaveLength(1);
    expect(feedback[0]).toMatchObject({
      t: 'stream_feedback',
      recvFps: 0,
      targetFps: 30,
      rttMs: 12,
    });
  });

  it('re-sends stream_start with the same 30 fps settings when frames stall, rate-limited to 4 s', () => {
    render(<DesktopTab active />);
    expect(sent('stream_start')).toHaveLength(1);

    // 4.499 s without frames — not yet a stall.
    nowMs = 4499;
    act(() => {
      vi.advanceTimersByTime(4499);
    });
    expect(sent('stream_start')).toHaveLength(1);

    // Watchdog tick after 4.5 s → one restart with identical parameters.
    nowMs = 5000;
    act(() => {
      vi.advanceTimersByTime(600);
    });
    let starts = sent('stream_start');
    expect(starts).toHaveLength(2);
    expect(starts[1]).toMatchObject({
      maxWidth: 936,
      maxHeight: 800,
      quality: 62,
      maxFps: 30,
      ackFlow: true,
    });
    expect(starts[1].requestId).not.toBe(starts[0].requestId);

    // 3 s later — still inside the cooldown, no new request.
    nowMs = 8000;
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    expect(sent('stream_start')).toHaveLength(2);

    // Cooldown elapsed while still stalled → retry again.
    nowMs = 9000;
    act(() => {
      vi.advanceTimersByTime(1000);
    });
    starts = sent('stream_start');
    expect(starts).toHaveLength(3);

    // Unmounting stops the stream.
    cleanup();
    expect(sent('stream_stop')).toHaveLength(1);
  });

  it('does not request the stream while the tab is inactive', () => {
    render(<DesktopTab active={false} />);
    act(() => {
      vi.advanceTimersByTime(10000);
    });
    expect(sent('stream_start')).toHaveLength(0);
    expect(sent('stream_feedback')).toHaveLength(0);
  });

  it('enables flow control and acknowledges received frames; restarts the counter on a new stream_start and stops with the stream', () => {
    render(<DesktopTab active />);
    expect(sent('stream_start')[0].ackFlow).toBe(true);

    // The provider forwards every decoded frame to the tracker.
    streamAck.noteFrame(sendMock);
    expect(sent('stream_ack')).toEqual([{ t: 'stream_ack', n: 1 }]);

    // Frames within the 100 ms window are coalesced into one trailing ack.
    vi.advanceTimersByTime(20);
    streamAck.noteFrame(sendMock);
    expect(sent('stream_ack')).toHaveLength(1);
    vi.advanceTimersByTime(80);
    expect(sent('stream_ack')).toEqual([
      { t: 'stream_ack', n: 1 },
      { t: 'stream_ack', n: 2 },
    ]);

    // Watchdog restart: a new stream_start resets the acknowledgement counter to 1.
    nowMs = 5000;
    act(() => {
      vi.advanceTimersByTime(900); // watchdog tick at t=1000
    });
    expect(sent('stream_start')).toHaveLength(2);
    expect(sent('stream_start')[1].ackFlow).toBe(true);
    streamAck.noteFrame(sendMock);
    expect(sent('stream_ack').slice(-1)).toEqual([{ t: 'stream_ack', n: 1 }]);

    // stream_stop (unmount) silences the tracker; late frames are ignored.
    const acksBeforeStop = sent('stream_ack').length;
    cleanup();
    expect(sent('stream_stop')).toHaveLength(1);
    streamAck.noteFrame(sendMock);
    vi.advanceTimersByTime(1000);
    expect(sent('stream_ack')).toHaveLength(acksBeforeStop);
  });
});

describe('DesktopTab — screen is the only controller', () => {
  beforeEach(() => {
    sendMock.mockClear();
    sendInputMock.mockClear();
    vi.useFakeTimers();
    vi.spyOn(performance, 'now').mockImplementation(() => 1000);
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 390 });
    Object.defineProperty(window, 'devicePixelRatio', { configurable: true, value: 2 });
    localStorage.clear();
    streamAck.stop();
  });

  afterEach(() => {
    cleanup();
    streamAck.stop();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
    streamStore.dispose();
  });

  it('renders no touchpad, no mode switcher and no sensitivity control; a tap on the screen sends input', () => {
    const queue = new Map<number, FrameRequestCallback>();
    let rafId = 1;
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      const id = rafId++;
      queue.set(id, cb);
      return id;
    });
    vi.stubGlobal('cancelAnimationFrame', (id: number) => {
      queue.delete(id);
    });
    // Viewport 390×600, frame 800×400 → the image fits to 390×195 at y=202.5.
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      x: 0,
      y: 0,
      left: 0,
      top: 0,
      right: 390,
      bottom: 600,
      width: 390,
      height: 600,
      toJSON: () => ({}),
    } as DOMRect);
    Object.defineProperty(URL, 'createObjectURL', {
      configurable: true,
      writable: true,
      value: vi.fn(() => 'blob:test/frame'),
    });
    Object.defineProperty(URL, 'revokeObjectURL', {
      configurable: true,
      writable: true,
      value: vi.fn(),
    });

    render(<DesktopTab active />);

    // Touchpad, mode switcher and sensitivity button are gone.
    expect(document.querySelector('.touchpad')).toBeNull();
    expect(screen.queryByRole('group', { name: 'Режим управления' })).toBeNull();
    expect(screen.queryByRole('button', { name: /^(Тачпад|Экран|Просмотр)$/ })).toBeNull();
    expect(screen.queryByRole('button', { name: /чувствительн/i })).toBeNull();
    expect(document.querySelector('.touchpad-sens-btn')).toBeNull();
    expect(document.querySelector('.touchpad-controls')).toBeNull();

    // The compact mouse/keyboard dock stays available.
    expect(screen.getByRole('button', { name: /Левая кнопка мыши/ })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Открыть клавиатуру' })).toBeTruthy();

    // A frame arrives → the screen image and the zoom button appear.
    act(() => {
      streamStore.push(header(1), new Uint8Array([1, 2, 3]));
      const callbacks = Array.from(queue.values());
      queue.clear();
      for (const cb of callbacks) cb(0);
    });
    expect(screen.getByAltText('Экран компьютера')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Увеличить изображение до 2×' })).toBeTruthy();
    expect(document.querySelector('.chip-stats')?.textContent).toContain('12 мс');

    // Direct tap in the middle of the screen → left click at the image centre.
    const view = document.querySelector('.screen-viewport') as HTMLElement;
    fireEvent.pointerDown(view, { pointerId: 1, pointerType: 'touch', clientX: 195, clientY: 300, button: 0 });
    fireEvent.pointerUp(view, { pointerId: 1, pointerType: 'touch', clientX: 195, clientY: 300 });
    expect(sendInputMock).toHaveBeenCalledWith({ kind: 'move_abs', x: 0.5, y: 0.5 });
    expect(sendInputMock).toHaveBeenCalledWith({ kind: 'button', button: 'left', action: 'click' });

    // Drag across the screen → held left button + move + release.
    sendInputMock.mockClear();
    fireEvent.pointerDown(view, { pointerId: 2, pointerType: 'touch', clientX: 97.5, clientY: 300, button: 0 });
    fireEvent.pointerMove(view, { pointerId: 2, pointerType: 'touch', clientX: 292.5, clientY: 300 });
    const callbacks = Array.from(queue.values());
    queue.clear();
    act(() => {
      for (const cb of callbacks) cb(0);
    });
    fireEvent.pointerUp(view, { pointerId: 2, pointerType: 'touch', clientX: 292.5, clientY: 300 });
    const kinds = sendInputMock.mock.calls.map(([payload]) => `${String(payload.kind)}:${String(payload.action ?? '')}`);
    expect(kinds[0]).toBe('move_abs:');
    expect(kinds[1]).toBe('button:down');
    expect(kinds[kinds.length - 1]).toBe('button:up');
    expect(sendInputMock).toHaveBeenCalledWith({ kind: 'move_abs', x: 0.75, y: 0.5 });
  });
});
