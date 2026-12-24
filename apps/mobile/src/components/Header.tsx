import { useMemo, useState } from 'react';
import {
  Activity,
  Bot,
  Download,
  FolderOpen,
  Monitor,
  RefreshCw,
  Smartphone,
  Sparkles,
  Unplug,
  Wifi,
  WifiOff,
} from 'lucide-react';
import { useExity } from '../state/ExityProvider';
import { useInstallPrompt } from '../lib/installPrompt';
import { isStandalone } from '../lib/platform';
import { Logo } from './Logo';
import { Modal } from './Modal';

type AgentTone = 'online' | 'offline' | 'connecting';

function agentTone(connection: string, agentOnline: boolean): AgentTone {
  if (connection === 'connected') return agentOnline ? 'online' : 'offline';
  if (connection === 'connecting') return 'connecting';
  return 'offline';
}

function aiLabel(known: boolean, configured: boolean, busy: boolean, model: string): string {
  if (known && !configured) return 'AI не настроен';
  if (busy) return 'AI работает';
  if (!known) return 'AI…';
  if (/deepseek/i.test(model)) return 'DeepSeek';
  return model ? model.split(/[/-]/)[0] : 'AI';
}

/** Top bar: brand + compact live status pills (tap → details sheet). */
export function Header() {
  const { state } = useExity();
  const [open, setOpen] = useState(false);
  const tone = agentTone(state.connection, state.agentOnline);
  const agentText = tone === 'online' ? 'В сети' : tone === 'connecting' ? 'Подключение…' : 'Не в сети';
  const aiText = aiLabel(state.aiKnown, state.ai.configured, state.ai.busy, state.ai.model);

  return (
    <>
      <header className="app-header">
        <Logo size={34} />
        <button
          type="button"
          className="status-pills"
          onClick={() => setOpen(true)}
          aria-label={`Статус подключения: компьютер ${agentText}, AI: ${aiText}. Открыть подробности`}
        >
          <span className={`status-pill pill-agent tone-${tone}`}>
            <span className="status-dot" aria-hidden="true" />
            <span className="status-text">{agentText}</span>
          </span>
          <span
            className={`status-pill pill-ai ${state.aiKnown && !state.ai.configured ? 'tone-warn' : state.ai.busy ? 'tone-busy' : 'tone-cyan'}`}
          >
            <Sparkles size={13} strokeWidth={2.3} aria-hidden="true" />
            <span className="status-text">{aiText}</span>
          </span>
        </button>
      </header>
      <StatusSheet open={open} onClose={() => setOpen(false)} />
    </>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="status-row">
      <span className="status-row-label">{label}</span>
      <span className="status-row-value">{children}</span>
    </div>
  );
}

function StatusSheet({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { state, reconnect, unpair } = useExity();
  const { canInstall, promptInstall } = useInstallPrompt();
  const [confirmUnpair, setConfirmUnpair] = useState(false);

  const connectionText =
    state.connection === 'connected'
      ? 'Подключено'
      : state.connection === 'connecting'
        ? 'Подключение…'
        : state.connection === 'error'
          ? 'Ошибка авторизации'
          : 'Нет соединения';
  const standalone = useMemo(() => isStandalone(), [open]);

  const closeAll = () => {
    setConfirmUnpair(false);
    onClose();
  };

  return (
    <>
      <Modal open={open && !confirmUnpair} onClose={onClose} title="Состояние системы" variant="sheet">
        <div className="status-sheet">
          <div className="status-hero">
            <div className={`status-hero-icon ${state.connection === 'connected' && state.agentOnline ? 'ok' : 'off'}`}>
              {state.connection === 'connected' && state.agentOnline ? (
                <Wifi size={22} strokeWidth={2.1} />
              ) : (
                <WifiOff size={22} strokeWidth={2.1} />
              )}
            </div>
            <div className="status-hero-text">
              <div className="status-hero-title">{state.deviceName || 'Компьютер'}</div>
              <div className="status-hero-sub">
                {state.connection === 'connected'
                  ? state.agentOnline
                    ? 'Защищённое соединение · сквозное шифрование'
                    : 'Relay на связи, агент на компьютере не в сети'
                  : connectionText}
              </div>
            </div>
          </div>

          <div className="status-card">
            <Row label="Соединение">
              <span className={state.connection === 'connected' ? 'text-ok' : 'text-warn'}>{connectionText}</span>
            </Row>
            <Row label="Агент на компьютере">
              <span className={state.agentOnline ? 'text-ok' : 'text-danger'}>
                {state.agentOnline ? 'В сети' : 'Не в сети'}
              </span>
            </Row>
            <Row label="Задержка (RTT)">{state.rttMs !== null ? `${state.rttMs} мс` : '—'}</Row>
            <Row label="Телефонов онлайн">{state.phonesOnline}</Row>
            <Row label="Удалённый доступ">
              <span className={!state.remoteKnown ? '' : state.remoteEnabled ? 'text-ok' : 'text-danger'}>
                {!state.remoteKnown ? '—' : state.remoteEnabled ? 'Разрешён' : 'Приостановлен на компьютере'}
              </span>
            </Row>
            <Row label="Экран">
              <span className="mono">{state.screen.width}×{state.screen.height}</span>
            </Row>
          </div>

          <div className="status-card">
            <Row label="AI-модель">
              <span className="mono">{state.ai.model || '—'}</span>
            </Row>
            <Row label="DeepSeek">
              <span className={state.aiKnown && !state.ai.configured ? 'text-warn' : 'text-cyan'}>
                {!state.aiKnown ? '—' : state.ai.configured ? 'Настроен' : 'Не настроен'}
              </span>
            </Row>
            <Row label="Рабочая папка AI">
              <span className="mono status-path">{state.ai.workspace || '—'}</span>
            </Row>
            <Row label="Активность AI">
              <span className={state.ai.busy ? 'text-cyan' : ''}>{state.ai.busy ? 'Выполняет задачу' : 'Свободен'}</span>
            </Row>
          </div>

          <div className="status-card">
            <Row label="Версия агента">
              <span className="mono">{state.hello?.version || '—'}</span>
            </Row>
            <Row label="ОС компьютера">
              <span className="mono">{state.hello?.os || '—'}</span>
            </Row>
            <Row label="Relay">
              <span className="mono">{typeof location !== 'undefined' ? location.host : '—'}</span>
            </Row>
            <Row label="Режим">
              <span>{standalone ? 'Установленное приложение' : 'Вкладка браузера'}</span>
            </Row>
          </div>

          <div className="status-actions">
            {canInstall ? (
              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => {
                  void promptInstall();
                  closeAll();
                }}
              >
                <Download size={17} strokeWidth={2.2} aria-hidden="true" />
                Установить приложение
              </button>
            ) : null}
            <button
              type="button"
              className="btn btn-secondary"
              onClick={() => {
                reconnect();
                closeAll();
              }}
            >
              <RefreshCw size={17} strokeWidth={2.2} aria-hidden="true" />
              Переподключиться
            </button>
            <button type="button" className="btn btn-danger-ghost" onClick={() => setConfirmUnpair(true)}>
              <Unplug size={17} strokeWidth={2.2} aria-hidden="true" />
              Отвязать телефон
            </button>
          </div>

          <p className="status-footnote">
            <Smartphone size={13} strokeWidth={2.2} aria-hidden="true" />
            Ключ шифрования хранится только на этом телефоне и компьютере.
          </p>
        </div>
      </Modal>

      <Modal
        open={confirmUnpair}
        onClose={() => setConfirmUnpair(false)}
        title="Отвязать телефон?"
        icon={<Unplug size={22} strokeWidth={2.1} />}
        footer={
          <div className="modal-actions">
            <button type="button" className="btn btn-secondary" onClick={() => setConfirmUnpair(false)}>
              Отмена
            </button>
            <button
              type="button"
              className="btn btn-danger"
              onClick={() => {
                setConfirmUnpair(false);
                onClose();
                unpair();
              }}
            >
              Отвязать
            </button>
          </div>
        }
      >
        <p className="modal-text">
          Приложение забудет привязку и ключ шифрования. Чтобы снова подключиться, понадобится новый QR-код из
          панели агента на компьютере.
        </p>
        <div className="modal-hint-row">
          <Activity size={15} aria-hidden="true" /> Поток экрана и AI-запросы будут остановлены.
          <Bot size={15} aria-hidden="true" />
          <FolderOpen size={15} aria-hidden="true" />
          <Monitor size={15} aria-hidden="true" />
        </div>
      </Modal>
    </>
  );
}
