// @vitest-environment jsdom
import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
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

type Outgoing = Record<string, unknown> & { t: string };

function sent(type: string): Outgoing[] {
  return sendMock.mock.calls.map(([message]) => message as Outgoing).filter((message) => message.t === type);
}

describe('DesktopTab — stream lifecycle', () => {
  let nowMs = 0;

  beforeEach(() => {
    nowMs = 0;
    sendMock.mockClear();
    sendInputMock.mockClear();
    vi.useFakeTimers();
    vi.spyOn(performance, 'now').mockImplementation(() => nowMs);
    // iPhone 13 viewport: 390×844 at dpr 2 → 936×800 LAN request (jsdom hostname is localhost).
    Object.defineProperty(window, 'innerWidth', { configurable: true, value: 390 });
    Object.defineProperty(window, 'devicePixelRatio', { configurable: true, value: 2 });
    localStorage.clear();
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.restoreAllMocks();
    streamStore.dispose();
  });

  it('requests 60 fps, quality 62 and 936×800, and reports targetFps 60 in feedback', () => {
    render(<DesktopTab active />);

    const starts = sent('stream_start');
    expect(starts).toHaveLength(1);
    expect(starts[0]).toMatchObject({
      t: 'stream_start',
      maxWidth: 936,
      maxHeight: 800,
      quality: 62,
      maxFps: 60,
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
      targetFps: 60,
      rttMs: 12,
    });
  });

  it('re-sends stream_start with the same settings when frames stall, rate-limited to 4 s', () => {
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
      maxFps: 60,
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
});
