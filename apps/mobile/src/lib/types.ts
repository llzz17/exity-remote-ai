/**
 * EXITY Remote AI — wire protocol types (docs/PROTOCOL.md, v1).
 * Field names mirror the protocol exactly; do not rename.
 */

export interface ScreenSize {
  width: number;
  height: number;
}

export interface CursorPos {
  x: number;
  y: number;
  visible: boolean;
}

export interface FrameHeader {
  t: 'frame';
  seq: number;
  ts: number;
  w: number;
  h: number;
  q: number;
  fps: number;
  cursor: CursorPos;
  screen: ScreenSize;
}

export interface AiInfo {
  configured: boolean;
  model: string;
  workspace: string;
  busy: boolean;
}

export interface StreamInfo {
  active: boolean;
  fps?: number;
  width?: number;
  height?: number;
  quality?: number;
}

export interface HelloMsg {
  t: 'hello';
  protocol: number;
  deviceId: string;
  deviceName: string;
  version: string;
  os: string;
  screen: ScreenSize;
  remoteEnabled: boolean;
  ai: { configured: boolean; model: string; workspace: string };
  stream: { active: boolean };
}

export interface StatusMsg {
  t: 'status';
  remoteEnabled: boolean;
  screen: ScreenSize;
  ai: { configured: boolean; model: string; busy: boolean };
  stream: StreamInfo;
}

export type ToolStatus = 'done' | 'error' | 'denied';

export interface ChatTool {
  callId: string;
  tool: string;
  label: string;
  summary: string;
  status: ToolStatus;
}

export interface ChatMessage {
  id: string;
  role: 'user' | 'assistant';
  content: string;
  ts: number;
  tools?: ChatTool[];
}

export interface ApprovalRequest {
  t: 'approval_request';
  id: string;
  kind: 'tool' | 'file_delete' | (string & {});
  title: string;
  detail: string;
  risk?: 'low' | 'medium' | 'high' | (string & {});
  tool?: string;
  contextId?: string;
  expiresAt: number;
}

export interface ChatHistoryMsg {
  t: 'chat_history';
  messages: ChatMessage[];
}

export interface ChatMessageMsg {
  t: 'chat_message';
  requestId?: string;
  message: ChatMessage;
}

export type AiPhase = 'thinking' | 'tool' | 'approval' | 'finalizing';

export interface AiStatusMsg {
  t: 'ai_status';
  requestId: string;
  phase: AiPhase;
  label?: string;
}

export interface AiDeltaMsg {
  t: 'ai_delta';
  requestId: string;
  text: string;
}

export interface AiToolStartMsg {
  t: 'ai_tool_start';
  requestId: string;
  callId: string;
  tool: string;
  label: string;
  summary: string;
}

export interface AiToolEndMsg {
  t: 'ai_tool_end';
  requestId: string;
  callId: string;
  tool: string;
  label: string;
  summary: string;
  status: ToolStatus;
  detail?: string;
}

export interface AiScreenshotMsg {
  t: 'ai_screenshot';
  requestId: string;
  callId?: string;
  mime: string;
  data: string;
  width: number;
  height: number;
}

export interface AiErrorMsg {
  t: 'ai_error';
  requestId: string;
  code: string;
  message: string;
}

export interface AiDoneMsg {
  t: 'ai_done';
  requestId: string;
  ok: boolean;
  cancelled?: boolean;
}

/* ----------------------------- Files ----------------------------- */

export interface FileEntry {
  name: string;
  path: string;
  type: 'dir' | 'file';
  size: number;
  modified: number | null;
  ext?: string;
}

export interface FileRoot {
  name: string;
  path: string;
}

export interface FilesListMsg {
  t: 'files_list';
  requestId: string;
  ok: boolean;
  path?: string;
  parent?: string | null;
  entries?: FileEntry[];
  roots?: FileRoot[];
  truncated?: boolean;
  error?: string;
}

export interface FilesPreviewMsg {
  t: 'files_preview';
  requestId: string;
  ok: boolean;
  path?: string;
  name?: string;
  kind?: 'text' | 'image' | 'other';
  size?: number;
  modified?: number | null;
  mime?: string;
  content?: string;
  dataUrl?: string;
  truncated?: boolean;
  message?: string;
  error?: string;
}

export interface FilesOpMsg {
  t: 'files_op';
  requestId: string;
  op: 'mkdir' | 'create' | 'rename' | 'delete' | 'set_workspace' | 'reveal' | (string & {});
  ok: boolean;
  path?: string;
  error?: string;
  denied?: boolean;
}

export interface FilesSearchMsg {
  t: 'files_search';
  requestId: string;
  ok: boolean;
  root?: string;
  results?: FileEntry[];
  truncated?: boolean;
  error?: string;
}

export interface PongMsg {
  t: 'pong';
  ts: number;
  serverTs: number;
}

export interface ErrorMsg {
  t: 'error';
  requestId?: string;
  code: string;
  message: string;
}

/** Any decrypted agent → mobile JSON message. Unknown `t` values are ignored. */
export type AgentMessage =
  | HelloMsg
  | StatusMsg
  | PongMsg
  | ErrorMsg
  | ChatHistoryMsg
  | ChatMessageMsg
  | AiStatusMsg
  | AiDeltaMsg
  | AiToolStartMsg
  | AiToolEndMsg
  | AiScreenshotMsg
  | AiErrorMsg
  | AiDoneMsg
  | ApprovalRequest
  | FilesListMsg
  | FilesPreviewMsg
  | FilesOpMsg
  | FilesSearchMsg;

/* --------------------------- Wire helpers --------------------------- */

export interface Envelope {
  n: string;
  c: string;
}

export type ConnectionState = 'disconnected' | 'connecting' | 'connected' | 'pairing' | 'error';

/** Input messages sent as `{t:"input", kind, ...}`. */
export type InputPayload =
  | { kind: 'move_rel'; dx: number; dy: number }
  | { kind: 'move_abs'; x: number; y: number }
  | {
      kind: 'button';
      button: 'left' | 'right' | 'middle';
      action: 'click' | 'double' | 'down' | 'up';
    }
  | { kind: 'wheel'; dx: number; dy: number }
  | { kind: 'key'; name: string }
  | { kind: 'text'; text: string };

export type OutgoingMessage = Record<string, unknown> & { t: string };
