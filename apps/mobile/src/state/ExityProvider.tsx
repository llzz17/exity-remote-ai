/**
 * Application state: relay connection, agent status, approvals, toasts (CoreContext)
 * and the AI chat transcript + live request state (AiContext).
 *
 * The split keeps streaming AI deltas from re-rendering the Desktop/Files tabs.
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useReducer,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { b64urlDecode, type PairingPayload } from '../lib/crypto';
import { ExityClient, type DecodedFrame, type PresenceInfo } from '../lib/connection';
import { claimPairing } from '../lib/pairing';
import { clearCreds, loadCreds, saveCreds, type StoredCreds } from '../lib/storage';
import type {
  AgentMessage,
  AiDoneMsg,
  AiErrorMsg,
  AiInfo,
  AiPhase,
  AiScreenshotMsg,
  AiStatusMsg,
  AiToolEndMsg,
  AiToolStartMsg,
  ApprovalRequest,
  ChatHistoryMsg,
  ChatMessage,
  ChatMessageMsg,
  ChatTool,
  ConnectionState,
  HelloMsg,
  OutgoingMessage,
  ScreenSize,
  StatusMsg,
  StreamInfo,
  ToolStatus,
} from '../lib/types';
import { newRequestId } from '../lib/utils';
import { streamAck } from '../lib/streamAck';
import { streamStore } from './streamStore';

/* ------------------------------- Helpers ------------------------------- */

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function safeScreen(value: unknown, fallback: ScreenSize): ScreenSize {
  if (!isRecord(value)) return fallback;
  const width = typeof value.width === 'number' && value.width > 0 ? value.width : fallback.width;
  const height = typeof value.height === 'number' && value.height > 0 ? value.height : fallback.height;
  return { width, height };
}

function safeStream(value: unknown, fallback: StreamInfo): StreamInfo {
  if (!isRecord(value)) return fallback;
  const out: StreamInfo = { active: value.active === true };
  if (typeof value.fps === 'number') out.fps = value.fps;
  if (typeof value.width === 'number') out.width = value.width;
  if (typeof value.height === 'number') out.height = value.height;
  if (typeof value.quality === 'number') out.quality = value.quality;
  return out;
}

function normalizeTool(raw: unknown): ChatTool | null {
  if (!isRecord(raw)) return null;
  if (typeof raw.callId !== 'string' || typeof raw.tool !== 'string') return null;
  const status: ToolStatus = raw.status === 'error' || raw.status === 'denied' ? raw.status : 'done';
  return {
    callId: raw.callId,
    tool: raw.tool,
    label: typeof raw.label === 'string' ? raw.label : raw.tool,
    summary: typeof raw.summary === 'string' ? raw.summary : '',
    status,
  };
}

function normalizeMessage(raw: unknown): ChatMessage | null {
  if (!isRecord(raw)) return null;
  if (typeof raw.id !== 'string' || typeof raw.content !== 'string') return null;
  if (raw.role !== 'user' && raw.role !== 'assistant') return null;
  const msg: ChatMessage = {
    id: raw.id,
    role: raw.role,
    content: raw.content,
    ts: typeof raw.ts === 'number' ? raw.ts : 0,
  };
  if (Array.isArray(raw.tools)) {
    const tools = raw.tools.map(normalizeTool).filter((tool): tool is ChatTool => tool !== null);
    if (tools.length > 0) msg.tools = tools;
  }
  return msg;
}

/* ------------------------------- Core state ------------------------------- */

export type ToastKind = 'info' | 'success' | 'error';

export interface ToastItem {
  id: string;
  kind: ToastKind;
  message: string;
}

export interface CoreState {
  creds: StoredCreds | null;
  connection: ConnectionState;
  connectedAt: number | null;
  /** Set when the relay rejected our token; credentials are cleared. */
  fatalError: string | null;
  agentOnline: boolean;
  phonesOnline: number;
  deviceName: string | null;
  hello: HelloMsg | null;
  remoteEnabled: boolean;
  remoteKnown: boolean;
  screen: ScreenSize;
  ai: AiInfo;
  aiKnown: boolean;
  stream: StreamInfo;
  rttMs: number | null;
  approvals: ApprovalRequest[];
  toasts: ToastItem[];
}

const UNAUTHORIZED_MESSAGE =
  'Привязка недействительна: доступ этого телефона отозван на компьютере. Нажмите «Подготовить привязку телефона по QR-коду» в панели агента и отсканируйте новый QR-код.';

export function makeInitialCore(creds: StoredCreds | null): CoreState {
  return {
    creds,
    connection: 'disconnected',
    connectedAt: null,
    fatalError: null,
    agentOnline: false,
    phonesOnline: 0,
    deviceName: creds?.deviceName ?? null,
    hello: null,
    remoteEnabled: true,
    remoteKnown: false,
    screen: { width: 1920, height: 1080 },
    ai: { configured: true, model: '', busy: false, workspace: '' },
    aiKnown: false,
    stream: { active: false },
    rttMs: null,
    approvals: [],
    toasts: [],
  };
}

type CoreAction =
  | { type: 'creds_changed'; creds: StoredCreds | null }
  | { type: 'connection'; state: ConnectionState }
  | { type: 'presence'; presence: PresenceInfo }
  | { type: 'agent_message'; msg: AgentMessage }
  | { type: 'rtt'; rttMs: number }
  | { type: 'approval_remove'; id: string }
  | { type: 'approvals_prune'; now: number }
  | { type: 'toast_add'; toast: ToastItem }
  | { type: 'toast_remove'; id: string }
  | { type: 'unauthorized' };

function coreReducer(state: CoreState, action: CoreAction): CoreState {
  switch (action.type) {
    case 'creds_changed': {
      const creds = action.creds;
      return {
        ...makeInitialCore(creds),
        // keep transient UI (toasts) while switching credentials
        toasts: state.toasts,
        remoteEnabled: true,
        fatalError: null,
        connection: creds ? 'connecting' : 'disconnected',
      };
    }
    case 'unauthorized':
      return {
        ...makeInitialCore(null),
        toasts: state.toasts,
        fatalError: UNAUTHORIZED_MESSAGE,
        connection: 'error',
      };
    case 'connection': {
      const next = action.state;
      if (next === 'connected') {
        return { ...state, connection: next, connectedAt: Date.now() };
      }
      return {
        ...state,
        connection: next,
        connectedAt: null,
        agentOnline: false,
        phonesOnline: 0,
        hello: null,
        approvals: [],
        rttMs: null,
        ai: { ...state.ai, busy: false },
        stream: { active: false },
      };
    }
    case 'presence': {
      const { agentOnline, phonesOnline } = action.presence;
      if (state.agentOnline === agentOnline && state.phonesOnline === phonesOnline && (agentOnline || state.approvals.length === 0)) {
        return state;
      }
      return {
        ...state,
        agentOnline,
        phonesOnline,
        approvals: agentOnline ? state.approvals : [],
        ai: agentOnline ? state.ai : { ...state.ai, busy: false },
      };
    }
    case 'agent_message':
      return applyCoreMessage(state, action.msg);
    case 'rtt':
      return state.rttMs === action.rttMs ? state : { ...state, rttMs: action.rttMs };
    case 'approval_remove':
      if (!state.approvals.some((item) => item.id === action.id)) return state;
      return { ...state, approvals: state.approvals.filter((item) => item.id !== action.id) };
    case 'approvals_prune': {
      if (state.approvals.length === 0) return state;
      const left = state.approvals.filter((item) => item.expiresAt > action.now);
      return left.length === state.approvals.length ? state : { ...state, approvals: left };
    }
    case 'toast_add':
      return { ...state, toasts: [...state.toasts.slice(-3), action.toast] };
    case 'toast_remove':
      if (!state.toasts.some((item) => item.id === action.id)) return state;
      return { ...state, toasts: state.toasts.filter((item) => item.id !== action.id) };
    default:
      return state;
  }
}

function applyCoreMessage(state: CoreState, msg: AgentMessage): CoreState {
  switch (msg.t) {
    case 'hello': {
      return {
        ...state,
        hello: msg,
        deviceName: msg.deviceName || state.deviceName,
        remoteEnabled: msg.remoteEnabled !== false,
        remoteKnown: true,
        screen: safeScreen(msg.screen, state.screen),
        ai: {
          configured: msg.ai?.configured !== false,
          model: typeof msg.ai?.model === 'string' ? msg.ai.model : '',
          workspace: typeof msg.ai?.workspace === 'string' ? msg.ai.workspace : state.ai.workspace,
          busy: false,
        },
        aiKnown: true,
        stream: safeStream(msg.stream, { active: false }),
      };
    }
    case 'status': {
      const status = msg as StatusMsg;
      return {
        ...state,
        remoteEnabled: status.remoteEnabled !== false,
        remoteKnown: true,
        screen: safeScreen(status.screen, state.screen),
        ai: {
          configured: status.ai?.configured !== false,
          model: typeof status.ai?.model === 'string' ? status.ai.model : state.ai.model,
          busy: status.ai?.busy === true,
          workspace: state.ai.workspace,
        },
        aiKnown: true,
        stream: safeStream(status.stream, { active: false }),
      };
    }
    case 'approval_request': {
      const req = msg as ApprovalRequest;
      if (!req || typeof req.id !== 'string' || typeof req.title !== 'string') return state;
      if (typeof req.expiresAt === 'number' && req.expiresAt <= Date.now()) return state;
      if (state.approvals.some((item) => item.id === req.id)) return state;
      const clean: ApprovalRequest = {
        t: 'approval_request',
        id: req.id,
        kind: typeof req.kind === 'string' ? req.kind : 'tool',
        title: req.title,
        detail: typeof req.detail === 'string' ? req.detail : '',
        risk: req.risk,
        tool: req.tool,
        contextId: req.contextId,
        expiresAt: typeof req.expiresAt === 'number' ? req.expiresAt : Date.now() + 120000,
      };
      return { ...state, approvals: [...state.approvals, clean] };
    }
    case 'error': {
      const err = msg as { message?: string; code?: string };
      const text = err.message || 'Компьютер сообщил об ошибке.';
      const toast: ToastItem = { id: newRequestId('toast'), kind: 'error', message: text };
      return { ...state, toasts: [...state.toasts.slice(-3), toast] };
    }
    default:
      return state;
  }
}

/* ------------------------------- AI state ------------------------------- */

export type LiveToolStatus = 'running' | ToolStatus;

export interface AiLiveTool {
  callId: string;
  tool: string;
  label: string;
  summary: string;
  status: LiveToolStatus;
  detail?: string;
}

export interface AiLiveScreenshot {
  id: string;
  callId?: string;
  dataUrl: string;
  width: number;
  height: number;
}

export interface AiLive {
  activeRequestId: string | null;
  phase: AiPhase | null;
  phaseLabel: string | null;
  draft: string;
  tools: AiLiveTool[];
  screenshots: AiLiveScreenshot[];
  /** ai_done arrived but the final assistant message has not been committed yet. */
  awaitingFinal: boolean;
}

export interface LocalChatMessage extends ChatMessage {
  requestId?: string;
  local?: boolean;
}

export interface AiErrorCard {
  id: string;
  requestId?: string;
  code: string;
  message: string;
  tools: AiLiveTool[];
  ts: number;
}

export interface AiChatState {
  messages: LocalChatMessage[];
  live: AiLive;
  errorCards: AiErrorCard[];
}

export function emptyLive(): AiLive {
  return {
    activeRequestId: null,
    phase: null,
    phaseLabel: null,
    draft: '',
    tools: [],
    screenshots: [],
    awaitingFinal: false,
  };
}

export function makeInitialAi(): AiChatState {
  return { messages: [], live: emptyLive(), errorCards: [] };
}

type AiAction =
  | { type: 'agent_message'; msg: AgentMessage }
  | { type: 'connection'; state: ConnectionState }
  | { type: 'agent_offline' }
  | { type: 'local_send'; requestId: string; text: string; ts: number }
  | { type: 'request_failed'; requestId: string; message: string }
  | { type: 'error_card_remove'; id: string };

function isLive(live: AiLive, requestId: string | undefined): boolean {
  return requestId !== undefined && live.activeRequestId === requestId;
}

function upsertTool(tools: AiLiveTool[], next: AiLiveTool): AiLiveTool[] {
  const idx = tools.findIndex((tool) => tool.callId === next.callId);
  if (idx < 0) return [...tools, next];
  const copy = tools.slice();
  copy[idx] = { ...copy[idx], ...next, detail: next.detail ?? copy[idx].detail };
  return copy;
}

function applyAiMessage(state: AiChatState, msg: AgentMessage): AiChatState {
  switch (msg.t) {
    case 'chat_history': {
      const history = msg as ChatHistoryMsg;
      const list = Array.isArray(history.messages)
        ? history.messages.map(normalizeMessage).filter((m): m is ChatMessage => m !== null)
        : [];
      return { ...state, messages: list, live: emptyLive() };
    }
    case 'chat_message': {
      const envelope = msg as ChatMessageMsg;
      const incoming = normalizeMessage(envelope.message);
      if (!incoming) return state;
      const requestId = typeof envelope.requestId === 'string' ? envelope.requestId : undefined;
      let messages = state.messages;
      if (incoming.role === 'user') {
        const echoed = incoming as LocalChatMessage;
        if (requestId) echoed.requestId = requestId;
        if (requestId) messages = messages.filter((item) => !(item.local && item.requestId === requestId));
        const existing = messages.find((item) => item.id === incoming.id);
        messages = existing
          ? messages.map((item) => (item.id === incoming.id ? { ...item, ...incoming, local: false } : item))
          : [...messages, incoming];
        return { ...state, messages };
      }
      // assistant
      const existing = messages.find((item) => item.id === incoming.id);
      messages = existing
        ? messages.map((item) => (item.id === incoming.id ? { ...item, ...incoming } : item))
        : [...messages, incoming];
      const live = state.live;
      const liveHasContent = live.draft.length > 0 || live.tools.length > 0 || live.screenshots.length > 0;
      const isFinalForActive = live.activeRequestId !== null && (!requestId || requestId === live.activeRequestId);
      const isPendingFinal = live.activeRequestId === null && live.awaitingFinal && liveHasContent;
      if (isFinalForActive || isPendingFinal) {
        return { ...state, messages, live: emptyLive() };
      }
      return { ...state, messages };
    }
    case 'ai_status': {
      const status = msg as AiStatusMsg;
      const requestId = typeof status.requestId === 'string' ? status.requestId : '';
      if (!requestId) return state;
      let live = state.live;
      if (live.activeRequestId !== requestId) {
        // Adopt a request started from another phone (or a missed optimistic record).
        live = { ...emptyLive(), activeRequestId: requestId };
      }
      return {
        ...state,
        live: {
          ...live,
          phase: status.phase,
          phaseLabel: typeof status.label === 'string' && status.label ? status.label : live.phaseLabel,
        },
      };
    }
    case 'ai_delta': {
      const d = msg as { requestId?: string; text?: string };
      if (!isLive(state.live, d.requestId) || typeof d.text !== 'string' || !d.text) return state;
      const draft = state.live.draft + d.text;
      return {
        ...state,
        live: {
          ...state.live,
          draft: draft.length > 400000 ? draft.slice(-400000) : draft,
          phase: state.live.phase ?? 'thinking',
        },
      };
    }
    case 'ai_tool_start': {
      const t = msg as AiToolStartMsg;
      if (!isLive(state.live, t.requestId) || typeof t.callId !== 'string') return state;
      const tool: AiLiveTool = {
        callId: t.callId,
        tool: typeof t.tool === 'string' ? t.tool : 'tool',
        label: typeof t.label === 'string' && t.label ? t.label : 'Действие',
        summary: typeof t.summary === 'string' ? t.summary : '',
        status: 'running',
      };
      return {
        ...state,
        live: {
          ...state.live,
          draft: '',
          tools: upsertTool(state.live.tools, tool),
          phase: 'tool',
          phaseLabel: tool.label,
        },
      };
    }
    case 'ai_tool_end': {
      const t = msg as AiToolEndMsg;
      if (!isLive(state.live, t.requestId) || typeof t.callId !== 'string') return state;
      const status: ToolStatus = t.status === 'error' || t.status === 'denied' ? t.status : 'done';
      const tool: AiLiveTool = {
        callId: t.callId,
        tool: typeof t.tool === 'string' ? t.tool : 'tool',
        label: typeof t.label === 'string' && t.label ? t.label : 'Действие',
        summary: typeof t.summary === 'string' ? t.summary : '',
        status,
        detail: typeof t.detail === 'string' ? t.detail : undefined,
      };
      return {
        ...state,
        live: { ...state.live, tools: upsertTool(state.live.tools, tool) },
      };
    }
    case 'ai_screenshot': {
      const s = msg as AiScreenshotMsg;
      if (!isLive(state.live, s.requestId) || typeof s.data !== 'string' || !s.data) return state;
      const mime = typeof s.mime === 'string' && s.mime.startsWith('image/') ? s.mime : 'image/jpeg';
      const shot: AiLiveScreenshot = {
        id: newRequestId('shot'),
        callId: typeof s.callId === 'string' ? s.callId : undefined,
        dataUrl: `data:${mime};base64,${s.data}`,
        width: typeof s.width === 'number' ? s.width : 0,
        height: typeof s.height === 'number' ? s.height : 0,
      };
      return {
        ...state,
        live: { ...state.live, screenshots: [...state.live.screenshots.slice(-5), shot] },
      };
    }
    case 'ai_error': {
      const e = msg as AiErrorMsg;
      const requestId = typeof e.requestId === 'string' ? e.requestId : '';
      const live = state.live;
      if (live.activeRequestId !== null && requestId && live.activeRequestId !== requestId) return state;
      const card: AiErrorCard = {
        id: newRequestId('err'),
        requestId: requestId || undefined,
        code: typeof e.code === 'string' ? e.code : 'ai_error',
        message: typeof e.message === 'string' && e.message ? e.message : 'Не удалось выполнить запрос AI.',
        tools: live.tools.map((tool) =>
          tool.status === 'running' ? { ...tool, status: 'error' as const } : tool,
        ),
        ts: Date.now(),
      };
      return { ...state, live: emptyLive(), errorCards: [...state.errorCards.slice(-9), card] };
    }
    case 'ai_done': {
      const d = msg as AiDoneMsg;
      const live = state.live;
      if (!isLive(live, d.requestId)) return state;
      if (d.cancelled || !d.ok) return { ...state, live: emptyLive() };
      const hasContent = live.draft.length > 0 || live.tools.length > 0 || live.screenshots.length > 0;
      if (!hasContent) return { ...state, live: emptyLive() };
      // The final assistant message normally arrives before ai_done; if not, hold the
      // draft/tools on screen until it is committed.
      return { ...state, live: { ...live, activeRequestId: null, awaitingFinal: true } };
    }
    default:
      return state;
  }
}

function aiReducer(state: AiChatState, action: AiAction): AiChatState {
  switch (action.type) {
    case 'agent_message':
      return applyAiMessage(state, action.msg);
    case 'connection':
      if (action.state === 'connected') return state;
      if (state.live.activeRequestId === null && state.live.draft === '' && state.live.tools.length === 0 && state.live.screenshots.length === 0 && state.live.awaitingFinal === false) {
        return state;
      }
      return { ...state, live: emptyLive() };
    case 'agent_offline':
      if (state.live.activeRequestId === null && !state.live.awaitingFinal) return state;
      return { ...state, live: emptyLive() };
    case 'local_send': {
      const optimistic: LocalChatMessage = {
        id: `local-${action.requestId}`,
        role: 'user',
        content: action.text,
        ts: action.ts,
        requestId: action.requestId,
        local: true,
      };
      return {
        ...state,
        messages: [...state.messages, optimistic],
        live: { ...emptyLive(), activeRequestId: action.requestId, phase: 'thinking' },
      };
    }
    case 'request_failed': {
      const card: AiErrorCard = {
        id: newRequestId('err'),
        requestId: action.requestId,
        code: 'send_failed',
        message: action.message,
        tools: [],
        ts: Date.now(),
      };
      return {
        ...state,
        live: state.live.activeRequestId === action.requestId ? emptyLive() : state.live,
        errorCards: [...state.errorCards.slice(-9), card],
      };
    }
    case 'error_card_remove':
      if (!state.errorCards.some((card) => card.id === action.id)) return state;
      return { ...state, errorCards: state.errorCards.filter((card) => card.id !== action.id) };
    default:
      return state;
  }
}

/* ------------------------------- Contexts ------------------------------- */

export interface CoreContextValue {
  state: CoreState;
  client: ExityClient | null;
  /** True when input/files/AI may be sent right now. */
  enabled: boolean;
  send: (msg: OutgoingMessage) => boolean;
  sendInput: (payload: Record<string, unknown> & { kind: string }) => boolean;
  pair: (payload: PairingPayload) => Promise<void>;
  unpair: () => void;
  reconnect: () => void;
  decideApproval: (id: string, approved: boolean) => void;
  dismissApproval: (id: string) => void;
  pushToast: (message: string, kind?: ToastKind) => void;
  removeToast: (id: string) => void;
}

export interface AiContextValue {
  messages: LocalChatMessage[];
  live: AiLive;
  errorCards: AiErrorCard[];
  sendAiChat: (text: string) => boolean;
  cancelAi: () => void;
  clearAi: () => boolean;
  removeErrorCard: (id: string) => void;
}

const CoreContext = createContext<CoreContextValue | null>(null);
const AiContext = createContext<AiContextValue | null>(null);

export function useExity(): CoreContextValue {
  const ctx = useContext(CoreContext);
  if (!ctx) throw new Error('useExity must be used inside <ExityProvider>');
  return ctx;
}

export function useAiChat(): AiContextValue {
  const ctx = useContext(AiContext);
  if (!ctx) throw new Error('useAiChat must be used inside <ExityProvider>');
  return ctx;
}

/* ------------------------------- Provider ------------------------------- */

export function ExityProvider({ children }: { children: ReactNode }) {
  const [core, coreDispatch] = useReducer(coreReducer, undefined, () => makeInitialCore(loadCreds()));
  const [ai, aiDispatch] = useReducer(aiReducer, undefined, makeInitialAi);
  const [client, setClient] = useState<ExityClient | null>(null);
  const clientRef = useRef<ExityClient | null>(null);
  const coreRef = useRef(core);
  const aiRef = useRef(ai);
  coreRef.current = core;
  aiRef.current = ai;

  const creds = core.creds;

  /* ---- client lifecycle (one client per credentials set) ---- */
  const credsKey = creds ? `${creds.deviceId}|${creds.e2eKey}|${creds.phoneToken}` : '';
  useEffect(() => {
    if (!creds) {
      streamAck.stop();
      clientRef.current = null;
      setClient(null);
      return;
    }
    let key: Uint8Array;
    try {
      key = b64urlDecode(creds.e2eKey);
    } catch {
      clearCreds();
      coreDispatch({ type: 'unauthorized' });
      return;
    }
    const instance = new ExityClient({
      deviceId: creds.deviceId,
      e2eKey: key,
      phoneToken: creds.phoneToken,
      handlers: {
        onState: (state) => {
          coreDispatch({ type: 'connection', state });
          aiDispatch({ type: 'connection', state });
          if (state === 'connected') {
            instance.send({ t: 'client_hello', protocol: 1, client: 'exity-mobile-pwa/1.0.0' });
          }
        },
        onPresence: (presence) => {
          coreDispatch({ type: 'presence', presence });
          if (!presence.agentOnline) aiDispatch({ type: 'agent_offline' });
        },
        onMessage: (msg) => {
          coreDispatch({ type: 'agent_message', msg });
          aiDispatch({ type: 'agent_message', msg });
        },
        onFrame: (frame: DecodedFrame) => {
          streamStore.push(frame.header, frame.data);
          // Flow control: count received frames and acknowledge them to the agent
          // (throttled cumulative `stream_ack`; only while a stream is active).
          streamAck.noteFrame((message) => instance.send(message));
        },
        onRtt: (rttMs) => coreDispatch({ type: 'rtt', rttMs }),
        onUnauthorized: () => {
          clearCreds();
          streamAck.stop();
          streamStore.clear();
          coreDispatch({ type: 'unauthorized' });
          aiDispatch({ type: 'agent_offline' });
        },
      },
    });
    clientRef.current = instance;
    setClient(instance);
    instance.start();

    const onVisibility = () => {
      if (document.visibilityState === 'visible') {
        instance.setActive(true);
      } else {
        instance.setActive(false);
      }
    };
    const onFocus = () => {
      if (document.visibilityState === 'visible') instance.reconnectNow();
    };
    const onOnline = () => instance.reconnectNow();
    const onPageShow = () => {
      if (document.visibilityState === 'visible') instance.reconnectNow();
    };
    document.addEventListener('visibilitychange', onVisibility);
    window.addEventListener('focus', onFocus);
    window.addEventListener('online', onOnline);
    window.addEventListener('pageshow', onPageShow);

    return () => {
      document.removeEventListener('visibilitychange', onVisibility);
      window.removeEventListener('focus', onFocus);
      window.removeEventListener('online', onOnline);
      window.removeEventListener('pageshow', onPageShow);
      streamAck.stop();
      instance.dispose();
      if (clientRef.current === instance) clientRef.current = null;
      setClient(null);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [credsKey]);

  /* ---- prune expired approvals ---- */
  const approvalCount = core.approvals.length;
  useEffect(() => {
    if (approvalCount === 0) return;
    const timer = setInterval(() => {
      coreDispatch({ type: 'approvals_prune', now: Date.now() });
    }, 500);
    return () => clearInterval(timer);
  }, [approvalCount]);

  /* ---- actions ---- */
  const send = useCallback((msg: OutgoingMessage): boolean => {
    return clientRef.current?.send(msg) ?? false;
  }, []);

  const sendInput = useCallback((payload: Record<string, unknown> & { kind: string }): boolean => {
    const current = coreRef.current;
    if (current.connection !== 'connected' || !current.agentOnline || !current.remoteEnabled) return false;
    const clientNow = clientRef.current;
    if (!clientNow || !clientNow.connected) return false;
    return clientNow.send({ t: 'input', ...payload });
  }, []);

  const pushToast = useCallback((message: string, kind: ToastKind = 'info') => {
    const toast: ToastItem = { id: newRequestId('toast'), kind, message };
    coreDispatch({ type: 'toast_add', toast });
    setTimeout(() => coreDispatch({ type: 'toast_remove', id: toast.id }), kind === 'error' ? 5200 : 3600);
  }, []);

  const removeToast = useCallback((id: string) => {
    coreDispatch({ type: 'toast_remove', id });
  }, []);

  const pair = useCallback(async (payload: PairingPayload): Promise<void> => {
    const claim = await claimPairing(payload);
    const next: StoredCreds = {
      deviceId: payload.d,
      deviceName: claim.deviceName || payload.n,
      e2eKey: payload.k,
      phoneToken: claim.phoneToken,
      phoneId: claim.phoneId,
      relayOrigin: typeof location !== 'undefined' ? location.origin : undefined,
    };
    saveCreds(next);
    coreDispatch({ type: 'creds_changed', creds: next });
    aiDispatch({ type: 'connection', state: 'connecting' });
  }, []);

  const unpair = useCallback(() => {
    clearCreds();
    streamStore.clear();
    clientRef.current?.dispose();
    coreDispatch({ type: 'creds_changed', creds: null });
  }, []);

  const reconnect = useCallback(() => {
    clientRef.current?.reconnectNow();
  }, []);

  const decideApproval = useCallback((id: string, approved: boolean) => {
    coreDispatch({ type: 'approval_remove', id });
    clientRef.current?.send({ t: 'approval_decision', id, approved });
  }, []);

  const dismissApproval = useCallback((id: string) => {
    coreDispatch({ type: 'approval_remove', id });
  }, []);

  const sendAiChat = useCallback((rawText: string): boolean => {
    const text = rawText.trim();
    if (!text || text.length > 8000) return false;
    const current = coreRef.current;
    const aiNow = aiRef.current;
    const clientNow = clientRef.current;
    if (!clientNow || !clientNow.connected) {
      return false;
    }
    if (current.connection !== 'connected' || !current.agentOnline || !current.remoteEnabled) return false;
    if (aiNow.live.activeRequestId !== null || current.ai.busy) return false;
    const requestId = newRequestId('ai');
    aiDispatch({ type: 'local_send', requestId, text, ts: Date.now() });
    const ok = clientNow.send({ t: 'ai_chat', requestId, text });
    if (!ok) {
      aiDispatch({ type: 'request_failed', requestId, message: 'Не удалось отправить запрос: соединение с компьютером потеряно.' });
    }
    return ok;
  }, []);

  const cancelAi = useCallback(() => {
    const requestId = aiRef.current.live.activeRequestId;
    clientRef.current?.send(requestId ? { t: 'ai_cancel', requestId } : { t: 'ai_cancel' });
  }, []);

  const clearAi = useCallback((): boolean => {
    const current = coreRef.current;
    const aiNow = aiRef.current;
    if (current.connection !== 'connected' || !current.agentOnline) return false;
    if (aiNow.live.activeRequestId !== null || current.ai.busy) return false;
    return clientRef.current?.send({ t: 'ai_clear' }) ?? false;
  }, []);

  const removeErrorCard = useCallback((id: string) => {
    aiDispatch({ type: 'error_card_remove', id });
  }, []);

  const enabled = core.connection === 'connected' && core.agentOnline && core.remoteEnabled;

  const coreValue = useMemo<CoreContextValue>(
    () => ({
      state: core,
      client,
      enabled,
      send,
      sendInput,
      pair,
      unpair,
      reconnect,
      decideApproval,
      dismissApproval,
      pushToast,
      removeToast,
    }),
    [core, client, enabled, send, sendInput, pair, unpair, reconnect, decideApproval, dismissApproval, pushToast, removeToast],
  );

  const aiValue = useMemo<AiContextValue>(
    () => ({
      messages: ai.messages,
      live: ai.live,
      errorCards: ai.errorCards,
      sendAiChat,
      cancelAi,
      clearAi,
      removeErrorCard,
    }),
    [ai.messages, ai.live, ai.errorCards, sendAiChat, cancelAi, clearAi, removeErrorCard],
  );

  return (
    <CoreContext.Provider value={coreValue}>
      <AiContext.Provider value={aiValue}>{children}</AiContext.Provider>
    </CoreContext.Provider>
  );
}
