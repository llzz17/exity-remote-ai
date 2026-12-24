/**
 * EXITY relay WebSocket client for the phone.
 *
 * - Authenticates with the first plaintext message `{type:"auth", role:"mobile", ...}`.
 * - All app data travels as encrypted envelopes `{type:"data", payload:{n,c}}`.
 * - Binary messages are encrypted screen frames (decrypt only).
 * - Reconnects with exponential backoff + jitter while the app is active.
 */
import { decryptFrame, decryptJson, encryptJson } from './crypto';
import type { AgentMessage, ConnectionState, Envelope, FrameHeader, OutgoingMessage } from './types';

export interface DecodedFrame {
  header: FrameHeader;
  data: Uint8Array;
  receivedAt: number;
}

export interface PresenceInfo {
  agentOnline: boolean;
  phonesOnline: number;
}

export interface ClientHandlers {
  onState?: (state: ConnectionState, detail?: string) => void;
  onPresence?: (presence: PresenceInfo) => void;
  onMessage?: (msg: AgentMessage) => void;
  onFrame?: (frame: DecodedFrame) => void;
  onRtt?: (rttMs: number) => void;
  onAuthError?: (reason: string) => void;
  onUnauthorized?: () => void;
}

export interface ExityClientOptions {
  deviceId: string;
  e2eKey: Uint8Array;
  phoneToken: string;
  url?: string;
  handlers?: ClientHandlers;
  pingIntervalMs?: number;
  authTimeoutMs?: number;
  now?: () => number;
  WebSocketImpl?: typeof WebSocket;
}

const WS_OPEN = 1;
const WS_CONNECTING = 0;

export function defaultWsUrl(loc?: { protocol: string; host: string }): string {
  const location = loc ?? (typeof window !== 'undefined' ? window.location : { protocol: 'http:', host: 'localhost' });
  const scheme = location.protocol === 'https:' ? 'wss' : 'ws';
  return `${scheme}://${location.host}/ws`;
}

export class ExityClient {
  readonly deviceId: string;
  private readonly token: string;
  private readonly key: Uint8Array;
  private readonly url: string;
  private handlers: ClientHandlers;
  private readonly pingIntervalMs: number;
  private readonly authTimeoutMs: number;
  private readonly now: () => number;
  private readonly WS: typeof WebSocket;

  private active = false;
  private ws: WebSocket | null = null;
  private authed = false;
  private unauthorized = false;
  private unauthorizedReported = false;
  private attempt = 0;
  private generation = 0;
  private state: ConnectionState = 'disconnected';

  private reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  private pingTimer: ReturnType<typeof setInterval> | null = null;
  private authTimer: ReturnType<typeof setTimeout> | null = null;
  private sendChain: Promise<void> = Promise.resolve();
  private frameChain: Promise<void> = Promise.resolve();
  private currentRtt: number | null = null;
  private disposed = false;
  private readonly messageListeners = new Set<(msg: AgentMessage) => void>();

  constructor(options: ExityClientOptions) {
    this.deviceId = options.deviceId;
    this.key = options.e2eKey;
    this.token = options.phoneToken;
    this.url = options.url ?? defaultWsUrl();
    this.handlers = options.handlers ?? {};
    this.pingIntervalMs = options.pingIntervalMs ?? 3000;
    this.authTimeoutMs = options.authTimeoutMs ?? 10000;
    this.now = options.now ?? (() => Date.now());
    const WSImpl = options.WebSocketImpl ?? (globalThis as { WebSocket?: typeof WebSocket }).WebSocket;
    if (!WSImpl) throw new Error('WebSocket is not available in this environment');
    this.WS = WSImpl;
  }

  setHandlers(handlers: ClientHandlers): void {
    this.handlers = handlers;
  }

  /**
   * Subscribes to decrypted agent messages (in addition to the main handlers).
   * Used by feature tabs that match request/response traffic by requestId.
   */
  onMessage(listener: (msg: AgentMessage) => void): () => void {
    this.messageListeners.add(listener);
    return () => {
      this.messageListeners.delete(listener);
    };
  }

  get connectionState(): ConnectionState {
    return this.state;
  }

  get connected(): boolean {
    return this.authed && this.ws !== null && this.ws.readyState === WS_OPEN;
  }

  get rttMs(): number | null {
    return this.currentRtt;
  }

  /* ------------------------------ lifecycle ------------------------------ */

  /** Starts connecting (idempotent). */
  start(): void {
    if (this.disposed) return;
    this.active = true;
    if (!this.ws && !this.reconnectTimer) this.connect();
  }

  /** Stops everything; the client may be started again with start(). */
  stop(): void {
    this.active = false;
    this.clearTimers();
    this.teardownSocket();
    this.authed = false;
    this.setState('disconnected');
  }

  /** Permanently stops and ignores later start() calls. */
  dispose(): void {
    this.stop();
    this.disposed = true;
  }

  /** Called when the app becomes visible/online — reconnects without waiting for backoff. */
  reconnectNow(): void {
    if (this.disposed || this.unauthorized) return;
    this.active = true;
    this.clearReconnectTimer();
    const ws = this.ws;
    if (ws && (ws.readyState === WS_OPEN || ws.readyState === WS_CONNECTING)) return;
    this.teardownSocket();
    this.attempt = 0;
    this.connect();
  }

  /** Marks the app as hidden/visible. Going hidden keeps the socket; visible reconnects fast. */
  setActive(active: boolean): void {
    this.active = active;
    if (active) this.reconnectNow();
  }

  /* ------------------------------- sending ------------------------------- */

  /** Encrypts and sends a JSON message. Returns false when not connected. */
  send(message: OutgoingMessage): boolean {
    if (!this.connected) return false;
    const ws = this.ws;
    this.sendChain = this.sendChain
      .then(async () => {
        if (!ws || ws.readyState !== WS_OPEN) return;
        const envelope = await encryptJson(this.key, this.deviceId, message);
        if (ws.readyState !== WS_OPEN) return;
        ws.send(JSON.stringify({ type: 'data', payload: envelope }));
      })
      .catch(() => {
        /* encryption / socket errors must never break the chain */
      });
    return true;
  }

  /* ------------------------------ internals ------------------------------ */

  private setState(state: ConnectionState, detail?: string): void {
    if (this.state === state) return;
    this.state = state;
    this.handlers.onState?.(state, detail);
  }

  private clearReconnectTimer(): void {
    if (this.reconnectTimer !== null) {
      clearTimeout(this.reconnectTimer);
      this.reconnectTimer = null;
    }
  }

  private clearTimers(): void {
    this.clearReconnectTimer();
    if (this.pingTimer !== null) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
    if (this.authTimer !== null) {
      clearTimeout(this.authTimer);
      this.authTimer = null;
    }
  }

  private teardownSocket(): void {
    const ws = this.ws;
    this.ws = null;
    this.generation += 1;
    if (!ws) return;
    ws.onopen = null;
    ws.onmessage = null;
    ws.onclose = null;
    ws.onerror = null;
    try {
      ws.close(1000, 'client_stop');
    } catch {
      /* ignore */
    }
  }

  private connect(): void {
    if (this.disposed || !this.active || this.ws || this.unauthorized) return;
    this.clearReconnectTimer();
    const gen = (this.generation += 1);
    this.setState('connecting');
    let ws: WebSocket;
    try {
      ws = new this.WS(this.url);
    } catch {
      this.setState('disconnected');
      this.scheduleReconnect();
      return;
    }
    ws.binaryType = 'arraybuffer';
    this.ws = ws;

    ws.onopen = () => {
      if (gen !== this.generation) return;
      try {
        ws.send(
          JSON.stringify({
            type: 'auth',
            role: 'mobile',
            deviceId: this.deviceId,
            token: this.token,
          }),
        );
      } catch {
        /* close handler will reconnect */
      }
      if (this.authTimer !== null) clearTimeout(this.authTimer);
      this.authTimer = setTimeout(() => {
        this.authTimer = null;
        if (gen === this.generation && !this.authed && this.ws === ws) {
          this.dropSocket(ws);
        }
      }, this.authTimeoutMs);
    };

    ws.onmessage = (event: MessageEvent) => {
      if (gen !== this.generation) return;
      const data: unknown = event.data;
      if (typeof data === 'string') {
        this.handleText(data, ws);
      } else if (data instanceof ArrayBuffer) {
        this.enqueueBinary(data, gen);
      } else if (typeof Blob !== 'undefined' && data instanceof Blob) {
        data
          .arrayBuffer()
          .then((buffer) => this.enqueueBinary(buffer, gen))
          .catch(() => {});
      }
    };

    ws.onerror = () => {
      /* onclose always follows; nothing to do here */
    };

    ws.onclose = (event: CloseEvent) => {
      if (gen !== this.generation) return;
      this.ws = null;
      this.authed = false;
      if (this.authTimer !== null) {
        clearTimeout(this.authTimer);
        this.authTimer = null;
      }
      this.stopPing();
      this.currentRtt = null;
      if (this.unauthorized || event.code === 4401) {
        this.unauthorized = true;
        this.setState('error', 'unauthorized');
        if (!this.unauthorizedReported) {
          this.unauthorizedReported = true;
          this.handlers.onUnauthorized?.();
        }
        return;
      }
      this.setState('disconnected');
      this.scheduleReconnect();
    };
  }

  /** Closes a stuck socket and lets onclose schedule a reconnect. */
  private dropSocket(ws: WebSocket): void {
    try {
      ws.close();
    } catch {
      /* ignore */
    }
  }

  private scheduleReconnect(): void {
    if (!this.active || this.unauthorized || this.disposed) return;
    if (this.reconnectTimer !== null) return;
    this.attempt += 1;
    const base = Math.min(10000, 800 * 2 ** (this.attempt - 1));
    const jitter = 0.75 + Math.random() * 0.5;
    const delay = Math.min(10000, Math.round(base * jitter));
    this.reconnectTimer = setTimeout(() => {
      this.reconnectTimer = null;
      this.connect();
    }, delay);
  }

  private handleText(text: string, ws: WebSocket): void {
    let raw: unknown;
    try {
      raw = JSON.parse(text);
    } catch {
      return;
    }
    if (typeof raw !== 'object' || raw === null) return;
    const msg = raw as Record<string, unknown>;
    switch (msg.type) {
      case 'auth_ok': {
        if (this.ws !== ws) return;
        this.authed = true;
        this.attempt = 0;
        if (this.authTimer !== null) {
          clearTimeout(this.authTimer);
          this.authTimer = null;
        }
        if (typeof msg.agentOnline === 'boolean' || typeof msg.phonesOnline === 'number') {
          this.handlers.onPresence?.({
            agentOnline: msg.agentOnline === true,
            phonesOnline: typeof msg.phonesOnline === 'number' ? msg.phonesOnline : 0,
          });
        }
        this.setState('connected');
        this.startPing();
        break;
      }
      case 'auth_error': {
        this.unauthorized = true;
        this.authed = false;
        this.handlers.onAuthError?.(typeof msg.error === 'string' ? msg.error : 'unauthorized');
        if (this.authTimer !== null) {
          clearTimeout(this.authTimer);
          this.authTimer = null;
        }
        this.setState('error', 'unauthorized');
        if (!this.unauthorizedReported) {
          this.unauthorizedReported = true;
          this.handlers.onUnauthorized?.();
        }
        this.dropSocket(ws);
        break;
      }
      case 'presence': {
        this.handlers.onPresence?.({
          agentOnline: msg.agentOnline === true,
          phonesOnline: typeof msg.phonesOnline === 'number' ? msg.phonesOnline : 0,
        });
        break;
      }
      case 'data': {
        if (!this.authed) return;
        const payload = msg.payload as Envelope | undefined;
        if (!payload || typeof payload.n !== 'string' || typeof payload.c !== 'string') return;
        decryptJson<AgentMessage>(this.key, this.deviceId, payload)
          .then((decoded) => {
            if (!decoded || typeof decoded !== 'object') return;
            if (decoded.t === 'pong') this.handlePong(decoded.ts);
            this.handlers.onMessage?.(decoded);
            this.messageListeners.forEach((listener) => {
              try {
                listener(decoded);
              } catch {
                /* a feature listener must never break message delivery */
              }
            });
          })
          .catch(() => {
            /* garbage / wrong key / tampered envelope — ignore */
          });
        break;
      }
      default:
        break;
    }
  }

  private enqueueBinary(buffer: ArrayBuffer, gen: number): void {
    // Decrypt sequentially so frames are delivered in order without piling up.
    this.frameChain = this.frameChain
      .then(async () => {
        if (gen !== this.generation) return;
        try {
          const decoded = await decryptFrame(this.key, this.deviceId, buffer);
          if (gen !== this.generation) return;
          this.handlers.onFrame?.({
            header: decoded.header,
            data: decoded.data,
            receivedAt: this.now(),
          });
        } catch {
          /* stale, foreign or corrupted frame — ignore gracefully */
        }
      })
      .catch(() => {});
  }

  private startPing(): void {
    this.stopPing();
    this.pingTimer = setInterval(() => {
      if (!this.connected) return;
      this.send({ t: 'ping', ts: this.now() });
    }, this.pingIntervalMs);
  }

  private stopPing(): void {
    if (this.pingTimer !== null) {
      clearInterval(this.pingTimer);
      this.pingTimer = null;
    }
  }

  private handlePong(ts: unknown): void {
    if (typeof ts !== 'number') return;
    const rtt = this.now() - ts;
    if (rtt >= 0 && rtt < 60000) {
      this.currentRtt = Math.round(rtt);
      this.handlers.onRtt?.(this.currentRtt);
    }
  }
}
