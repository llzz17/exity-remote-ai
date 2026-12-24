import { afterEach, describe, expect, it, vi } from 'vitest';
import { ExityClient, defaultWsUrl, type ClientHandlers, type DecodedFrame, type PresenceInfo } from '../connection';
import { decryptJson, encryptFrame, encryptJson } from '../crypto';
import type { AgentMessage, FrameHeader } from '../types';

const DEVICE = 'dev_12345678';
const TOKEN = 'phone_token_1234567890';
const KEY = new Uint8Array(32);
for (let i = 0; i < 32; i += 1) KEY[i] = i * 7 + 3;

const HEADER: FrameHeader = {
  t: 'frame',
  seq: 7,
  ts: 1700000000000,
  w: 640,
  h: 360,
  q: 58,
  fps: 14,
  cursor: { x: 0.4, y: 0.6, visible: true },
  screen: { width: 1920, height: 1080 },
};

/** Minimal in-memory WebSocket double driven by the "server" side. */
class FakeSocket {
  static instances: FakeSocket[] = [];
  readonly url: string;
  readyState = 0;
  binaryType = 'blob';
  sent: unknown[] = [];
  onopen: ((event: Event) => void) | null = null;
  onmessage: ((event: { data: unknown }) => void) | null = null;
  onclose: ((event: { code: number; reason?: string }) => void) | null = null;
  onerror: ((event: Event) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    FakeSocket.instances.push(this);
  }

  send(data: unknown): void {
    this.sent.push(data);
  }

  close(code = 1000): void {
    if (this.readyState === 3) return;
    this.readyState = 3;
    this.onclose?.({ code });
  }

  serverOpen(): void {
    this.readyState = 1;
    this.onopen?.(new Event('open'));
  }

  serverSend(data: unknown): void {
    this.onmessage?.({ data });
  }

  serverClose(code = 1006): void {
    this.readyState = 3;
    this.onclose?.({ code });
  }
}

const sleep = (ms: number) => new Promise<void>((resolve) => setTimeout(resolve, ms));

function makeClient(handlers: ClientHandlers, extra: { pingIntervalMs?: number; now?: () => number } = {}): ExityClient {
  return new ExityClient({
    deviceId: DEVICE,
    e2eKey: KEY,
    phoneToken: TOKEN,
    url: 'ws://relay.test/ws',
    WebSocketImpl: FakeSocket as unknown as typeof WebSocket,
    handlers,
    ...extra,
  });
}

async function decryptOutgoing(raw: unknown): Promise<Record<string, unknown>> {
  expect(typeof raw).toBe('string');
  const parsed = JSON.parse(raw as string) as { type: string; payload: { n: string; c: string } };
  expect(parsed.type).toBe('data');
  return decryptJson<Record<string, unknown>>(KEY, DEVICE, parsed.payload);
}

async function connectClient(client: ExityClient): Promise<FakeSocket> {
  client.start();
  const ws = FakeSocket.instances[FakeSocket.instances.length - 1];
  ws.serverOpen();
  ws.serverSend(
    JSON.stringify({
      type: 'auth_ok',
      role: 'mobile',
      deviceId: DEVICE,
      connectionId: 'conn-1',
      agentOnline: true,
      phonesOnline: 1,
    }),
  );
  expect(client.connected).toBe(true);
  return ws;
}

afterEach(() => {
  FakeSocket.instances = [];
  vi.restoreAllMocks();
});

describe('defaultWsUrl', () => {
  it('uses ws on http and wss on https, same origin', () => {
    expect(defaultWsUrl({ protocol: 'http:', host: '192.168.0.119:8787' })).toBe('ws://192.168.0.119:8787/ws');
    expect(defaultWsUrl({ protocol: 'https:', host: 'relay.example.com' })).toBe('wss://relay.example.com/ws');
  });
});

describe('ExityClient — auth & presence', () => {
  it('authenticates with the first plaintext message and handles presence', async () => {
    const states: string[] = [];
    const presence: PresenceInfo[] = [];
    const client = makeClient({
      onState: (state) => states.push(state),
      onPresence: (p) => presence.push(p),
    });
    client.start();
    client.start(); // idempotent — must not open a second socket
    expect(FakeSocket.instances).toHaveLength(1);
    const ws = FakeSocket.instances[0];
    expect(ws.url).toBe('ws://relay.test/ws');
    expect(client.connectionState).toBe('connecting');
    expect(states).toEqual(['connecting']);
    expect(client.send({ t: 'ping', ts: 1 })).toBe(false);

    ws.serverOpen();
    expect(JSON.parse(ws.sent[0] as string)).toEqual({
      type: 'auth',
      role: 'mobile',
      deviceId: DEVICE,
      token: TOKEN,
    });

    ws.serverSend(
      JSON.stringify({
        type: 'auth_ok',
        role: 'mobile',
        deviceId: DEVICE,
        connectionId: 'conn-1',
        agentOnline: true,
        phonesOnline: 2,
      }),
    );
    expect(client.connected).toBe(true);
    expect(client.connectionState).toBe('connected');
    expect(states).toEqual(['connecting', 'connected']);
    expect(presence).toEqual([{ agentOnline: true, phonesOnline: 2 }]);

    ws.serverSend(JSON.stringify({ type: 'presence', agentOnline: false, phonesOnline: 0 }));
    ws.serverSend(JSON.stringify({ type: 'presence', agentOnline: true, phonesOnline: 1 }));
    expect(presence).toEqual([
      { agentOnline: true, phonesOnline: 2 },
      { agentOnline: false, phonesOnline: 0 },
      { agentOnline: true, phonesOnline: 1 },
    ]);
    client.dispose();
  });

  it('treats auth_error as fatal: unauthorized once, error state, no reconnect', async () => {
    const states: string[] = [];
    const authErrors: string[] = [];
    const unauthorized = vi.fn();
    const client = makeClient({
      onState: (state) => states.push(state),
      onAuthError: (reason) => authErrors.push(reason),
      onUnauthorized: unauthorized,
    });
    client.start();
    const ws = FakeSocket.instances[0];
    ws.serverOpen();
    ws.serverSend(JSON.stringify({ type: 'auth_error', error: 'unauthorized' }));
    expect(authErrors).toEqual(['unauthorized']);
    expect(unauthorized).toHaveBeenCalledTimes(1);
    expect(states).toContain('error');
    expect(client.connected).toBe(false);

    // Relay closes with 4401 afterwards — the handler must not fire twice.
    ws.serverClose(4401);
    expect(unauthorized).toHaveBeenCalledTimes(1);
    expect(client.send({ t: 'ping', ts: 1 })).toBe(false);

    // No reconnect attempts after an authorization failure.
    client.reconnectNow();
    await sleep(120);
    expect(FakeSocket.instances).toHaveLength(1);
    client.dispose();
  });

  it('handles a 4401 close without auth_error in the same way', () => {
    const unauthorized = vi.fn();
    const client = makeClient({ onUnauthorized: unauthorized });
    client.start();
    const ws = FakeSocket.instances[0];
    ws.serverOpen();
    ws.serverClose(4401);
    expect(unauthorized).toHaveBeenCalledTimes(1);
    expect(client.connectionState).toBe('error');
    client.dispose();
  });
});

describe('ExityClient — encrypted data and frames', () => {
  it('decrypts agent envelopes, ignores garbage, and delivers frames', async () => {
    const messages: AgentMessage[] = [];
    const frames: DecodedFrame[] = [];
    const client = makeClient({ onMessage: (msg) => messages.push(msg), onFrame: (frame) => frames.push(frame) });
    const ws = await connectClient(client);

    const status = {
      t: 'status',
      remoteEnabled: true,
      screen: { width: 1920, height: 1080 },
      ai: { configured: true, model: 'deepseek-chat', busy: false },
      stream: { active: false },
    };
    const envelope = await encryptJson(KEY, DEVICE, status);
    ws.serverSend(JSON.stringify({ type: 'data', from: 'agent', payload: envelope }));
    await vi.waitFor(() => expect(messages).toHaveLength(1));
    expect(messages[0]).toEqual(status);

    // Wrong-device envelope (different AAD), garbage string and unknown types are ignored.
    const foreign = await encryptJson(KEY, 'someone_else', { t: 'ping', ts: 1 });
    ws.serverSend(JSON.stringify({ type: 'data', from: 'agent', payload: foreign }));
    ws.serverSend(JSON.stringify({ type: 'data', from: 'agent', payload: { n: envelope.n, c: 'AAAA' } }));
    ws.serverSend('not json at all');
    ws.serverSend(JSON.stringify({ type: 'presence' }));
    await sleep(30);
    expect(messages).toHaveLength(1);

    // Binary frame.
    const frame = await encryptFrame(KEY, DEVICE, HEADER, new Uint8Array([1, 2, 3, 4]));
    ws.serverSend(frame.buffer);
    await vi.waitFor(() => expect(frames).toHaveLength(1));
    expect(frames[0].header).toEqual(HEADER);
    expect(Array.from(frames[0].data)).toEqual([1, 2, 3, 4]);

    // Corrupted frame and short frame are ignored gracefully.
    const bad = frame.slice();
    bad[bad.length - 1] ^= 0xff;
    ws.serverSend(bad.buffer);
    ws.serverSend(new Uint8Array([1, 2, 3]).buffer);
    await sleep(30);
    expect(frames).toHaveLength(1);
    client.dispose();
  });

  it('sends encrypted envelopes in order', async () => {
    const client = makeClient({});
    const ws = await connectClient(client);
    expect(client.send({ t: 'input', kind: 'button', button: 'left', action: 'click' })).toBe(true);
    expect(client.send({ t: 'client_hello', protocol: 1, client: 'exity-mobile-pwa/test' })).toBe(true);
    expect(client.send({ t: 'input', kind: 'move_rel', dx: 0.0125, dy: -0.03 })).toBe(true);
    await vi.waitFor(() => expect(ws.sent.length).toBe(4));
    const first = await decryptOutgoing(ws.sent[1]);
    const second = await decryptOutgoing(ws.sent[2]);
    const third = await decryptOutgoing(ws.sent[3]);
    expect(first).toEqual({ t: 'input', kind: 'button', button: 'left', action: 'click' });
    expect(second).toEqual({ t: 'client_hello', protocol: 1, client: 'exity-mobile-pwa/test' });
    expect(third).toEqual({ t: 'input', kind: 'move_rel', dx: 0.0125, dy: -0.03 });
    client.dispose();
  });
});

describe('ExityClient — ping / pong RTT', () => {
  it('sends encrypted app-level pings and measures RTT from pong', async () => {
    let now = 50000;
    const rtts: number[] = [];
    const client = makeClient({ onRtt: (rtt) => rtts.push(rtt) }, { pingIntervalMs: 30, now: () => now });
    const ws = await connectClient(client);

    let ping: Record<string, unknown> | null = null;
    await vi.waitFor(
      async () => {
        for (const raw of ws.sent.slice(1)) {
          const decoded = await decryptOutgoing(raw);
          if (decoded.t === 'ping') {
            ping = decoded;
            break;
          }
        }
        expect(ping).not.toBeNull();
      },
      { timeout: 2000, interval: 25 },
    );
    const pingTs = (ping as unknown as { ts: number }).ts;
    expect(pingTs).toBe(50000);

    now = 50042;
    const pong = await encryptJson(KEY, DEVICE, { t: 'pong', ts: pingTs, serverTs: 50020 });
    ws.serverSend(JSON.stringify({ type: 'data', from: 'agent', payload: pong }));
    await vi.waitFor(() => expect(rtts).toContain(42));
    expect(client.rttMs).toBe(42);
    client.dispose();
  });
});

describe('ExityClient — reconnect & stop', () => {
  it('reconnects with backoff after an unexpected close and re-authenticates', async () => {
    const states: string[] = [];
    const client = makeClient({ onState: (state) => states.push(state) });
    const ws = await connectClient(client);
    ws.serverClose(1006);
    expect(client.connected).toBe(false);
    expect(states[states.length - 1]).toBe('disconnected');

    await vi.waitFor(() => expect(FakeSocket.instances.length).toBe(2), { timeout: 3500, interval: 50 });
    const second = FakeSocket.instances[1];
    expect(second.url).toBe('ws://relay.test/ws');
    second.serverOpen();
    expect(JSON.parse(second.sent[0] as string)).toMatchObject({ type: 'auth', role: 'mobile', token: TOKEN });
    second.serverSend(
      JSON.stringify({
        type: 'auth_ok',
        role: 'mobile',
        deviceId: DEVICE,
        connectionId: 'conn-2',
        agentOnline: true,
        phonesOnline: 1,
      }),
    );
    expect(client.connected).toBe(true);
    expect(states).toEqual(['connecting', 'connected', 'disconnected', 'connecting', 'connected']);
    client.dispose();
  });

  it('stop() closes the socket and prevents further reconnects', async () => {
    const states: string[] = [];
    const client = makeClient({ onState: (state) => states.push(state) });
    const ws = await connectClient(client);
    client.stop();
    expect(ws.readyState).toBe(3);
    expect(client.connected).toBe(false);
    expect(client.connectionState).toBe('disconnected');
    expect(client.send({ t: 'ping', ts: 1 })).toBe(false);
    await sleep(150);
    expect(FakeSocket.instances).toHaveLength(1);
    // A stopped client can be started again.
    client.start();
    expect(FakeSocket.instances).toHaveLength(2);
    client.dispose();
  });

  it('reconnectNow() skips the backoff while the app is active', async () => {
    const client = makeClient({});
    const ws = await connectClient(client);
    ws.serverClose(1006);
    client.reconnectNow();
    expect(FakeSocket.instances).toHaveLength(2);
    expect(client.connectionState).toBe('connecting');
    client.dispose();
  });

  it('setActive(false) suppresses automatic reconnects until the app is active again', async () => {
    const client = makeClient({});
    const ws = await connectClient(client);
    client.setActive(false);
    ws.serverClose(1006);
    await sleep(1100);
    expect(FakeSocket.instances).toHaveLength(1);
    client.setActive(true);
    expect(FakeSocket.instances).toHaveLength(2);
    client.dispose();
  });
});
