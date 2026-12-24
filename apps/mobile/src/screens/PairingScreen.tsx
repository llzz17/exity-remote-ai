import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Download,
  FolderOpen,
  Loader2,
  MonitorSmartphone,
  QrCode,
  ShieldCheck,
  Smartphone,
  Sparkles,
  WifiOff,
} from 'lucide-react';
import { extractPairingCode, parsePairingPayload, parsePairingInput, type PairingPayload } from '../lib/crypto';
import { useInstallPrompt } from '../lib/installPrompt';
import { installGuide, platform } from '../lib/platform';
import { useExity } from '../state/ExityProvider';
import { LogoMark } from '../components/Logo';
import { ScannerModal } from './ScannerModal';

type Phase = 'idle' | 'claiming' | 'error';

const BROKEN_LINK_MESSAGE =
  'Ссылка привязки повреждена или устарела. Нажмите «Подготовить привязку телефона по QR-коду» в панели агента на компьютере и отсканируйте новый код.';
const CAMERA_HTTPS_NOTE =
  'Камера в браузере доступна только по HTTPS. Отсканируйте QR-код камерой телефона или Google Lens и откройте ссылку по HTTPS.';

function cameraAvailable(): boolean {
  try {
    return (
      typeof window !== 'undefined' &&
      window.isSecureContext === true &&
      typeof navigator.mediaDevices?.getUserMedia === 'function'
    );
  } catch {
    return false;
  }
}

/**
 * Onboarding / pairing screen.
 * - Opened via `<relay>/#pair=…` (phone camera / QR scanner → browser): claims automatically.
 * - Without a hash (e.g. installed app): in-app QR scanner.
 * - The copy adapts to the platform (iOS Safari / Android Chrome / neutral).
 */
export function PairingScreen() {
  const { state, pair } = useExity();
  const plt = useMemo(() => platform(), []);
  const guide = useMemo(() => installGuide(plt), [plt]);
  const { canInstall, promptInstall } = useInstallPrompt();
  const [phase, setPhase] = useState<Phase>('idle');
  const [error, setError] = useState<string | null>(null);
  const [scannerOpen, setScannerOpen] = useState(false);
  const [supported] = useState(cameraAvailable);
  const claimingRef = useRef(false);
  const mountedRef = useRef(true);
  const autostartRef = useRef<string | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const claim = useCallback(
    async (payload: PairingPayload, fromHash: boolean): Promise<void> => {
      if (claimingRef.current) return;
      claimingRef.current = true;
      setError(null);
      setPhase('claiming');
      try {
        await pair(payload);
        if (fromHash) {
          try {
            history.replaceState(null, '', location.pathname + location.search);
          } catch {
            /* ignore */
          }
        }
        // Success: the provider now has credentials and <App /> swaps the screen.
      } catch (err) {
        if (!mountedRef.current) return;
        setError(err instanceof Error && err.message ? err.message : 'Не удалось выполнить привязку. Попробуйте ещё раз.');
        setPhase('error');
      } finally {
        claimingRef.current = false;
      }
    },
    [pair],
  );

  const claimFromHash = useCallback(() => {
    if (typeof window === 'undefined') return;
    const code = extractPairingCode(window.location.hash);
    if (!code) return;
    if (autostartRef.current === code) return;
    autostartRef.current = code;
    let payload: PairingPayload;
    try {
      payload = parsePairingPayload(code);
    } catch {
      setError(BROKEN_LINK_MESSAGE);
      setPhase('error');
      return;
    }
    void claim(payload, true);
  }, [claim]);

  // Auto-claim when the app is opened through a `#pair=` link.
  useEffect(() => {
    claimFromHash();
    const onHashChange = () => claimFromHash();
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, [claimFromHash]);

  const onDetected = useCallback(
    (text: string): boolean => {
      const parsed = parsePairingInput(text);
      if (!parsed) return false;
      setScannerOpen(false);
      void claim(parsed.payload, false);
      return true;
    },
    [claim],
  );

  const shownError = phase === 'error' ? error : state.fatalError;

  if (phase === 'claiming') {
    return (
      <div className="pairing-screen pairing-claiming">
        <div className="pairing-claim-glow" aria-hidden="true" />
        <div className="pairing-claim-card">
          <div className="pairing-claim-mark">
            <span className="pairing-ring" aria-hidden="true" />
            <LogoMark size={92} />
          </div>
          <div className="pairing-claim-title">
            <Loader2 size={20} className="spin" aria-hidden="true" />
            Привязка телефона…
          </div>
          <p className="pairing-claim-sub">Проверяем код и устанавливаем защищённое соединение с компьютером.</p>
          <div className="pairing-steps" aria-hidden="true">
            <span className="pairing-step is-done">
              <Check size={13} strokeWidth={3} /> Код QR
            </span>
            <span className="pairing-step is-active">
              <Loader2 size={13} className="spin" /> Сервер привязки
            </span>
            <span className="pairing-step">
              <span className="step-dot" /> Шифрованный канал
            </span>
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="pairing-screen">
      <div className="pairing-bg" aria-hidden="true" />
      <div className="pairing-scroll">
        <header className="pairing-brand">
          <LogoMark size={38} />
          <div className="pairing-brand-text">
            <span className="pairing-brand-name">EXITY</span>
            <span className="pairing-brand-tag">REMOTE AI</span>
          </div>
        </header>

        <section className="pairing-hero">
          <div className="pairing-hero-mark">
            <span className="pairing-hero-ring" aria-hidden="true" />
            <LogoMark size={104} />
          </div>
          <h1 className="pairing-title">
            Ваш компьютер — <span className="lime">в кармане</span>
          </h1>
          <p className="pairing-subtitle">
            Экран, управление, файлы и AI-ассистент на компьютере — в одном защищённом приложении для вашего телефона.
          </p>
        </section>

        {shownError ? (
          <div className="pairing-error" role="alert">
            <AlertTriangle size={20} strokeWidth={2.2} aria-hidden="true" />
            <p>{shownError}</p>
          </div>
        ) : null}

        <section className="pairing-actions">
          <button
            type="button"
            className="btn btn-primary btn-scan"
            onClick={() => setScannerOpen(true)}
            disabled={!supported}
          >
            <QrCode size={22} strokeWidth={2.4} aria-hidden="true" />
            Сканировать QR-код
          </button>
          {canInstall ? (
            <button
              type="button"
              className="btn btn-secondary btn-install"
              onClick={() => {
                void promptInstall();
              }}
            >
              <Download size={19} strokeWidth={2.3} aria-hidden="true" />
              Установить приложение
            </button>
          ) : null}
          {!supported ? (
            <div className="pairing-note pairing-note-warn">
              <WifiOff size={16} strokeWidth={2.2} aria-hidden="true" />
              <span>{CAMERA_HTTPS_NOTE}</span>
            </div>
          ) : null}
        </section>

        <section className="pairing-guide">
          <div className="pairing-guide-item">
            <div className="pairing-guide-icon">
              <Smartphone size={19} strokeWidth={2} aria-hidden="true" />
            </div>
            <p>
              <strong>Если приложение уже установлено</strong>, отсканируйте QR прямо здесь. QR действует 10 минут.
            </p>
          </div>
          <div className="pairing-guide-item">
            <div className="pairing-guide-icon">
              <QrCode size={19} strokeWidth={2} aria-hidden="true" />
            </div>
            <p>
              <strong>{guide.title}</strong> {guide.text}
            </p>
          </div>
        </section>

        <section className="pairing-features" aria-label="Возможности">
          <div className="pairing-feature">
            <MonitorSmartphone size={19} strokeWidth={2} aria-hidden="true" />
            <span>Экран и управление</span>
          </div>
          <div className="pairing-feature">
            <Sparkles size={19} strokeWidth={2} aria-hidden="true" />
            <span>AI-ассистент</span>
          </div>
          <div className="pairing-feature">
            <FolderOpen size={19} strokeWidth={2} aria-hidden="true" />
            <span>Файлы компьютера</span>
          </div>
        </section>

        <footer className="pairing-foot">
          <div className="pairing-secure">
            <ShieldCheck size={16} strokeWidth={2.1} aria-hidden="true" />
            <span>Сквозное шифрование AES-256-GCM. Ключ не покидает телефон и компьютер.</span>
          </div>
          <p className="pairing-https">
            Установка приложения и работа камеры доступны только при открытии по HTTPS. QR-код создаётся кнопкой
            «Подготовить привязку телефона по QR-коду» в панели агента на компьютере.
          </p>
        </footer>
      </div>

      <ScannerModal open={scannerOpen} onClose={() => setScannerOpen(false)} onDetected={onDetected} />
    </div>
  );
}
