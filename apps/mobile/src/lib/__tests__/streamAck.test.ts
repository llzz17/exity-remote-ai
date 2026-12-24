import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { STREAM_ACK_INTERVAL_MS, StreamAckTracker } from '../streamAck';

function makeTracker() {
  const tracker = new StreamAckTracker();
  const send = vi.fn((message: Record<string, unknown>) => {
    void message;
    return true;
  });
  const acks = (): { t: string; n: number }[] =>
    send.mock.calls.map(([message]) => ({ t: String(message.t), n: Number(message.n) }));
  return { tracker, send, acks };
}

describe('StreamAckTracker — flow-control acknowledgements', () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  it('ignores frames until a stream is started', () => {
    const { tracker, send } = makeTracker();
    tracker.noteFrame(send);
    tracker.noteFrame(send);
    expect(send).not.toHaveBeenCalled();
    expect(tracker.frames).toBe(0);
    expect(tracker.scheduled).toBe(false);
    expect(tracker.flushSendIfNeeded(send)).toBe(false);
  });

  it('acknowledges the first frame immediately with n=1', () => {
    const { tracker, send } = makeTracker();
    tracker.reset();
    tracker.noteFrame(send);
    expect(send).toHaveBeenCalledTimes(1);
    expect(send).toHaveBeenCalledWith({ t: 'stream_ack', n: 1 });
    expect(tracker.frames).toBe(1);
    expect(tracker.lastAcked).toBe(1);
    expect(tracker.scheduled).toBe(false);
  });

  it('throttles bursts to ~100 ms with leading + trailing messages carrying the latest count', () => {
    const { tracker, send, acks } = makeTracker();
    expect(STREAM_ACK_INTERVAL_MS).toBe(100);
    tracker.reset();
    tracker.noteFrame(send); // t=0 → immediate n=1
    expect(acks()).toEqual([{ t: 'stream_ack', n: 1 }]);

    // Five more frames in the next 50 ms: nothing is sent while the window is closed.
    for (let i = 0; i < 5; i += 1) {
      vi.advanceTimersByTime(10);
      tracker.noteFrame(send);
    }
    expect(send).toHaveBeenCalledTimes(1);
    expect(tracker.frames).toBe(6);
    expect(tracker.scheduled).toBe(true);

    vi.advanceTimersByTime(49); // t=99 since the last send
    expect(send).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(1); // t=100 → trailing ack with the latest count
    expect(acks()).toEqual([
      { t: 'stream_ack', n: 1 },
      { t: 'stream_ack', n: 6 },
    ]);
    expect(tracker.scheduled).toBe(false);
  });

  it('never resends when n did not change', () => {
    const { tracker, send } = makeTracker();
    tracker.reset();
    tracker.noteFrame(send);
    expect(send).toHaveBeenCalledTimes(1);
    expect(tracker.flushSendIfNeeded(send)).toBe(false);
    vi.advanceTimersByTime(5000);
    expect(send).toHaveBeenCalledTimes(1);
    expect(tracker.flushSendIfNeeded(send)).toBe(false);
    expect(send).toHaveBeenCalledTimes(1);
  });

  it('caps acknowledgements at about 10 per second under a continuous 60 fps stream', () => {
    const { tracker, send, acks } = makeTracker();
    tracker.reset();
    for (let i = 0; i < 60; i += 1) {
      tracker.noteFrame(send);
      vi.advanceTimersByTime(16);
    }
    // Let a pending trailing acknowledgement fire after the last frame.
    vi.advanceTimersByTime(STREAM_ACK_INTERVAL_MS);
    const list = acks();
    expect(list.length).toBeGreaterThanOrEqual(9);
    expect(list.length).toBeLessThanOrEqual(11);

    const values = list.map((ack) => ack.n);
    // Strictly increasing, never duplicated, and the last ack covers all 60 frames.
    for (let i = 1; i < values.length; i += 1) expect(values[i]).toBeGreaterThan(values[i - 1]);
    expect(values[values.length - 1]).toBe(60);
    expect(tracker.frames).toBe(60);
    expect(tracker.lastAcked).toBe(60);
    for (const ack of list) expect(ack.t).toBe('stream_ack');
  });

  it('resets the counter and cancels a pending trailing ack on reset()', () => {
    const { tracker, send, acks } = makeTracker();
    tracker.reset();
    tracker.noteFrame(send); // n=1 immediate
    vi.advanceTimersByTime(10);
    tracker.noteFrame(send); // n=2 buffered, trailing timer pending

    tracker.reset(); // new stream (e.g. watchdog stream_start)
    expect(tracker.frames).toBe(0);
    expect(tracker.isActive).toBe(true);
    expect(tracker.scheduled).toBe(false);
    vi.advanceTimersByTime(500);
    expect(acks()).toEqual([{ t: 'stream_ack', n: 1 }]);

    tracker.noteFrame(send); // first frame of the new stream → n=1 again
    expect(acks()).toEqual([
      { t: 'stream_ack', n: 1 },
      { t: 'stream_ack', n: 1 },
    ]);
  });

  it('stops acknowledging after stop(), resets the counter and ignores late frames', () => {
    const { tracker, send, acks } = makeTracker();
    tracker.reset();
    tracker.noteFrame(send); // n=1 immediate
    vi.advanceTimersByTime(10);
    tracker.noteFrame(send); // n=2 buffered, trailing timer pending

    tracker.stop();
    expect(tracker.isActive).toBe(false);
    expect(tracker.frames).toBe(0);
    expect(tracker.lastAcked).toBe(-1);
    expect(tracker.scheduled).toBe(false);
    vi.advanceTimersByTime(1000);
    expect(acks()).toEqual([{ t: 'stream_ack', n: 1 }]);

    tracker.noteFrame(send); // late frame after stop → ignored
    vi.advanceTimersByTime(1000);
    expect(acks()).toHaveLength(1);
    expect(tracker.flushSendIfNeeded(send)).toBe(false);
    expect(acks()).toHaveLength(1);
  });

  it('retries a failed acknowledgement while the stream remains active', () => {
    const attempts: number[] = [];
    let deliver = false;
    const send = vi.fn((message: Record<string, unknown>) => {
      attempts.push(Number(message.n));
      return deliver;
    });
    const tracker = new StreamAckTracker();
    tracker.reset();
    tracker.noteFrame(send); // immediate attempt fails → retry scheduled
    expect(attempts).toEqual([1]);
    expect(tracker.scheduled).toBe(true);

    vi.advanceTimersByTime(STREAM_ACK_INTERVAL_MS);
    expect(attempts).toEqual([1, 1]); // still failing → rescheduled
    deliver = true;
    vi.advanceTimersByTime(STREAM_ACK_INTERVAL_MS);
    expect(attempts).toEqual([1, 1, 1]);
    expect(tracker.lastAcked).toBe(1);
    expect(tracker.scheduled).toBe(false);
    tracker.stop();
  });
});
