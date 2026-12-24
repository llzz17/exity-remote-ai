/**
 * Latest-frame-wins screen stream store.
 *
 * Only the Desktop view subscribes (via useSyncExternalStore), so frames
 * never re-render the rest of the app. `snapshot.frame` always points at the
 * newest frame, but listeners are notified at most once per animation frame
 * (the last pushed frame wins): this coalesces bursts of frames into one React
 * render and keeps pointer input responsive while the screen is being touched.
 *
 * Every frame becomes a Blob URL; the previous URL is revoked ~2 s after it
 * has been replaced, which is long enough for the <img> to have committed and
 * started decoding it while keeping memory bounded.
 */
import type { FrameHeader } from '../lib/types';

export interface StreamFrame {
  seq: number;
  ts: number;
  header: FrameHeader;
  url: string;
  /** performance.now() at arrival (ms) */
  receivedAt: number;
  /** local monotonically increasing arrival counter */
  n: number;
}

export interface StreamSnapshot {
  frame: StreamFrame | null;
  version: number;
}

export const REVOKE_DELAY_MS = 2000;

export class StreamStore {
  private listeners = new Set<() => void>();
  private snapshot: StreamSnapshot = { frame: null, version: 0 };
  private retired: { url: string; at: number }[] = [];
  private revokeTimer: ReturnType<typeof setTimeout> | null = null;
  private frameTimes: number[] = [];
  private counter = 0;
  private totalFrames = 0;
  /** Pending requestAnimationFrame handle for coalesced listener notifications. */
  private rafId: number | null = null;

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  };

  getSnapshot = (): StreamSnapshot => this.snapshot;

  push(header: FrameHeader, data: Uint8Array): void {
    let url: string;
    try {
      const blob = new Blob([data as unknown as BlobPart], { type: 'image/jpeg' });
      url = URL.createObjectURL(blob);
    } catch {
      return;
    }
    const previous = this.snapshot.frame;
    if (previous) this.retire(previous.url);
    this.counter += 1;
    this.totalFrames += 1;
    const nowMs = Date.now();
    this.frameTimes.push(nowMs);
    const cutoff = nowMs - 1000;
    while (this.frameTimes.length > 0 && this.frameTimes[0] < cutoff) this.frameTimes.shift();
    const frame: StreamFrame = {
      seq: header.seq,
      ts: header.ts,
      header,
      url,
      receivedAt: typeof performance !== 'undefined' ? performance.now() : nowMs,
      n: this.counter,
    };
    this.snapshot = { frame, version: this.snapshot.version + 1 };
    this.scheduleEmit();
    this.scheduleRevoke();
  }

  /** Drops the current frame (e.g. leaving the Desktop tab or disconnecting). */
  clear(): void {
    this.cancelScheduledEmit();
    const previous = this.snapshot.frame;
    if (previous) this.retire(previous.url);
    this.frameTimes = [];
    if (previous) {
      this.snapshot = { frame: null, version: this.snapshot.version + 1 };
      this.emit();
    }
    this.flushRetired(REVOKE_DELAY_MS);
  }

  /** Frames received during the last second (arrival rate). */
  recvFps(): number {
    const cutoff = Date.now() - 1000;
    let count = 0;
    for (let i = this.frameTimes.length - 1; i >= 0; i -= 1) {
      if (this.frameTimes[i] >= cutoff) count += 1;
    }
    return count;
  }

  get frameCount(): number {
    return this.totalFrames;
  }

  /**
   * Notifies subscribers once on the next animation frame. `snapshot` is already
   * updated, so the single render reads the newest frame. Falls back to a
   * synchronous notification when requestAnimationFrame is unavailable.
   */
  private scheduleEmit(): void {
    if (this.rafId !== null) return;
    if (typeof requestAnimationFrame !== 'function') {
      this.emit();
      return;
    }
    this.rafId = requestAnimationFrame(() => {
      this.rafId = null;
      this.emit();
    });
  }

  private cancelScheduledEmit(): void {
    if (this.rafId === null) return;
    if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(this.rafId);
    this.rafId = null;
  }

  private emit(): void {
    this.listeners.forEach((listener) => {
      try {
        listener();
      } catch {
        /* listeners must never break frame delivery */
      }
    });
  }

  private retire(url: string): void {
    this.retired.push({ url, at: Date.now() });
  }

  private scheduleRevoke(): void {
    if (this.revokeTimer !== null) return;
    this.revokeTimer = setTimeout(() => {
      this.revokeTimer = null;
      this.flushRetired(REVOKE_DELAY_MS);
    }, REVOKE_DELAY_MS);
  }

  private flushRetired(delayMs: number): void {
    const cutoff = Date.now() - delayMs;
    const keep: { url: string; at: number }[] = [];
    for (const item of this.retired) {
      if (item.at <= cutoff) {
        try {
          URL.revokeObjectURL(item.url);
        } catch {
          /* ignore */
        }
      } else {
        keep.push(item);
      }
    }
    this.retired = keep;
    if (keep.length > 0) {
      if (this.revokeTimer !== null) clearTimeout(this.revokeTimer);
      this.revokeTimer = setTimeout(() => {
        this.revokeTimer = null;
        this.flushRetired(REVOKE_DELAY_MS);
      }, Math.max(50, delayMs));
    }
  }

  /** Revokes everything immediately (tests / app teardown). */
  dispose(): void {
    this.cancelScheduledEmit();
    if (this.revokeTimer !== null) {
      clearTimeout(this.revokeTimer);
      this.revokeTimer = null;
    }
    const urls = this.retired.map((item) => item.url);
    if (this.snapshot.frame) urls.push(this.snapshot.frame.url);
    this.retired = [];
    urls.forEach((url) => {
      try {
        URL.revokeObjectURL(url);
      } catch {
        /* ignore */
      }
    });
    this.frameTimes = [];
    this.snapshot = { frame: null, version: this.snapshot.version + 1 };
    this.emit();
  }
}

/** App-wide singleton used by the provider and the Desktop tab. */
export const streamStore = new StreamStore();
