import { describe, expect, it } from 'vitest';
import {
  createStreamWatchdog,
  isTunnelOrigin,
  STREAM_MAX_HEIGHT,
  STREAM_MAX_WIDTH,
  STREAM_QUALITY,
  STREAM_RESTART_COOLDOWN_MS,
  STREAM_STALL_MS,
  STREAM_TARGET_FPS,
  streamDimensions,
  streamProfile,
  streamWatchdogTick,
  TUNNEL_STREAM_MAX_HEIGHT,
  TUNNEL_STREAM_MAX_WIDTH,
  TUNNEL_STREAM_QUALITY,
  TUNNEL_STREAM_TARGET_FPS,
} from '../streamConfig';

describe('stream request settings — stable 30 FPS profiles', () => {
  it('requests 30 fps everywhere (no 60 fps profiles remain)', () => {
    expect(STREAM_TARGET_FPS).toBe(30);
    expect(TUNNEL_STREAM_TARGET_FPS).toBe(30);
    expect(streamProfile('192.168.0.119', 390, 2).maxFps).toBe(30);
    expect(streamProfile('abc-def.trycloudflare.com', 390, 2).maxFps).toBe(30);
  });

  it('LAN profile: 30 fps, quality 62 and 936×800 for a 390×844 viewport', () => {
    expect(STREAM_QUALITY).toBeGreaterThanOrEqual(60);
    expect(STREAM_QUALITY).toBeLessThanOrEqual(64);
    expect(STREAM_QUALITY).toBeLessThanOrEqual(85);
    expect(streamProfile('192.168.0.119', 390, 2)).toEqual({
      maxWidth: 936,
      maxHeight: 800,
      quality: STREAM_QUALITY,
      maxFps: 30,
    });
  });

  it('computes the 390×844 LAN request size (936×800)', () => {
    const dims = streamDimensions(390, 2);
    expect(dims).toEqual({ maxWidth: 936, maxHeight: 800 });
    expect(dims.maxWidth).toBeLessThanOrEqual(STREAM_MAX_WIDTH);
    expect(dims.maxHeight).toBeLessThanOrEqual(STREAM_MAX_HEIGHT);
  });

  it('never requests less than 800 px wide and never exceeds 1200×800', () => {
    expect(streamDimensions(320, 2)).toEqual({ maxWidth: 800, maxHeight: 800 });
    expect(streamDimensions(200, 1)).toEqual({ maxWidth: 800, maxHeight: 800 });
    expect(streamDimensions(430, 3)).toEqual({ maxWidth: 1032, maxHeight: 800 });
    expect(streamDimensions(1280, 2)).toEqual({ maxWidth: 1200, maxHeight: 800 });
  });

  it('handles missing viewport values gracefully', () => {
    expect(streamDimensions(Number.NaN, Number.NaN)).toEqual({ maxWidth: 800, maxHeight: 800 });
    expect(streamDimensions(390, 0)).toEqual({ maxWidth: 800, maxHeight: 800 });
  });

  it('detects Cloudflare Quick Tunnel origins only', () => {
    expect(isTunnelOrigin('something.trycloudflare.com')).toBe(true);
    expect(isTunnelOrigin('SOMETHING.TRYCLOUDFLARE.COM.')).toBe(true);
    expect(isTunnelOrigin('trycloudflare.com')).toBe(true);
    expect(isTunnelOrigin('192.168.0.119')).toBe(false);
    expect(isTunnelOrigin('localhost')).toBe(false);
    expect(isTunnelOrigin('my-trycloudflare.com.evil.example')).toBe(false);
  });

  it('uses a fixed 800×450 / q58 / 30 fps profile over the Quick Tunnel for any viewport', () => {
    expect(TUNNEL_STREAM_MAX_WIDTH).toBe(800);
    expect(TUNNEL_STREAM_MAX_HEIGHT).toBe(450);
    expect(TUNNEL_STREAM_QUALITY).toBe(58);
    expect(TUNNEL_STREAM_TARGET_FPS).toBe(30);
    const expected = { maxWidth: 800, maxHeight: 450, quality: 58, maxFps: 30 };
    expect(streamProfile('abc-def.trycloudflare.com', 390, 2)).toEqual(expected);
    expect(streamProfile('abc-def.trycloudflare.com', 320, 1)).toEqual(expected);
    expect(streamProfile('abc-def.trycloudflare.com', 1280, 2)).toEqual(expected);
    expect(streamProfile('abc-def.trycloudflare.com', Number.NaN, Number.NaN)).toEqual(expected);
  });
});

describe('stream stall watchdog', () => {
  it('does not restart while frames keep arriving', () => {
    const watchdog = createStreamWatchdog(0, 0);
    expect(streamWatchdogTick(watchdog, 10, 1000)).toBe(false);
    expect(streamWatchdogTick(watchdog, 10, 5000)).toBe(false); // last frame was at 1000 → only 4 s
    expect(streamWatchdogTick(watchdog, 10, 5499)).toBe(false); // just under the stall window
    expect(streamWatchdogTick(watchdog, 10, 5500)).toBe(true); // exactly STREAM_STALL_MS since the frame
  });

  it('restarts once after a stall and rate-limits repeats to the cooldown', () => {
    const watchdog = createStreamWatchdog(5, 0);
    expect(streamWatchdogTick(watchdog, 5, STREAM_STALL_MS - 1)).toBe(false);
    expect(streamWatchdogTick(watchdog, 5, STREAM_STALL_MS)).toBe(true);
    expect(streamWatchdogTick(watchdog, 5, STREAM_STALL_MS + 1000)).toBe(false);
    expect(streamWatchdogTick(watchdog, 5, STREAM_STALL_MS + STREAM_RESTART_COOLDOWN_MS - 1)).toBe(false);
    expect(streamWatchdogTick(watchdog, 5, STREAM_STALL_MS + STREAM_RESTART_COOLDOWN_MS)).toBe(true);
  });

  it('recovers as soon as a new frame arrives', () => {
    const watchdog = createStreamWatchdog(5, 0);
    expect(streamWatchdogTick(watchdog, 6, 4000)).toBe(false);
    expect(watchdog.lastFrameAt).toBe(4000);
    expect(streamWatchdogTick(watchdog, 6, 8000)).toBe(false); // only 4 s since the frame
    expect(streamWatchdogTick(watchdog, 6, 8500)).toBe(true); // 4.5 s without a new frame → restart
  });
});
