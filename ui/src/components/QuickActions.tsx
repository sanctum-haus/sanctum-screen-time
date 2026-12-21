/*
 * QuickActions — per-kid one-tap row (plan Task 3):
 * «+15 min» · «+30 min» · «Devoirs» · «Dodo maintenant».
 * The parent screen owns the API calls and optimistic state; a button
 * disables while its action (or any action for this kid) is in flight.
 */

import { t } from '../i18n';

export type QuickActionId = 'plus15' | 'plus30' | 'homework' | 'bedtime';

export const QUICK_ACTIONS: { id: QuickActionId; labelKey: `quick.${QuickActionId}` }[] = [
  { id: 'plus15', labelKey: 'quick.plus15' },
  { id: 'plus30', labelKey: 'quick.plus30' },
  { id: 'homework', labelKey: 'quick.homework' },
  { id: 'bedtime', labelKey: 'quick.bedtime' },
];

export interface QuickActionsProps {
  kid: string;
  /** Action currently in flight for this kid, if any. */
  busyAction: QuickActionId | null;
  onAction: (action: QuickActionId) => void;
}

export function QuickActions({ kid, busyAction, onAction }: QuickActionsProps) {
  return (
    <div className="quick-row" role="group" aria-label={t('quick.aria', { name: kid })}>
      {QUICK_ACTIONS.map((a) => (
        <button
          key={a.id}
          type="button"
          className={busyAction === a.id ? 'quick-btn quick-btn-busy' : 'quick-btn'}
          disabled={busyAction !== null}
          onClick={() => onAction(a.id)}
        >
          {t(a.labelKey)}
        </button>
      ))}
    </div>
  );
}
