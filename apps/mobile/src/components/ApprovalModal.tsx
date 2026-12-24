import { useEffect, useState } from 'react';
import { Check, Clock3, ShieldAlert, X } from 'lucide-react';
import { formatCountdown } from '../lib/format';
import { useExity } from '../state/ExityProvider';

const RISK_LABEL: Record<string, string> = {
  high: 'Высокий риск',
  medium: 'Средний риск',
  low: 'Низкий риск',
};

const ARM_DELAY_MS = 450;

/**
 * Global approval overlay. Shows the first queued request; never approves
 * automatically. When the countdown reaches zero the request is dismissed
 * locally (the agent times it out and denies it on its side).
 */
export function ApprovalModal() {
  const { state, decideApproval, dismissApproval } = useExity();
  const approval = state.approvals[0] ?? null;
  const approvalId = approval?.id ?? null;
  const expiresAt = approval?.expiresAt ?? 0;

  const [now, setNow] = useState(() => Date.now());
  const [armed, setArmed] = useState(false);
  const [totalMs, setTotalMs] = useState(120000);

  useEffect(() => {
    if (!approvalId) return;
    const startedAt = Date.now();
    setNow(startedAt);
    setArmed(false);
    setTotalMs(Math.max(1000, expiresAt - startedAt));
    const armTimer = window.setTimeout(() => setArmed(true), ARM_DELAY_MS);
    const tick = window.setInterval(() => setNow(Date.now()), 250);
    return () => {
      window.clearTimeout(armTimer);
      window.clearInterval(tick);
    };
  }, [approvalId, expiresAt]);

  useEffect(() => {
    if (!approvalId) return;
    if (expiresAt <= now) dismissApproval(approvalId);
  }, [approvalId, expiresAt, now, dismissApproval]);

  if (!approval) return null;

  const remaining = Math.max(0, expiresAt - now);
  const ratio = Math.max(0, Math.min(1, remaining / Math.max(1, totalMs)));
  const risk = approval.risk === 'high' ? 'high' : approval.risk === 'medium' ? 'medium' : 'low';
  const urgent = remaining <= 15000;
  const isDelete = approval.kind === 'file_delete';
  const queued = state.approvals.length - 1;

  return (
    <div
      className="approval-overlay"
      role="alertdialog"
      aria-modal="true"
      aria-labelledby="approval-title"
      aria-describedby="approval-detail"
    >
      <div className="approval-scrim" />
      <div className={`approval-card risk-${risk}`}>
        <div className="approval-top">
          <div className="approval-icon" aria-hidden="true">
            <ShieldAlert size={26} strokeWidth={2.1} />
          </div>
          <div className="approval-heading">
            <div className="approval-kicker">AI просит подтверждение действия на компьютере</div>
            <h2 id="approval-title" className="approval-title">
              {approval.title || 'Подтвердите действие'}
            </h2>
          </div>
          <div className={`approval-timer ${urgent ? 'is-urgent' : ''}`} aria-label={`Истекает через ${formatCountdown(remaining)}`}>
            <Clock3 size={14} strokeWidth={2.3} aria-hidden="true" />
            <span>{formatCountdown(remaining)}</span>
          </div>
        </div>

        <div className="approval-meta">
          <span className={`risk-chip risk-${risk}`}>{RISK_LABEL[risk]}</span>
          {approval.tool ? <span className="mono-chip">{approval.tool}</span> : null}
          {isDelete ? <span className="mono-chip">удаление файла</span> : null}
          {queued > 0 ? <span className="approval-queue">Ещё в очереди: {queued}</span> : null}
        </div>

        <pre id="approval-detail" className="approval-detail" tabIndex={0}>
          {approval.detail || '—'}
        </pre>

        <p className="approval-note">
          {isDelete
            ? 'После подтверждения файл будет удалён на компьютере без возможности восстановления.'
            : 'Подтвердите действие, только если понимаете, что оно изменит на компьютере. При отказе AI продолжит работу без него.'}
        </p>

        <div className="approval-actions">
          <button
            type="button"
            className="btn btn-deny"
            onClick={() => decideApproval(approval.id, false)}
            data-autofocus
          >
            <X size={18} strokeWidth={2.4} aria-hidden="true" />
            Отклонить
          </button>
          <button
            type="button"
            className="btn btn-approve"
            disabled={!armed}
            onClick={() => decideApproval(approval.id, true)}
          >
            <Check size={18} strokeWidth={2.6} aria-hidden="true" />
            Разрешить
          </button>
        </div>

        <div className="approval-timerbar" aria-hidden="true">
          <span style={{ width: `${ratio * 100}%` }} />
        </div>
      </div>
    </div>
  );
}
