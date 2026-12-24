import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Eye, Gauge, Hand, MousePointer2 } from 'lucide-react';
import { aspectOf } from '../lib/format';
import {
  createStreamWatchdog,
  STREAM_FEEDBACK_MS,
  streamProfile,
  streamWatchdogTick,
  type StreamWatchdog,
} from '../lib/streamConfig';
import { streamAck } from '../lib/streamAck';
import { newRequestId } from '../lib/utils';
import { useExity } from '../state/ExityProvider';
import { streamStore } from '../state/streamStore';
import { ControlDock } from './desktop/ControlDock';
import { ScreenView, type DesktopMode, type PlaceholderKind } from './desktop/ScreenView';
import { Touchpad } from './desktop/Touchpad';

interface DesktopTabProps {
  active: boolean;
}

const MODES: { key: DesktopMode; label: string; icon: typeof MousePointer2 }[] = [
  { key: 'touchpad', label: 'Тачпад', icon: MousePointer2 },
  { key: 'screen', label: 'Экран', icon: Hand },
  { key: 'view', label: 'Просмотр', icon: Eye },
];

const MODE_STORAGE_KEY = 'exity.desktop.mode';
const WATCHDOG_TICK_MS = 1000;

function loadMode(): DesktopMode {
  try {
    const value = localStorage.getItem(MODE_STORAGE_KEY);
    if (value === 'touchpad' || value === 'screen' || value === 'view') return value;
  } catch {
    /* ignore */
  }
  return 'touchpad';
}

/**
 * Tab 1 — Desktop: live screen stream (requested only while this tab is active),
 * three control modes, virtual touchpad, virtual mouse/keyboard dock.
 */
export function DesktopTab({ active }: DesktopTabProps) {
  const { state, enabled: controlsEnabled, send, sendInput } = useExity();
  const [mode, setMode] = useState<DesktopMode>(loadMode);
  const [keyboardOpen, setKeyboardOpen] = useState(false);

  const screenRef = useRef(state.screen);
  screenRef.current = state.screen;
  const rttRef = useRef(state.rttMs);
  rttRef.current = state.rttMs;
  const activeRef = useRef(active);
  activeRef.current = active;

  const streaming =
    active && state.connection === 'connected' && state.agentOnline && state.remoteEnabled;

  /* ---- stream lifecycle: only while Desktop is active and controls are allowed ---- */
  useEffect(() => {
    if (!streaming) {
      streamAck.stop();
      streamStore.clear();
      return;
    }
    let cancelled = false;
    let streamOn = false;
    let feedbackTimer: number | null = null;
    let watchdogTimer: number | null = null;
    let watchdog: StreamWatchdog | null = null;
    // The quick tunnel has a tight bandwidth budget (~1.3 MB/s); LAN is fast.
    // Pick the profile once per stream start from the page origin.
    const profile = streamProfile(
      window.location.hostname,
      window.innerWidth,
      window.devicePixelRatio || 1,
    );

    /** Sends `stream_start` with the current best settings (also used to recover a stalled stream). */
    const requestStream = () => {
      if (cancelled || !streamOn) return;
      // Every stream_start (initial request and watchdog restart) begins a new
      // acknowledgement stream: the agent resets its frame counters and expects
      // acks to start from 1 again.
      streamAck.reset();
      send({
        t: 'stream_start',
        requestId: newRequestId('stream'),
        maxWidth: profile.maxWidth,
        maxHeight: profile.maxHeight,
        quality: profile.quality,
        maxFps: profile.maxFps,
        ackFlow: true,
      });
    };

    const stopFeedback = () => {
      if (feedbackTimer !== null) {
        window.clearInterval(feedbackTimer);
        feedbackTimer = null;
      }
    };

    const stopWatchdog = () => {
      if (watchdogTimer !== null) {
        window.clearInterval(watchdogTimer);
        watchdogTimer = null;
      }
      watchdog = null;
    };

    const start = () => {
      if (streamOn || cancelled) return;
      streamOn = true;
      requestStream();
      stopFeedback();
      feedbackTimer = window.setInterval(() => {
        if (!streamOn || document.hidden) return;
        const rttMs = rttRef.current;
        send({
          t: 'stream_feedback',
          recvFps: streamStore.recvFps(),
          targetFps: profile.maxFps,
          ...(rttMs !== null ? { rttMs } : {}),
        });
      }, STREAM_FEEDBACK_MS);

      /*
       * Stall watchdog: the agent normally adapts on its own, but a lost frame
       * stream (a start message that was dropped, a capture that never resumed
       * after a reconnect) can leave the screen frozen forever. When no new
       * frame has arrived for ~4.5 s, re-send `stream_start` with the same
       * parameters — at most once per 4 s while the stall persists.
       */
      stopWatchdog();
      watchdog = createStreamWatchdog(streamStore.frameCount, performance.now());
      watchdogTimer = window.setInterval(() => {
        if (!streamOn || cancelled || document.hidden || !watchdog) return;
        if (streamWatchdogTick(watchdog, streamStore.frameCount, performance.now())) {
          requestStream();
        }
      }, WATCHDOG_TICK_MS);
    };

    const stop = () => {
      if (!streamOn) return;
      streamOn = false;
      stopFeedback();
      stopWatchdog();
      streamAck.stop();
      send({ t: 'stream_stop' });
    };

    const onVisibility = () => {
      if (document.hidden) stop();
      else start();
    };

    start();
    document.addEventListener('visibilitychange', onVisibility);

    return () => {
      cancelled = true;
      document.removeEventListener('visibilitychange', onVisibility);
      stop();
      streamAck.stop();
      streamStore.clear();
    };
  }, [streaming, send]);

  /* ---- leaving the tab closes the virtual keyboard ---- */
  useEffect(() => {
    if (!active) setKeyboardOpen(false);
  }, [active]);

  /* ---- close the keyboard if controls get disabled ---- */
  useEffect(() => {
    if (!controlsEnabled) setKeyboardOpen(false);
  }, [controlsEnabled]);

  const changeMode = useCallback((next: DesktopMode) => {
    setMode(next);
    try {
      localStorage.setItem(MODE_STORAGE_KEY, next);
    } catch {
      /* ignore quota / privacy mode */
    }
  }, []);

  const aspect = useMemo(() => aspectOf(state.screen.width, state.screen.height), [state.screen.width, state.screen.height]);

  /* ---- placeholder when the stream cannot run ---- */
  let placeholderKind: PlaceholderKind | null = null;
  let placeholderTitle = '';
  let placeholderHint = '';
  if (state.connection !== 'connected') {
    placeholderKind = 'connecting';
    placeholderTitle = state.connection === 'error' ? 'Нет подключения к компьютеру' : 'Подключение к компьютеру…';
    placeholderHint =
      state.connection === 'error'
        ? 'Привязка недействительна. Отсканируйте новый QR-код из панели агента на компьютере.'
        : 'Устанавливаем защищённое соединение через relay.';
  } else if (!state.agentOnline) {
    placeholderKind = 'offline';
    placeholderTitle = 'Компьютер не в сети';
    placeholderHint = 'Агент EXITY на компьютере не запущен или потерял связь. Подключение восстановится автоматически.';
  } else if (state.remoteKnown && !state.remoteEnabled) {
    placeholderKind = 'paused';
    placeholderTitle = 'Удалённый доступ приостановлен на компьютере';
    placeholderHint = 'Включите удалённый доступ в панели агента на компьютере — поток и управление возобновятся автоматически.';
  }

  return (
    <section
      className={`tab-panel desktop-tab ${active ? 'is-active' : ''}`}
      hidden={!active}
      aria-hidden={!active}
    >
      <div className="desktop-topbar">
        <div className="segmented" role="group" aria-label="Режим управления">
          {MODES.map((item) => {
            const Icon = item.icon;
            const selected = mode === item.key;
            return (
              <button
                key={item.key}
                type="button"
                className={`seg-btn ${selected ? 'is-active' : ''}`}
                aria-pressed={selected}
                onClick={() => changeMode(item.key)}
              >
                <Icon size={15} strokeWidth={2.2} aria-hidden="true" />
                <span>{item.label}</span>
              </button>
            );
          })}
        </div>
        <span className="meta-chip" title="Задержка соединения (ping → pong)">
          <Gauge size={13} strokeWidth={2.2} aria-hidden="true" />
          {state.rttMs !== null ? `${state.rttMs} мс` : '—'}
        </span>
      </div>

      <div className="desktop-body">
        <ScreenView
          mode={mode}
          live={streaming}
          enabled={controlsEnabled}
          sendInput={sendInput}
          placeholderKind={placeholderKind}
          placeholderTitle={placeholderTitle}
          placeholderHint={placeholderHint}
        />

        {mode === 'touchpad' && !keyboardOpen ? (
          <Touchpad enabled={controlsEnabled} aspect={aspect} sendInput={sendInput} />
        ) : null}

        {mode === 'screen' && !keyboardOpen ? (
          <div className="desktop-tip">
            <Hand size={14} strokeWidth={2.2} aria-hidden="true" />
            Касание — клик · удерживайте и ведите — перетаскивание · два пальца — масштаб · касание двумя пальцами — ПКМ
          </div>
        ) : null}

        {mode === 'view' && !keyboardOpen ? (
          <div className="desktop-tip">
            <Eye size={14} strokeWidth={2.2} aria-hidden="true" />
            Режим просмотра: ввод не отправляется. Щипок — масштаб, двойное касание или кнопка в углу экрана — 1× ↔ 2×.
          </div>
        ) : null}
      </div>

      <ControlDock
        enabled={controlsEnabled}
        keyboardOpen={keyboardOpen}
        onKeyboardOpenChange={setKeyboardOpen}
        sendInput={sendInput}
      />
    </section>
  );
}
