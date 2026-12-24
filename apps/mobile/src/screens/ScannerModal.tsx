import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import jsQR from 'jsqr';
import { CameraOff, Loader2, RefreshCw, ScanLine, X } from 'lucide-react';
import { platform, type Platform } from '../lib/platform';

interface ScannerModalProps {
  open: boolean;
  onClose: () => void;
  /** Return true when the scanned text was accepted (scanning stops). */
  onDetected: (text: string) => boolean;
}

type ScanStatus = 'starting' | 'scanning' | 'error';

function cameraErrorMessage(error: unknown, plt: Platform = platform()): string {
  const name = error instanceof Error ? error.name : '';
  switch (name) {
    case 'NotAllowedError':
    case 'PermissionDeniedError':
    case 'SecurityError':
      if (plt === 'ios') {
        return 'Нет доступа к камере. Разрешите камеру в «Настройках iOS → EXITY → Камера» (или в Safari: «аа» → «Настройки сайта» → «Камера») и попробуйте снова. Можно отсканировать QR-код камерой телефона и открыть ссылку.';
      }
      if (plt === 'android') {
        return 'Нет доступа к камере. Разрешите камеру для этого сайта в Chrome (значок слева от адреса → «Разрешения» → «Камера») или в «Настройках Android → Приложения → Chrome → Разрешения → Камера» и попробуйте снова. Можно отсканировать QR-код камерой телефона или Google Lens и открыть ссылку.';
      }
      return 'Нет доступа к камере. Разрешите доступ к камере в настройках браузера и попробуйте снова. Можно отсканировать QR-код камерой телефона и открыть ссылку.';
    case 'NotFoundError':
    case 'DevicesNotFoundError':
    case 'OverconstrainedError':
      return 'Камера не найдена на этом устройстве. Отсканируйте QR-код камерой другого телефона или Google Lens и откройте ссылку.';
    case 'NotReadableError':
    case 'TrackStartError':
      return 'Камера сейчас занята другим приложением. Закройте его и попробуйте снова.';
    default:
      return 'Не удалось включить камеру. Попробуйте ещё раз или отсканируйте QR-код камерой телефона / Google Lens и откройте ссылку в браузере.';
  }
}

const DECODE_INTERVAL_MS = 220;
const STARTUP_RETRY_MS = 180;
const MAX_VIDEO_SIDE = 720;

/**
 * Full-screen in-app QR scanner (jsQR + getUserMedia). Works in Chrome Android
 * (installed PWA or tab) and in iOS standalone mode when served over HTTPS.
 * Always releases the camera on close/unmount.
 */
export function ScannerModal({ open, onClose, onDetected }: ScannerModalProps) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const onDetectedRef = useRef(onDetected);
  onDetectedRef.current = onDetected;

  const [attempt, setAttempt] = useState(0);
  const [status, setStatus] = useState<ScanStatus>('starting');
  const [error, setError] = useState<string | null>(null);
  const [hint, setHint] = useState<string | null>(null);

  useEffect(() => {
    if (!open) return;
    let cancelled = false;
    let stopped = false;
    let stream: MediaStream | null = null;
    let timer: number | null = null;
    let lastCode = '';
    let lastCodeAt = 0;
    let hintTimer: number | null = null;

    setStatus('starting');
    setError(null);
    setHint(null);

    const schedule = (delay: number) => {
      if (stopped || cancelled) return;
      timer = window.setTimeout(tick, delay);
    };

    const tick = () => {
      if (stopped || cancelled) return;
      const video = videoRef.current;
      if (!video || video.readyState < 2 || video.videoWidth === 0) {
        schedule(STARTUP_RETRY_MS);
        return;
      }
      try {
        const vw = video.videoWidth;
        const vh = video.videoHeight;
        const scale = Math.min(1, MAX_VIDEO_SIDE / Math.max(vw, vh));
        const w = Math.max(1, Math.round(vw * scale));
        const h = Math.max(1, Math.round(vh * scale));
        let canvas = canvasRef.current;
        if (!canvas) {
          canvas = document.createElement('canvas');
          canvasRef.current = canvas;
        }
        if (canvas.width !== w) canvas.width = w;
        if (canvas.height !== h) canvas.height = h;
        const ctx = canvas.getContext('2d', { willReadFrequently: true });
        if (ctx) {
          ctx.drawImage(video, 0, 0, w, h);
          const image = ctx.getImageData(0, 0, w, h);
          // "attemptBoth" helps in low light / inverted screens.
          const result = jsQR(image.data, image.width, image.height, { inversionAttempts: 'attemptBoth' });
          if (result && result.data) {
            const text = result.data;
            const now = Date.now();
            if (text !== lastCode || now - lastCodeAt > 2500) {
              lastCode = text;
              lastCodeAt = now;
              const accepted = onDetectedRef.current(text);
              if (accepted) {
                stopped = true;
                if (video.srcObject) {
                  const media = video.srcObject as MediaStream;
                  media.getTracks().forEach((track) => track.stop());
                }
                if (timer !== null) {
                  clearTimeout(timer);
                  timer = null;
                }
                return;
              }
              setHint('Этот QR-код не подходит. Отсканируйте QR-код, который показывает панель агента EXITY на компьютере.');
              if (hintTimer !== null) clearTimeout(hintTimer);
              hintTimer = window.setTimeout(() => setHint(null), 3200);
            }
          }
        }
      } catch {
        /* a failed frame read must never stop the scanner */
      }
      schedule(DECODE_INTERVAL_MS);
    };

    const start = async () => {
      const video = videoRef.current;
      try {
        if (!navigator.mediaDevices || typeof navigator.mediaDevices.getUserMedia !== 'function') {
          throw Object.assign(new Error('unsupported'), { name: 'NotSupportedError' });
        }
        stream = await navigator.mediaDevices.getUserMedia({
          audio: false,
          video: {
            facingMode: { ideal: 'environment' },
            width: { ideal: 1280 },
            height: { ideal: 720 },
          },
        });
        if (cancelled) {
          stream.getTracks().forEach((track) => track.stop());
          return;
        }
        if (video) {
          video.srcObject = stream;
          video.muted = true;
          video.playsInline = true;
          video.setAttribute('playsinline', '');
          video.setAttribute('muted', '');
          video.setAttribute('autoplay', '');
          try {
            await video.play();
          } catch {
            /* some mobile browsers still start playback once the element is visible */
          }
        }
        if (cancelled) return;
        setStatus('scanning');
        schedule(120);
      } catch (err) {
        if (cancelled) return;
        const name = err instanceof Error ? err.name : '';
        if (name === 'NotSupportedError') {
          setError(
            'Камера в браузере доступна только по HTTPS. Отсканируйте QR-код камерой телефона или Google Lens и откройте ссылку по HTTPS или с защищённого адреса.',
          );
        } else {
          setError(cameraErrorMessage(err));
        }
        setStatus('error');
      }
    };

    void start();

    return () => {
      cancelled = true;
      stopped = true;
      if (timer !== null) clearTimeout(timer);
      if (hintTimer !== null) clearTimeout(hintTimer);
      if (stream) {
        stream.getTracks().forEach((track) => track.stop());
        stream = null;
      }
      const video = videoRef.current;
      if (video) {
        try {
          video.pause();
        } catch {
          /* ignore */
        }
        video.srcObject = null;
      }
      canvasRef.current = null;
    };
  }, [open, attempt]);

  if (!open) return null;

  const retry = () => {
    setAttempt((value) => value + 1);
  };

  const content = (
    <div className="scanner-overlay" role="dialog" aria-modal="true" aria-label="Сканирование QR-кода">
      <div className="scanner-video-wrap">
        <video ref={videoRef} className="scanner-video" playsInline muted autoPlay />
        <div className="scanner-shade" aria-hidden="true" />
        {status === 'scanning' ? (
          <div className="scanner-frame" aria-hidden="true">
            <span className="corner tl" />
            <span className="corner tr" />
            <span className="corner bl" />
            <span className="corner br" />
            <span className="scanner-beam" />
          </div>
        ) : null}
      </div>

      <div className="scanner-top">
        <div className="scanner-title">
          <ScanLine size={18} strokeWidth={2.2} aria-hidden="true" />
          Сканирование QR-кода
        </div>
        <button type="button" className="icon-btn scanner-close" onClick={onClose} aria-label="Закрыть сканер">
          <X size={22} strokeWidth={2.3} />
        </button>
      </div>

      {status === 'starting' ? (
        <div className="scanner-state">
          <Loader2 size={22} className="spin" aria-hidden="true" />
          <span>Включаем камеру…</span>
        </div>
      ) : null}

      {status === 'error' ? (
        <div className="scanner-error" role="alert">
          <div className="scanner-error-icon">
            <CameraOff size={30} strokeWidth={1.9} aria-hidden="true" />
          </div>
          <p className="scanner-error-text">{error}</p>
          <p className="scanner-error-alt">
            Можно отсканировать QR-код камерой телефона или Google Lens — откроется та же ссылка.
          </p>
          <div className="scanner-error-actions">
            <button type="button" className="btn btn-secondary" onClick={retry}>
              <RefreshCw size={17} strokeWidth={2.2} aria-hidden="true" />
              Повторить
            </button>
            <button type="button" className="btn btn-ghost" onClick={onClose}>
              Закрыть
            </button>
          </div>
        </div>
      ) : null}

      <div className="scanner-bottom">
        {hint ? (
          <div className="scanner-hint" role="alert">
            {hint}
          </div>
        ) : null}
        <p className="scanner-caption">
          Наведите камеру на QR-код в панели агента на компьютере. Код действует 10 минут.
        </p>
      </div>
    </div>
  );

  return createPortal(content, document.body);
}
