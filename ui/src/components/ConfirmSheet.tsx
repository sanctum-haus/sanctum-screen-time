/*
 * ConfirmSheet — generic bottom sheet for confirm-before-act flows
 * (pause, block, slow lane). Renders an overlay + panel on the token set; Escape or
 * overlay tap cancels; the confirm button can be disabled (REQUIRED
 * choices) and styled destructive (--bad — a status use, not decoration).
 */

import { useEffect, useRef, type ReactNode } from 'react';
import { t } from '../i18n';

export interface ConfirmSheetProps {
  title: string;
  confirmLabel: string;
  confirmDisabled?: boolean;
  /** Destructive action → confirm button uses --bad. */
  danger?: boolean;
  busy?: boolean;
  onConfirm: () => void;
  onCancel: () => void;
  children?: ReactNode;
}

export function ConfirmSheet({
  title,
  confirmLabel,
  confirmDisabled = false,
  danger = false,
  busy = false,
  onConfirm,
  onCancel,
  children,
}: ConfirmSheetProps) {
  const panelRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    panelRef.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCancel();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onCancel]);

  return (
    <div className="sheet-overlay" onClick={onCancel} data-testid="sheet-overlay">
      <div
        ref={panelRef}
        className="sheet-panel"
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
        onClick={(e) => e.stopPropagation()}
      >
        <h2 className="sheet-title">{title}</h2>
        <div className="sheet-body">{children}</div>
        <div className="sheet-actions">
          <button type="button" className="sheet-btn sheet-btn-cancel" onClick={onCancel}>
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className={danger ? 'sheet-btn sheet-btn-confirm sheet-btn-danger' : 'sheet-btn sheet-btn-confirm'}
            disabled={confirmDisabled || busy}
            onClick={onConfirm}
          >
            {confirmLabel}
          </button>
        </div>
      </div>
    </div>
  );
}
