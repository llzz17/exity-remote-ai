import { useEffect, useRef, useState } from 'react';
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
import { ScreenView, type PlaceholderKind } from './desktop/ScreenView';

interface DesktopTabProps {
  active: boolean;
}

const WATCHDOG_TICK_MS = 1000;

/**
 * Tab 1 — Desktop: live screen stream (requested only while this tab is active)
 * with direct-touch control on the image itself (tap = LMB, drag = LMB drag,
 * hold = RMB, two fingers = scroll/pinch/pan, zoom button) plus the virtual
 * mouse/keyboard dock. There is no touchpad and no mode switcher: the screen
 * is the single controller and takes all available height.
 */
export function DesktopTab({ active }: DesktopTabProps) {
  const { state, enabled: controlsEnabled, send, sendInput } = useExity();
  const [keyboardOpen, setKeyboardOpen] = useState(false);

  const rttRef = useRef(state.rttMs);
  rttRef.current = state.rttMs;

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
    // The quick tunnel has a tight bandwidth budget; LAN is fast.
    // Pick the profile once per stream start from the page origin.
    const profile = streamProfile(
      window.location.hostname,
      window.innerWidth,
      window.devicePixelRatio || 1,
    );

    /** Sends `stream_start` with the stable 30 FPS profile (also used to recover a stalled stream). */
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
      <div className="desktop-body">
        <ScreenView
          live={streaming}
          enabled={controlsEnabled}
          sendInput={sendInput}
          rttMs={state.rttMs}
          placeholderKind={placeholderKind}
          placeholderTitle={placeholderTitle}
          placeholderHint={placeholderHint}
        />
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
