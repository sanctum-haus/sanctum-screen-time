/*
 * QuickActions — per-kid one-tap row:
 * «+15 min» · «+30 min» · «Devoirs» · «Dodo maintenant», or the one button
 * that helps a child who is paused or blocked. «Débloquer» stands before the
 * others when a spent limit closes something.
 * The parent screen owns the API calls and optimistic state; all buttons
 * disable while an action is in flight.
 */

import { t } from '../i18n';
import type { ChildStatus } from '../types';

export type QuickActionId =
  | 'plus15'
  | 'plus30'
  | 'homework'
  | 'homeworkStop'
  | 'bedtime'
  | 'resume'
  | 'unblock';

/**
 * The buttons stand there from this long before the curfew. Earlier in the day
 * nothing is closed, and a tap would seem to do nothing.
 */
const MORE_TIME_MINUTES = 90;

/** More time only moves a curfew: the one that runs, or the one of this evening. */
function canGetMoreTime({ curfew, curfew_active, minutes_until_curfew }: ChildStatus): boolean {
  const soon = minutes_until_curfew > 0 && minutes_until_curfew <= MORE_TIME_MINUTES;
  return curfew !== null && (curfew_active || soon);
}

/**
 * The actions that do something for this child now. More time does not open the
 * devices of a child who is paused or blocked, so those buttons are not there.
 */
export function quickActions(child: ChildStatus, homeworkRuns: boolean): QuickActionId[] {
  const homework = homeworkRuns ? 'homeworkStop' : 'homework';
  if (child.hold_kind === 'pause') return ['resume', homework];
  // Blocked by a parent, or still closed because the device missed a release.
  const closed = child.personal_blocked && !child.curfew_active;
  if (child.hold_kind === 'manual' || closed) return ['unblock', homework];
  // In a curfew the devices are closed anyway, unless more time runs.
  const open = !child.curfew_active || (!child.personal_blocked && child.override_until !== null);
  const limited = open && Boolean(child.limits_closed?.length);
  return [
    ...(limited ? (['unblock'] as const) : []),
    ...(canGetMoreTime(child) ? (['plus15', 'plus30'] as const) : []),
    homework,
    'bedtime',
  ];
}

export interface QuickActionsProps {
  kid: string;
  actions: QuickActionId[];
  /** The action of this kid that is in flight, if any. */
  busyAction: QuickActionId | null;
  disabled: boolean;
  onAction: (action: QuickActionId) => void;
}

function buttonClass(action: QuickActionId, busy: boolean): string {
  const main = action === 'resume' || action === 'unblock';
  return ['quick-btn', main && 'quick-btn-main', busy && 'quick-btn-busy'].filter(Boolean).join(' ');
}

export function QuickActions({ kid, actions, busyAction, disabled, onAction }: QuickActionsProps) {
  return (
    <div className="quick-row" role="group" aria-label={t('quick.aria', { name: kid })}>
      {actions.map((action) => (
        <button
          key={action}
          type="button"
          className={buttonClass(action, busyAction === action)}
          disabled={disabled}
          onClick={() => onAction(action)}
        >
          {t(`quick.${action}`)}
        </button>
      ))}
    </div>
  );
}
