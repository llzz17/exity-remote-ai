/**
 * Screen stream request settings + stall watchdog helpers.
 *
 * Two profiles are selected automatically from the page origin:
 *  - LAN / direct relay (http://<ip>:8787, localhost, self-hosted HTTPS):
 *    60 FPS, 936×526 on a 390×844 phone viewport, q62 — the network is fast. Larger
 *    resolutions/quality were CPU-bound in capture/encode and made 60 FPS
 *    unstable, so the LAN request stays at 936×526 (a 2× zoom button is
 *    available in the UI for reading small text).
 *  - Cloudflare Quick Tunnel (*.trycloudflare.com): the free tunnel carries
 *    roughly 1.3 MB/s here (measured), so 60 FPS at high quality quickly
 *    saturates it and frames stall. A conservative 30 FPS / 936×526 / q56
 *    profile fits the budget and stays smooth; the agent still adapts further
 *    via stream_feedback if the channel gets worse.
 */
import { clamp } from './format';

export const STREAM_QUALITY = 62;
export const STREAM_TARGET_FPS = 60;
export const STREAM_MAX_WIDTH = 1200;
export const STREAM_MAX_HEIGHT = 800;

/** Device-pixel multiplier for the LAN profile width. */
const WIDTH_SCALE = 1.2;
const MIN_WIDTH = 800;
const FALLBACK_VIEWPORT_WIDTH = 390;

/** Cloudflare Quick Tunnel profile: ~1.3 MB/s budget → stable 30 FPS. */
export const TUNNEL_STREAM_QUALITY = 56;
export const TUNNEL_STREAM_TARGET_FPS = 30;
const TUNNEL_WIDTH_SCALE = 1.2;
const TUNNEL_MAX_WIDTH = 960;
const TUNNEL_MAX_HEIGHT = 600;

export interface StreamDimensions {
  maxWidth: number;
  maxHeight: number;
}

export interface StreamProfile extends StreamDimensions {
  quality: number;
  maxFps: number;
}

function normalizedDpr(devicePixelRatio: number): number {
  return Number.isFinite(devicePixelRatio) && devicePixelRatio > 0 ? Math.min(devicePixelRatio, 2) : 1;
}

function normalizedWidth(innerWidth: number): number {
  return Number.isFinite(innerWidth) && innerWidth > 0 ? innerWidth : FALLBACK_VIEWPORT_WIDTH;
}

/** True for the public Cloudflare Quick Tunnel hostname (not LAN/localhost). */
export function isTunnelOrigin(hostname: string): boolean {
  const host = String(hostname || '')
    .trim()
    .toLowerCase()
    .replace(/\.$/, '');
  return host === 'trycloudflare.com' || host.endsWith('.trycloudflare.com');
}

/**
 * LAN resolution request: phone viewport 390×844, dpr 2 → 936×800 request
 * (the agent keeps 16:9 → 936×526), small phones → at least 800 px wide.
 */
export function streamDimensions(innerWidth: number, devicePixelRatio: number): StreamDimensions {
  const maxWidth = clamp(
    Math.round(normalizedWidth(innerWidth) * normalizedDpr(devicePixelRatio) * WIDTH_SCALE),
    MIN_WIDTH,
    STREAM_MAX_WIDTH,
  );
  return { maxWidth, maxHeight: STREAM_MAX_HEIGHT };
}

/**
 * Full stream profile for the current page origin.
 *  - LAN/localhost: 60 FPS, 936×800 (16:9 → 936×526 on a 390×844 viewport), q62.
 *  - Cloudflare Quick Tunnel: 30 FPS, 936×600 (16:9 → 936×526), q56.
 */
export function streamProfile(hostname: string, innerWidth: number, devicePixelRatio: number): StreamProfile {
  if (isTunnelOrigin(hostname)) {
    const maxWidth = clamp(
      Math.round(normalizedWidth(innerWidth) * normalizedDpr(devicePixelRatio) * TUNNEL_WIDTH_SCALE),
      MIN_WIDTH,
      TUNNEL_MAX_WIDTH,
    );
    return {
      maxWidth,
      maxHeight: TUNNEL_MAX_HEIGHT,
      quality: TUNNEL_STREAM_QUALITY,
      maxFps: TUNNEL_STREAM_TARGET_FPS,
    };
  }
  const { maxWidth, maxHeight } = streamDimensions(innerWidth, devicePixelRatio);
  return { maxWidth, maxHeight, quality: STREAM_QUALITY, maxFps: STREAM_TARGET_FPS };
}

/* ------------------------------ Stream watchdog ------------------------------ */

/** How often `stream_feedback` (recvFps + rtt) is sent to the agent. */
export const STREAM_FEEDBACK_MS = 1000;
/** Re-send `stream_start` when no new frame arrived for this long. */
export const STREAM_STALL_MS = 4500;
/** Never re-send `stream_start` more often than this while stalled. */
export const STREAM_RESTART_COOLDOWN_MS = 4000;

export interface StreamWatchdog {
  lastFrameCount: number;
  lastFrameAt: number;
  lastRestartAt: number;
}

/** Starts watching from the current frame counter (no restart before the first stall window). */
export function createStreamWatchdog(frameCount: number, now: number): StreamWatchdog {
  return { lastFrameCount: frameCount, lastFrameAt: now, lastRestartAt: now };
}

/**
 * Advances the watchdog on a periodic tick (mutates `watchdog`).
 * Returns true when the caller should re-send `stream_start` with the same parameters.
 */
export function streamWatchdogTick(watchdog: StreamWatchdog, frameCount: number, now: number): boolean {
  if (frameCount !== watchdog.lastFrameCount) {
    watchdog.lastFrameCount = frameCount;
    watchdog.lastFrameAt = now;
  }
  if (now - watchdog.lastFrameAt < STREAM_STALL_MS) return false;
  if (now - watchdog.lastRestartAt < STREAM_RESTART_COOLDOWN_MS) return false;
  watchdog.lastRestartAt = now;
  return true;
}
