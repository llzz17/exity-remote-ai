/**
 * Cumulative frame acknowledgements for screen-stream flow control.
 *
 * When the phone requests the stream with `ackFlow: true`, the agent keeps only
 * a small window of frames in flight and waits for acknowledgements before
 * sending more. The phone counts every decrypted frame of the current stream
 * and sends `{ t: 'stream_ack', n }` — `n` is the cumulative number of received
 * frames in this stream (0 at start, +1 per accepted binary frame).
 *
 * Sending policy:
 *  - at most ~10 messages per second (`STREAM_ACK_INTERVAL_MS = 100`);
 *  - the very first frame is acknowledged immediately (leading edge);
 *  - further frames are coalesced into one trailing message carrying the latest
 *    count;
 *  - nothing is sent when `n` did not change since the last acknowledgement;
 *  - the counter is reset by `reset()` on every `stream_start` (including the
 *    DesktopTab watchdog re-request) and cleared by `stop()` on `stream_stop`,
 *    tab switch or disconnect. While stopped, `noteFrame()` is ignored, so no
 *    stale acknowledgement can leak into the next stream.
 */
import type { OutgoingMessage } from './types';

export const STREAM_ACK_INTERVAL_MS = 100;

export type StreamAckSend = (message: OutgoingMessage) => boolean | void;

export interface StreamAckTrackerOptions {
  /** Minimum gap between two acknowledgements (tests may shorten it). */
  intervalMs?: number;
  /** Clock used for throttling (tests may inject one). */
  now?: () => number;
}

export class StreamAckTracker {
  private count = 0;
  /** Last `n` that was actually delivered (-1 = nothing acknowledged yet). */
  private lastSent = -1;
  private lastSentAt = Number.NEGATIVE_INFINITY;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private active = false;
  private readonly intervalMs: number;
  private readonly now: () => number;

  constructor(options: StreamAckTrackerOptions = {}) {
    this.intervalMs = options.intervalMs ?? STREAM_ACK_INTERVAL_MS;
    this.now = options.now ?? (() => Date.now());
  }

  /** Frames received in the current stream (0 after reset/stop). */
  get frames(): number {
    return this.count;
  }

  /** Last acknowledged frame count (-1 before the first acknowledgement). */
  get lastAcked(): number {
    return this.lastSent;
  }

  /** True while a trailing acknowledgement timer is pending. */
  get scheduled(): boolean {
    return this.timer !== null;
  }

  /** True between `reset()` and `stop()`. */
  get isActive(): boolean {
    return this.active;
  }

  /**
   * Starts a new stream: counter back to 0, pending trailing timer cancelled.
   * Called before every `stream_start` (initial request and watchdog restart).
   */
  reset(): void {
    this.clearTimer();
    this.count = 0;
    this.lastSent = -1;
    this.lastSentAt = Number.NEGATIVE_INFINITY;
    this.active = true;
  }

  /**
   * Stops the stream (`stream_stop`, tab switch, disconnect): cancels the
   * pending timer, resets the counter to 0 and ignores further frames until the
   * next `reset()`.
   */
  stop(): void {
    this.clearTimer();
    this.active = false;
    this.count = 0;
    this.lastSent = -1;
    this.lastSentAt = Number.NEGATIVE_INFINITY;
  }

  /**
   * Records one received binary frame. Sends immediately when the throttle
   * window allows it (always for the first frame), otherwise schedules one
   * trailing acknowledgement with the latest count.
   */
  noteFrame(send: StreamAckSend): void {
    if (!this.active) return;
    this.count += 1;
    const elapsed = this.now() - this.lastSentAt;
    if (this.lastSent < 0 || elapsed >= this.intervalMs) {
      const delivered = this.flushSendIfNeeded(send);
      if (!delivered && this.count > this.lastSent) this.schedule(this.intervalMs, send);
      return;
    }
    this.schedule(Math.max(0, this.intervalMs - elapsed), send);
  }

  /**
   * Sends `{ t: 'stream_ack', n }` when there is an unsent frame count and the
   * stream is active. Returns true only when the message was handed to `send`
   * and `send` did not reject it.
   */
  flushSendIfNeeded(send: StreamAckSend): boolean {
    if (!this.active) return false;
    if (this.count <= 0 || this.count === this.lastSent) return false;
    const n = this.count;
    const delivered = send({ t: 'stream_ack', n }) !== false;
    this.lastSentAt = this.now();
    if (delivered) this.lastSent = n;
    return delivered;
  }

  private schedule(delayMs: number, send: StreamAckSend): void {
    if (this.timer !== null) return;
    this.timer = setTimeout(() => {
      this.timer = null;
      if (!this.active) return;
      const delivered = this.flushSendIfNeeded(send);
      // A failed send is retried on the next interval while the stream is active.
      if (!delivered && this.count > this.lastSent) this.schedule(this.intervalMs, send);
    }, Math.max(0, delayMs));
  }

  private clearTimer(): void {
    if (this.timer !== null) {
      clearTimeout(this.timer);
      this.timer = null;
    }
  }
}

/** App-wide tracker used by ExityProvider (frames) and DesktopTab (stream lifecycle). */
export const streamAck = new StreamAckTracker();
