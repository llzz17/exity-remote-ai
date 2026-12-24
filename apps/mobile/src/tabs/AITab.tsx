import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ChangeEvent,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react';
import {
  AlertCircle,
  AlertTriangle,
  AppWindow,
  ArrowUp,
  ArrowUpRight,
  Camera,
  CheckCircle2,
  ChevronDown,
  FileText,
  Globe,
  Loader2,
  Settings,
  ShieldX,
  Sparkles,
  Square,
  Terminal,
  Trash2,
  WifiOff,
  Wrench,
  X,
  XCircle,
} from 'lucide-react';
import { formatClock } from '../lib/format';
import {
  useAiChat,
  useExity,
  type AiErrorCard,
  type AiLiveScreenshot,
  type AiLiveTool,
  type LocalChatMessage,
} from '../state/ExityProvider';
import type { ChatTool, ToolStatus } from '../lib/types';
import { LogoMark } from '../components/Logo';
import { MarkdownView } from '../components/MarkdownView';
import { Modal } from '../components/Modal';

interface AITabProps {
  active: boolean;
}

const MAX_LEN = 8000;
const SUGGESTIONS = [
  'Создай сайт-портфолио в рабочей папке',
  'Открой VS Code и проверь ошибки в проекте',
  'Проанализируй папку с проектом',
  'Найди причину ошибки в логах',
  'Создай файл с заметками',
  'Открой браузер и найди информацию о…',
];

const PHASE_FALLBACK: Record<string, string> = {
  thinking: 'Думаю…',
  tool: 'Выполняю действие…',
  approval: 'Ожидает подтверждения…',
  finalizing: 'Формирую ответ…',
};

function toolGlyph(tool: string) {
  const name = tool.toLowerCase();
  if (/power|shell|cmd|exec|command|bash/.test(name)) return Terminal;
  if (/screenshot|screen|snip/.test(name)) return Camera;
  if (/file|read|write|edit|delete|folder|dir|search|path/.test(name)) return FileText;
  if (/open|launch|app|program|window|focus/.test(name)) return AppWindow;
  if (/web|http|fetch|url|browse|request/.test(name)) return Globe;
  return Wrench;
}

function StatusGlyph({ status, size = 17 }: { status: AiLiveTool['status'] | ToolStatus; size?: number }) {
  if (status === 'running') return <Loader2 size={size} className="spin tool-spinner" aria-label="Выполняется" />;
  if (status === 'error') return <XCircle size={size} className="tool-err" aria-label="Ошибка" />;
  if (status === 'denied') return <ShieldX size={size} className="tool-denied" aria-label="Отклонено" />;
  return <CheckCircle2 size={size} className="tool-ok" aria-label="Готово" />;
}

function statusLabel(status: AiLiveTool['status'] | ToolStatus): string {
  if (status === 'running') return 'выполняется';
  if (status === 'error') return 'ошибка';
  if (status === 'denied') return 'отклонено';
  return 'готово';
}

/* --------------------------- live tool card --------------------------- */

function LiveToolCard({ tool }: { tool: AiLiveTool }) {
  const [open, setOpen] = useState(false);
  const Glyph = toolGlyph(tool.tool);
  const detail = tool.detail && tool.detail.trim().length > 0 ? tool.detail : null;
  return (
    <div className={`tool-card tool-${tool.status}`}>
      <div className="tool-main">
        <span className="tool-glyph" aria-hidden="true">
          <Glyph size={16} strokeWidth={2.1} />
        </span>
        <div className="tool-text">
          <div className="tool-label">
            {tool.label || tool.tool}
            <span className="sr-only"> — {statusLabel(tool.status)}</span>
          </div>
          {tool.summary ? <div className="tool-summary mono">{tool.summary}</div> : null}
        </div>
        <span className="tool-state">
          <StatusGlyph status={tool.status} />
        </span>
      </div>
      {detail ? (
        <>
          <button
            type="button"
            className="tool-toggle"
            aria-expanded={open}
            onClick={() => setOpen((value) => !value)}
          >
            <ChevronDown size={14} strokeWidth={2.4} className={open ? 'rotated' : ''} aria-hidden="true" />
            {open ? 'Скрыть подробности' : tool.status === 'error' ? 'Показать ошибку' : 'Подробности'}
          </button>
          {open ? <pre className="tool-detail">{detail}</pre> : null}
        </>
      ) : null}
    </div>
  );
}

/* ------------------------ persisted assistant tools ------------------------ */

function PersistedTools({ tools }: { tools: ChatTool[] }) {
  const [open, setOpen] = useState(false);
  if (tools.length === 0) return null;
  return (
    <div className="ai-actions">
      <button
        type="button"
        className="ai-actions-toggle"
        aria-expanded={open}
        onClick={() => setOpen((value) => !value)}
      >
        <ChevronDown size={15} strokeWidth={2.4} className={open ? 'rotated' : ''} aria-hidden="true" />
        <span>Действия ({tools.length})</span>
        <span className="ai-actions-meta">
          {tools.filter((tool) => tool.status === 'done').length} готово
          {tools.some((tool) => tool.status !== 'done') ? ` · ${tools.filter((tool) => tool.status !== 'done').length} с замечаниями` : ''}
        </span>
      </button>
      {open ? (
        <div className="ai-actions-list">
          {tools.map((tool) => {
            const Glyph = toolGlyph(tool.tool);
            return (
              <div key={tool.callId} className={`tool-card tool-compact tool-${tool.status}`}>
                <div className="tool-main">
                  <span className="tool-glyph" aria-hidden="true">
                    <Glyph size={15} strokeWidth={2.1} />
                  </span>
                  <div className="tool-text">
                    <div className="tool-label">{tool.label || tool.tool}</div>
                    {tool.summary ? <div className="tool-summary mono">{tool.summary}</div> : null}
                  </div>
                  <span className="tool-state">
                    <StatusGlyph status={tool.status} size={16} />
                  </span>
                </div>
              </div>
            );
          })}
        </div>
      ) : null}
    </div>
  );
}

/* ------------------------------ error card ------------------------------ */

function ErrorCard({ card, onDismiss }: { card: AiErrorCard; onDismiss: () => void }) {
  const isNotConfigured = card.code === 'ai_not_configured';
  return (
    <div className="ai-error-card" role="alert">
      <div className="ai-error-head">
        <span className="ai-error-icon" aria-hidden="true">
          {isNotConfigured ? <Settings size={18} strokeWidth={2.2} /> : <AlertTriangle size={18} strokeWidth={2.2} />}
        </span>
        <div className="ai-error-title">{isNotConfigured ? 'DeepSeek не настроен' : 'Не удалось выполнить запрос'}</div>
        <button type="button" className="ai-error-close" aria-label="Скрыть сообщение об ошибке" onClick={onDismiss}>
          <X size={15} strokeWidth={2.4} />
        </button>
      </div>
      <p className="ai-error-text">{card.message}</p>
      {isNotConfigured ? (
        <p className="ai-error-hint">
          Откройте локальную панель агента на компьютере (трей EXITY → «Панель управления») и сохраните API-ключ
          DeepSeek.
        </p>
      ) : null}
      {card.tools.length > 0 ? (
        <div className="ai-actions-list ai-error-tools">
          {card.tools.map((tool) => (
            <div key={tool.callId} className={`tool-card tool-compact tool-${tool.status === 'running' ? 'error' : tool.status}`}>
              <div className="tool-main">
                <span className="tool-glyph" aria-hidden="true">
                  {(() => {
                    const Glyph = toolGlyph(tool.tool);
                    return <Glyph size={15} strokeWidth={2.1} />;
                  })()}
                </span>
                <div className="tool-text">
                  <div className="tool-label">{tool.label || tool.tool}</div>
                  {tool.summary ? <div className="tool-summary mono">{tool.summary}</div> : null}
                </div>
                <span className="tool-state">
                  <StatusGlyph status={tool.status === 'running' ? 'error' : tool.status} size={16} />
                </span>
              </div>
            </div>
          ))}
        </div>
      ) : null}
    </div>
  );
}

/* ------------------------------ message row ------------------------------ */

function UserBubble({ message }: { message: LocalChatMessage }) {
  return (
    <div className={`ai-row ai-row-user ${message.local ? 'is-pending' : ''}`}>
      <div className="bubble bubble-user">
        <div className="bubble-user-text">{message.content}</div>
        <div className="bubble-meta">
          {message.local ? <Loader2 size={11} className="spin" aria-hidden="true" /> : null}
          {message.ts ? formatClock(message.ts) : ''}
        </div>
      </div>
    </div>
  );
}

function AssistantMessage({ message }: { message: LocalChatMessage }) {
  return (
    <div className="ai-row ai-row-assistant">
      <div className="ai-avatar" aria-hidden="true">
        <LogoMark size={28} glow={false} />
      </div>
      <div className="ai-assistant-body">
        {message.content ? (
          <div className="bubble bubble-assistant">
            <MarkdownView content={message.content} />
          </div>
        ) : null}
        {message.tools && message.tools.length > 0 ? <PersistedTools tools={message.tools} /> : null}
      </div>
    </div>
  );
}

/* --------------------------------- tab --------------------------------- */

/**
 * Tab 2 — AI Assistant: chat transcript, streaming draft, live tool activity,
 * inline screenshots (lightbox), errors and the composer.
 */
export function AITab({ active }: AITabProps) {
  const { state, pushToast } = useExity();
  const { messages, live, errorCards, sendAiChat, cancelAi, clearAi, removeErrorCard } = useAiChat();
  const [text, setText] = useState('');
  const [confirmClear, setConfirmClear] = useState(false);
  const [lightbox, setLightbox] = useState<AiLiveScreenshot | null>(null);

  const scrollRef = useRef<HTMLDivElement | null>(null);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const stickRef = useRef(true);
  const [showJump, setShowJump] = useState(false);

  const enabled = state.connection === 'connected' && state.agentOnline && state.remoteEnabled;
  const busy = live.activeRequestId !== null || state.ai.busy;
  const liveVisible =
    live.activeRequestId !== null ||
    live.awaitingFinal ||
    live.tools.length > 0 ||
    live.screenshots.length > 0 ||
    live.draft.length > 0;
  const empty = messages.length === 0 && errorCards.length === 0 && !liveVisible;

  /* ---- auto-scroll (stick to bottom unless the user scrolled up) ---- */
  useEffect(() => {
    const el = scrollRef.current;
    if (!el || !active) return;
    if (stickRef.current) el.scrollTop = el.scrollHeight;
  }, [
    active,
    messages,
    errorCards.length,
    live.draft,
    live.tools.length,
    live.screenshots.length,
    live.activeRequestId,
    live.awaitingFinal,
  ]);

  useEffect(() => {
    if (active && stickRef.current) {
      const el = scrollRef.current;
      if (el) el.scrollTop = el.scrollHeight;
    }
  }, [active]);

  const onScroll = useCallback(() => {
    const el = scrollRef.current;
    if (!el) return;
    const distance = el.scrollHeight - el.scrollTop - el.clientHeight;
    stickRef.current = distance < 90;
    setShowJump(distance >= 220);
  }, []);

  const jumpToBottom = useCallback(() => {
    const el = scrollRef.current;
    stickRef.current = true;
    setShowJump(false);
    if (el) el.scrollTo({ top: el.scrollHeight, behavior: 'smooth' });
  }, []);

  const resizeTextarea = useCallback(() => {
    const el = textareaRef.current;
    if (!el) return;
    el.style.height = 'auto';
    const max = 132; // ~5 lines
    el.style.height = `${Math.min(el.scrollHeight, max)}px`;
  }, []);

  useEffect(() => {
    resizeTextarea();
  }, [text, resizeTextarea]);

  const onTextChange = useCallback(
    (event: ChangeEvent<HTMLTextAreaElement>) => {
      setText(event.target.value.slice(0, MAX_LEN));
      requestAnimationFrame(resizeTextarea);
    },
    [resizeTextarea],
  );

  const insertSuggestion = useCallback((suggestion: string) => {
    stickRef.current = true;
    setText(suggestion);
    requestAnimationFrame(() => {
      const el = textareaRef.current;
      if (el) {
        el.focus();
        const end = el.value.length;
        try {
          el.setSelectionRange(end, end);
        } catch {
          /* ignore */
        }
      }
    });
  }, []);

  const submit = useCallback(() => {
    const value = text.trim();
    if (!value) return;
    if (!enabled) {
      pushToast(
        state.remoteKnown && !state.remoteEnabled
          ? 'Удалённый доступ приостановлен на компьютере.'
          : 'Компьютер не в сети — запрос не отправлен.',
        'error',
      );
      return;
    }
    if (busy) return;
    stickRef.current = true;
    const ok = sendAiChat(value);
    if (ok) {
      setText('');
      requestAnimationFrame(() => {
        resizeTextarea();
        textareaRef.current?.focus();
      });
    } else {
      pushToast('Не удалось отправить запрос. Проверьте соединение с компьютером.', 'error');
    }
  }, [text, enabled, busy, state.remoteKnown, state.remoteEnabled, sendAiChat, pushToast, resizeTextarea]);

  const onKeyDown = useCallback(
    (event: ReactKeyboardEvent<HTMLTextAreaElement>) => {
      // Mobile keyboards: Enter inserts a newline; hardware keyboards: Cmd/Ctrl+Enter sends.
      if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
        event.preventDefault();
        submit();
      }
    },
    [submit],
  );

  const canSubmit = enabled && !busy && text.trim().length > 0;
  const placeholder = !enabled
    ? 'Компьютер не в сети…'
    : busy
      ? 'AI выполняет задачу…'
      : 'Опишите задачу для AI…';

  const confirmClearChat = useCallback(() => {
    setConfirmClear(false);
    const ok = clearAi();
    if (!ok) pushToast('Не удалось очистить чат: компьютер не в сети или AI ещё работает.', 'error');
  }, [clearAi, pushToast]);

  const statusText = useMemo(() => {
    if (live.phase && (live.phaseLabel || live.phase)) {
      if (live.phase === 'tool') return live.phaseLabel ? `Действие: ${live.phaseLabel}` : PHASE_FALLBACK.tool;
      if (live.phase === 'approval') return live.phaseLabel ? `Ожидает подтверждения: ${live.phaseLabel}` : PHASE_FALLBACK.approval;
      if (live.phase === 'finalizing') return live.phaseLabel || PHASE_FALLBACK.finalizing;
      return live.phaseLabel || PHASE_FALLBACK.thinking;
    }
    if (live.awaitingFinal) return 'Формирую ответ…';
    return 'Думаю…';
  }, [live.phase, live.phaseLabel, live.awaitingFinal]);

  const modelLabel = state.ai.model || 'DeepSeek';
  const canClear = state.aiKnown && messages.length > 0 && !busy && state.connection === 'connected' && state.agentOnline;

  return (
    <section className={`tab-panel ai-tab ${active ? 'is-active' : ''}`} hidden={!active} aria-hidden={!active}>
      <div className="ai-topbar">
        <div className="ai-topbar-title">
          <span className="ai-topbar-name">AI Assistant</span>
          <span className="ai-model-chip" title="Модель DeepSeek">
            <Sparkles size={12} strokeWidth={2.3} aria-hidden="true" />
            <span className="mono">{modelLabel}</span>
          </span>
        </div>
        <button
          type="button"
          className="ai-newchat"
          disabled={!canClear}
          onClick={() => setConfirmClear(true)}
          aria-label="Начать новый чат"
        >
          <Trash2 size={16} strokeWidth={2.1} aria-hidden="true" />
          <span>Новый чат</span>
        </button>
      </div>

      <div className="ai-banners">
        {state.remoteKnown && !state.remoteEnabled ? (
          <div className="banner banner-danger" role="status">
            <AlertCircle size={17} strokeWidth={2.2} aria-hidden="true" />
            <div>
              <strong>Удалённый доступ приостановлен на компьютере.</strong>
              <span> AI-запросы недоступны, пока доступ не включат в панели агента.</span>
            </div>
          </div>
        ) : null}
        {state.connection !== 'connected' || !state.agentOnline ? (
          <div className="banner banner-warn" role="status">
            {state.connection === 'connecting' ? (
              <Loader2 size={17} className="spin" aria-hidden="true" />
            ) : (
              <WifiOff size={17} strokeWidth={2.2} aria-hidden="true" />
            )}
            <div>
              <strong>
                {state.connection === 'connecting'
                  ? 'Подключение к компьютеру…'
                  : state.connection === 'connected'
                    ? 'Компьютер не в сети.'
                    : 'Нет соединения с компьютером.'}
              </strong>
              <span> Запросы станут доступны, когда агент EXITY на компьютере появится в сети.</span>
            </div>
          </div>
        ) : null}
        {state.aiKnown && !state.ai.configured ? (
          <div className="banner banner-warn" role="status">
            <Settings size={17} strokeWidth={2.2} aria-hidden="true" />
            <div>
              <strong>DeepSeek не настроен.</strong>
              <span>
                {' '}
                Откройте локальную панель агента на компьютере (трей EXITY → «Панель управления») и сохраните
                API-ключ DeepSeek.
              </span>
            </div>
          </div>
        ) : null}
      </div>

      <div className="ai-scroll-wrap">
        <div className="ai-scroll" ref={scrollRef} onScroll={onScroll}>
          {empty ? (
            <div className="ai-empty">
              <div className="ai-empty-mark">
                <span className="ai-empty-ring" aria-hidden="true" />
                <LogoMark size={76} />
              </div>
              <h2 className="ai-empty-title">Чем займёмся?</h2>
              <p className="ai-empty-sub">
                Опишите задачу — AI выполнит её на вашем компьютере: откроет программы, разберёт файлы, найдёт ошибки
                в коде. Опасные действия выполняются только с вашего подтверждения.
              </p>
              <div className="ai-chips" role="group" aria-label="Примеры задач">
                {SUGGESTIONS.map((suggestion) => (
                  <button
                    key={suggestion}
                    type="button"
                    className="ai-chip"
                    onClick={() => insertSuggestion(suggestion)}
                  >
                    <span>{suggestion}</span>
                    <ArrowUpRight size={14} strokeWidth={2.3} aria-hidden="true" />
                  </button>
                ))}
              </div>
            </div>
          ) : null}

          {messages.map((message) =>
            message.role === 'user' ? (
              <UserBubble key={message.id} message={message} />
            ) : (
              <AssistantMessage key={message.id} message={message} />
            ),
          )}

          {errorCards.map((card) => (
            <div className="ai-row ai-row-assistant" key={card.id}>
              <div className="ai-avatar" aria-hidden="true">
                <LogoMark size={28} glow={false} />
              </div>
              <div className="ai-assistant-body">
                <ErrorCard card={card} onDismiss={() => removeErrorCard(card.id)} />
              </div>
            </div>
          ))}

          {liveVisible ? (
            <div className="ai-row ai-row-assistant ai-live">
              <div className="ai-avatar" aria-hidden="true">
                <LogoMark size={28} glow={false} />
              </div>
              <div className="ai-assistant-body">
                <div className={`ai-live-status ${live.activeRequestId !== null || live.awaitingFinal ? 'is-active' : ''}`}>
                  {live.activeRequestId !== null || live.awaitingFinal ? (
                    <span className="ai-live-spinner" aria-hidden="true">
                      <Loader2 size={15} className="spin" />
                    </span>
                  ) : (
                    <Sparkles size={15} strokeWidth={2.2} aria-hidden="true" />
                  )}
                  <span className="ai-live-text">{statusText}</span>
                  {live.activeRequestId !== null ? (
                    <span className="ai-live-dots" aria-hidden="true">
                      <i />
                      <i />
                      <i />
                    </span>
                  ) : null}
                </div>

                {live.tools.length > 0 ? (
                  <div className="ai-tools" aria-live="polite">
                    {live.tools.map((tool) => (
                      <LiveToolCard key={tool.callId} tool={tool} />
                    ))}
                  </div>
                ) : null}

                {live.screenshots.length > 0 ? (
                  <div className="ai-shots">
                    {live.screenshots.map((shot) => (
                      <button
                        key={shot.id}
                        type="button"
                        className="ai-shot"
                        onClick={() => setLightbox(shot)}
                        aria-label="Открыть скриншот на весь экран"
                      >
                        <img src={shot.dataUrl} alt="Скриншот экрана компьютера" loading="lazy" />
                        <span className="ai-shot-badge">
                          <Camera size={12} strokeWidth={2.3} aria-hidden="true" />
                          {shot.width && shot.height ? `${shot.width}×${shot.height}` : 'Скриншот'}
                        </span>
                      </button>
                    ))}
                  </div>
                ) : null}

                {live.draft.length > 0 ? (
                  <div className="bubble bubble-assistant bubble-draft">
                    <MarkdownView content={live.draft} />
                    <span className="stream-caret" aria-hidden="true" />
                  </div>
                ) : null}
              </div>
            </div>
          ) : null}

          <div className="ai-scroll-end" aria-hidden="true" />
        </div>

        {showJump ? (
          <button type="button" className="ai-jump" onClick={jumpToBottom} aria-label="Прокрутить к последнему сообщению">
            <ChevronDown size={19} strokeWidth={2.4} />
          </button>
        ) : null}
      </div>

      <div className="ai-composer">
        <div className="ai-composer-box">
          <textarea
            ref={textareaRef}
            className="ai-textarea"
            rows={1}
            value={text}
            onChange={onTextChange}
            onKeyDown={onKeyDown}
            placeholder={placeholder}
            maxLength={MAX_LEN}
            enterKeyHint="enter"
            autoComplete="off"
            autoCorrect="off"
            autoCapitalize="sentences"
            spellCheck={false}
            aria-label="Сообщение для AI-ассистента"
          />
          {busy ? (
            <button
              type="button"
              className="ai-send ai-stop"
              onClick={cancelAi}
              aria-label="Остановить выполнение"
              title="Остановить выполнение"
            >
              <Square size={16} strokeWidth={0} fill="currentColor" aria-hidden="true" />
            </button>
          ) : (
            <button
              type="button"
              className="ai-send"
              onClick={submit}
              disabled={!canSubmit}
              aria-label="Отправить сообщение"
              title="Отправить"
            >
              <ArrowUp size={20} strokeWidth={2.7} aria-hidden="true" />
            </button>
          )}
        </div>
        <div className="ai-composer-meta">
          {text.length > 7000 ? (
            <span className={`ai-counter ${text.length >= MAX_LEN ? 'is-limit' : ''}`}>
              {text.length} / {MAX_LEN}
            </span>
          ) : (
            <span>AI выполняет действия на компьютере · опасное — с подтверждением</span>
          )}
        </div>
      </div>

      <Modal
        open={confirmClear}
        onClose={() => setConfirmClear(false)}
        title="Начать новый чат?"
        icon={<Trash2 size={20} strokeWidth={2.1} />}
        footer={
          <div className="modal-actions">
            <button type="button" className="btn btn-secondary" onClick={() => setConfirmClear(false)}>
              Отмена
            </button>
            <button type="button" className="btn btn-danger" onClick={confirmClearChat}>
              Очистить историю
            </button>
          </div>
        }
      >
        <p className="modal-text">
          История текущего диалога будет удалена на компьютере и на всех подключённых телефонах. Это действие нельзя
          отменить.
        </p>
      </Modal>

      {lightbox ? (
        <div
          className="ai-lightbox"
          role="dialog"
          aria-modal="true"
          aria-label="Скриншот"
          onClick={() => setLightbox(null)}
        >
          <button
            type="button"
            className="ai-lightbox-close"
            aria-label="Закрыть скриншот"
            onClick={() => setLightbox(null)}
          >
            <X size={22} strokeWidth={2.4} />
          </button>
          <img src={lightbox.dataUrl} alt="Скриншот экрана компьютера" onClick={(event) => event.stopPropagation()} />
        </div>
      ) : null}
    </section>
  );
}
