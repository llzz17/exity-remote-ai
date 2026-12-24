import { useCallback, useEffect, useId, useRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { X } from 'lucide-react';

interface ModalProps {
  open: boolean;
  onClose?: () => void;
  title?: ReactNode;
  children: ReactNode;
  footer?: ReactNode;
  /** "center" → dialog card, "sheet" → bottom sheet. */
  variant?: 'center' | 'sheet';
  /** When false, backdrop taps and Escape do nothing (e.g. pending operation). */
  dismissable?: boolean;
  className?: string;
  hideClose?: boolean;
  icon?: ReactNode;
}

const FOCUSABLE =
  'a[href], button:not([disabled]), textarea:not([disabled]), input:not([disabled]), select:not([disabled]), [tabindex]:not([tabindex="-1"])';

/** Portal-rendered accessible modal / bottom sheet with focus trap and scroll lock. */
export function Modal({
  open,
  onClose,
  title,
  children,
  footer,
  variant = 'center',
  dismissable = true,
  className,
  hideClose = false,
  icon,
}: ModalProps) {
  const panelRef = useRef<HTMLDivElement | null>(null);
  const titleId = useId();
  const canDismiss = dismissable && typeof onClose === 'function';

  const close = useCallback(() => {
    if (canDismiss) onClose?.();
  }, [canDismiss, onClose]);

  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    document.documentElement.classList.add('ex-modal-open');

    const focusTimer = window.setTimeout(() => {
      const panel = panelRef.current;
      if (!panel) return;
      const auto = panel.querySelector<HTMLElement>('[data-autofocus]');
      const first = panel.querySelector<HTMLElement>(FOCUSABLE);
      (auto ?? first ?? panel).focus({ preventScroll: true });
    }, 60);

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        if (canDismiss) {
          event.preventDefault();
          event.stopPropagation();
          onClose?.();
        }
        return;
      }
      if (event.key !== 'Tab') return;
      const panel = panelRef.current;
      if (!panel) return;
      const nodes = Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE)).filter(
        (el) => el.offsetParent !== null || el === document.activeElement,
      );
      if (nodes.length === 0) {
        event.preventDefault();
        panel.focus();
        return;
      }
      const first = nodes[0];
      const last = nodes[nodes.length - 1];
      const active = document.activeElement;
      if (event.shiftKey) {
        if (active === first || !panel.contains(active)) {
          event.preventDefault();
          last.focus();
        }
      } else if (active === last) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener('keydown', onKeyDown, true);
    return () => {
      window.clearTimeout(focusTimer);
      document.removeEventListener('keydown', onKeyDown, true);
      document.documentElement.classList.remove('ex-modal-open');
      if (previous && document.contains(previous)) {
        previous.focus({ preventScroll: true });
      }
    };
  }, [open, canDismiss, onClose]);

  if (!open) return null;

  const content = (
    <div
      className={`modal-backdrop modal-${variant}`}
      onPointerDown={(event) => {
        if (event.target === event.currentTarget) close();
      }}
      onContextMenu={(event) => event.preventDefault()}
    >
      <div
        ref={panelRef}
        className={`modal-panel ${className ?? ''}`}
        role="dialog"
        aria-modal="true"
        aria-labelledby={title ? titleId : undefined}
        tabIndex={-1}
      >
        {variant === 'sheet' ? <div className="sheet-grabber" aria-hidden="true" /> : null}
        {title || !hideClose ? (
          <div className="modal-head">
            {icon ? <div className="modal-icon">{icon}</div> : null}
            {title ? (
              <h2 id={titleId} className="modal-title">
                {title}
              </h2>
            ) : (
              <span />
            )}
            {!hideClose && canDismiss ? (
              <button type="button" className="icon-btn modal-close" aria-label="Закрыть" onClick={close}>
                <X size={20} strokeWidth={2.2} />
              </button>
            ) : null}
          </div>
        ) : null}
        <div className="modal-body">{children}</div>
        {footer ? <div className="modal-foot">{footer}</div> : null}
      </div>
    </div>
  );

  return createPortal(content, document.body);
}
