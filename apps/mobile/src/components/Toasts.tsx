import { AlertTriangle, CheckCircle2, Info, X } from 'lucide-react';
import { useExity } from '../state/ExityProvider';

const ICONS = {
  info: Info,
  success: CheckCircle2,
  error: AlertTriangle,
} as const;

/** Non-blocking toast stack (fixed overlay below the header). */
export function ToastHost() {
  const { state, removeToast } = useExity();
  if (state.toasts.length === 0) return null;
  return (
    <div className="toast-host" role="status" aria-live="polite">
      {state.toasts.map((toast) => {
        const Icon = ICONS[toast.kind];
        return (
          <div key={toast.id} className={`toast toast-${toast.kind}`}>
            <Icon size={18} strokeWidth={2.2} className="toast-icon" aria-hidden="true" />
            <span className="toast-text">{toast.message}</span>
            <button
              type="button"
              className="toast-close"
              aria-label="Скрыть уведомление"
              onClick={() => removeToast(toast.id)}
            >
              <X size={15} strokeWidth={2.4} />
            </button>
          </div>
        );
      })}
    </div>
  );
}
