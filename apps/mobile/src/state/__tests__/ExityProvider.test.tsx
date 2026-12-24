// @vitest-environment jsdom
import { act, cleanup, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { b64urlEncode } from '../../lib/crypto';
import { streamAck } from '../../lib/streamAck';
import type { FrameHeader } from '../../lib/types';
import { streamStore } from '../streamStore';

interface FakeHandlers {
  onFrame?: (frame: { header: FrameHeader; data: Uint8Array; receivedAt: number }) => void;
  onUnauthorized?: () => void;
}

interface FakeClientLike {
  handlers: FakeHandlers;
  sent: Array<Record<string, unknown>>;
}

const hoisted = vi.hoisted(() => ({ current: null as FakeClientLike | null }));

vi.mock('../../lib/connection', () => {
  class FakeExityClient {
    connected = false;
    rttMs: number | null = null;
    handlers: FakeHandlers;
    sent: Array<Record<string, unknown>> = [];

    constructor(options: { handlers: FakeHandlers }) {
      this.handlers = options.handlers;
      hoisted.current = this;
    }

    start(): void {}
    stop(): void {}
    dispose(): void {}
    setActive(): void {}
    reconnectNow(): void {}
    onMessage(): () => void {
      return () => {};
    }
    send(message: Record<string, unknown>): boolean {
      this.sent.push(message);
      return true;
    }
  }
  return { ExityClient: FakeExityClient, defaultWsUrl: () => 'ws://test/ws' };
});

import { ExityProvider } from '../ExityProvider';

const CREDS = {
  deviceId: 'dev_smoke01',
  deviceName: 'TEST-PC',
  e2eKey: b64urlEncode(new Uint8Array(32).fill(7)),
  phoneToken: 'phone_token_smoke_123456',
  phoneId: 'phone_smoke_1',
};

function header(seq: number): FrameHeader {
  return {
    t: 'frame',
    seq,
    ts: 1700000000000 + seq,
    w: 936,
    h: 526,
    q: 62,
    fps: 60,
    cursor: { x: 0.5, y: 0.5, visible: true },
    screen: { width: 1920, height: 1080 },
  };
}

function deliverFrame(seq: number): void {
  const client = hoisted.current;
  if (!client?.handlers.onFrame) throw new Error('fake client is not ready');
  act(() => {
    client.handlers.onFrame?.({ header: header(seq), data: new Uint8Array([1, 2, 3]), receivedAt: 0 });
  });
}

function acksSent(): Array<Record<string, unknown>> {
  return (hoisted.current?.sent ?? []).filter((message) => message.t === 'stream_ack');
}

describe('ExityProvider — stream_ack wiring', () => {
  beforeEach(() => {
    localStorage.clear();
    localStorage.setItem('exity.creds.v1', JSON.stringify(CREDS));
    hoisted.current = null;
    streamAck.stop();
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
  });

  afterEach(() => {
    cleanup();
    streamAck.stop();
    streamStore.dispose();
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('acknowledges decoded frames through the encrypted client send() while a stream is active', () => {
    render(
      <ExityProvider>
        <div />
      </ExityProvider>,
    );
    const client = hoisted.current;
    expect(client).not.toBeNull();

    act(() => {
      streamAck.reset();
    });
    deliverFrame(1);
    expect(acksSent()).toEqual([{ t: 'stream_ack', n: 1 }]);
    expect(streamStore.frameCount).toBeGreaterThanOrEqual(1);

    // Frames still reach the store when no stream is active, but no ack is sent.
    act(() => {
      streamAck.stop();
    });
    const sentBefore = client?.sent.length ?? 0;
    deliverFrame(2);
    expect(acksSent()).toHaveLength(1);
    expect(client?.sent.length).toBe(sentBefore);
    expect(streamStore.frameCount).toBeGreaterThanOrEqual(2);
  });

  it('stops acknowledging when the session becomes unauthorized', () => {
    render(
      <ExityProvider>
        <div />
      </ExityProvider>,
    );
    const client = hoisted.current;
    act(() => {
      streamAck.reset();
    });
    deliverFrame(1);
    expect(acksSent()).toHaveLength(1);

    act(() => {
      client?.handlers.onUnauthorized?.();
    });
    if (client) client.sent = [];
    deliverFrame(2);
    expect(acksSent()).toHaveLength(0);
  });
});
