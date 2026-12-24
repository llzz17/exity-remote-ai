import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { FrameHeader } from '../../lib/types';
import { REVOKE_DELAY_MS, StreamStore } from '../streamStore';

function header(seq: number): FrameHeader {
  return {
    t: 'frame',
    seq,
    ts: 1700000000000 + seq,
    w: 1404,
    h: 790,
    q: 75,
    fps: 60,
    cursor: { x: 0.5, y: 0.5, visible: true },
    screen: { width: 1920, height: 1080 },
  };
}

describe('StreamStore — requestAnimationFrame coalescing', () => {
  let queue: Map<number, FrameRequestCallback>;
  let nextId: number;
  let created: string[];
  let revoked: string[];

  beforeEach(() => {
    queue = new Map();
    nextId = 1;
    created = [];
    revoked = [];
    vi.stubGlobal('requestAnimationFrame', (cb: FrameRequestCallback) => {
      const id = nextId;
      nextId += 1;
      queue.set(id, cb);
      return id;
    });
    vi.stubGlobal('cancelAnimationFrame', (id: number) => {
      queue.delete(id);
    });
    vi.spyOn(URL, 'createObjectURL').mockImplementation(() => {
      const url = `blob:test/${created.length + 1}`;
      created.push(url);
      return url;
    });
    vi.spyOn(URL, 'revokeObjectURL').mockImplementation((url: string) => {
      revoked.push(url);
    });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  function flushFrame(): void {
    const callbacks = Array.from(queue.values());
    queue.clear();
    for (const cb of callbacks) cb(0);
  }

  it('keeps the newest frame in the snapshot but notifies listeners once per animation frame', () => {
    const store = new StreamStore();
    const listener = vi.fn();
    store.subscribe(listener);

    store.push(header(1), new Uint8Array([1]));
    store.push(header(2), new Uint8Array([2]));
    store.push(header(3), new Uint8Array([3]));

    // The snapshot is already the latest frame, but listeners are not woken up yet.
    expect(listener).not.toHaveBeenCalled();
    expect(store.getSnapshot().frame?.seq).toBe(3);
    expect(store.getSnapshot().frame?.url).toBe(created[2]);
    expect(queue.size).toBe(1);
    expect(store.frameCount).toBe(3);
    expect(store.recvFps()).toBe(3);

    flushFrame();
    expect(listener).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().frame?.seq).toBe(3);

    // The next frame schedules a new single notification.
    store.push(header(4), new Uint8Array([4]));
    expect(queue.size).toBe(1);
    flushFrame();
    expect(listener).toHaveBeenCalledTimes(2);
    expect(store.getSnapshot().frame?.seq).toBe(4);
    store.dispose();
  });

  it('clear() cancels a pending animation-frame notification and resets synchronously', () => {
    const store = new StreamStore();
    const listener = vi.fn();
    store.subscribe(listener);
    store.push(header(1), new Uint8Array([1]));
    expect(queue.size).toBe(1);

    store.clear();
    expect(queue.size).toBe(0);
    expect(listener).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().frame).toBeNull();
    expect(store.recvFps()).toBe(0);

    // No deferred callback is left behind that could re-notify after clear().
    store.dispose();
    expect(listener).toHaveBeenCalledTimes(2);
    expect(queue.size).toBe(0);
  });

  it('dispose() cancels a pending notification and revokes every blob URL', () => {
    const store = new StreamStore();
    const listener = vi.fn();
    store.subscribe(listener);
    store.push(header(1), new Uint8Array([1]));
    store.push(header(2), new Uint8Array([2]));
    store.dispose();
    expect(queue.size).toBe(0);
    expect(listener).toHaveBeenCalledTimes(1);
    expect(store.getSnapshot().frame).toBeNull();
    expect(revoked).toEqual(created.slice()); // retired + current URL
  });

  it('revokes retired frames only after the grace delay, never the current one', () => {
    vi.useFakeTimers();
    const store = new StreamStore();
    store.push(header(1), new Uint8Array([1]));
    store.push(header(2), new Uint8Array([2]));
    expect(revoked).toEqual([]);

    vi.advanceTimersByTime(REVOKE_DELAY_MS - 1);
    expect(revoked).toEqual([]);

    vi.advanceTimersByTime(1);
    expect(revoked).toEqual([created[0]]);
    expect(store.getSnapshot().frame?.url).toBe(created[1]);
    store.dispose();
  });

  it('falls back to synchronous notifications when requestAnimationFrame is unavailable', () => {
    vi.stubGlobal('requestAnimationFrame', undefined);
    vi.stubGlobal('cancelAnimationFrame', undefined);
    const store = new StreamStore();
    const listener = vi.fn();
    store.subscribe(listener);
    store.push(header(1), new Uint8Array([1]));
    store.push(header(2), new Uint8Array([2]));
    expect(listener).toHaveBeenCalledTimes(2);
    expect(store.getSnapshot().frame?.seq).toBe(2);
    store.dispose();
  });
});
