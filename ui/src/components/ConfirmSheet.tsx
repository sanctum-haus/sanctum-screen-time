/*
 * ConfirmSheet — generic bottom sheet for confirm-before-act flows
 * (pause, block, slow lane). Renders an overlay + panel on the token set; Escape or
 * overlay tap cancels; the confirm button can be disabled (REQUIRED
 * choices) and styled destructive (--bad — a status use, not decoration).
 * The keyboard stays in the sheet, and goes back to where it was at the end.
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
  /** What went wrong. It stands here, because the sheet covers the screen. */
  banner?: ReactNode;
  onConfirm: () => void;
  onCancel: () => void;
  children?: ReactNode;
}

/** Tab goes round in the sheet: the screen behind it is covered. */
function keepInside(e: KeyboardEvent, panel: HTMLElement): void {
  const stops = panel.querySelectorAll<HTMLElement>(
    'button:not(:disabled), input:not(:disabled), a[href]',
  );
  const first = stops[0];
  const last = stops[stops.length - 1];
  const at = document.activeElement;
  const outside = !panel.contains(at);
  const over = e.shiftKey ? at === first || at === panel || outside : at === last || outside;
  if (!over) return;
  e.preventDefault();
  (e.shiftKey ? last : first)?.focus();
}

export function ConfirmSheet({
  title,
  confirmLabel,
  confirmDisabled = false,
  danger = false,
  busy = false,
  banner,
  onConfirm,
  onCancel,
  children,
}: ConfirmSheetProps) {
  const panelRef = useRef<HTMLDivElement>(null);

  // Once, when the sheet opens. A second focus would take the keyboard away
  // from a parent who is typing while the screen behind fetches the truth.
  useEffect(() => {
    const opener = document.activeElement;
    panelRef.current?.focus();
    return () => {
      if (opener instanceof HTMLElement && opener.isConnected) opener.focus();
    };
  }, []);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCancel();
      if (e.key === 'Tab' && panelRef.current !== null) keepInside(e, panelRef.current);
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
        {banner}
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
