/*
 * KidCard — one child on the Home screen: status dot
 * (ok/warn/bad from blocked/winddown state), time remaining until curfew,
 * budget bar if configured, next-event line, quick actions.
 *
 * kidTone/nextEventLine are exported pure functions — unit-tested directly.
 */

import type { ChildStatus } from '../types';
import { t } from '../i18n';
import { formatClock, formatDuration, formatWallClock } from '../time';
import { BudgetBar } from './BudgetBar';
import { QuickActions, quickActions, type QuickActionId } from './QuickActions';

export type KidTone = 'ok' | 'warn' | 'bad';

function inWinddown(c: ChildStatus): boolean {
  return c.minutes_until_curfew > 0 && c.minutes_until_curfew <= c.wind_down_minutes;
}

/**
 * More time opens a curfew, in the engine's next round: 30 seconds at most.
 * It does not open what a parent paused or blocked.
 */
function bonusRuns(c: ChildStatus): boolean {
  return c.override_until !== null && c.hold_kind !== 'pause' && c.hold_kind !== 'manual';
}

/** Status dot: bad when blocked, warn inside the wind-down window, else ok. */
export function kidTone(c: ChildStatus): KidTone {
  if ((c.personal_blocked || c.curfew_active) && !bonusRuns(c)) return 'bad';
  if (inWinddown(c)) return 'warn';
  return 'ok';
}

/**
 * The one-line "what happens next" sentence. Precedence: pause, block or
 * curfew → homework → bonus time → wind-down → curfew countdown → no curfew.
 */
export function nextEventLine(c: ChildStatus, homeworkUntil: string | null): string {
  if (kidTone(c) === 'bad') {
    const end = c.hold_expires_at ?? c.next_wake;
    const time = formatClock(end);
    if (c.hold_kind === 'pause') {
      return t(end === c.next_wake ? 'kid.pausedUntilWake' : 'kid.pausedUntil', { time });
    }
    if (c.hold_kind === 'manual') return t('kid.blockedUntil', { time });
    if (c.curfew_active) return t('kid.curfewActive', { time: formatClock(c.next_wake) });
    return t('kid.status.bad');
  }
  if (homeworkUntil !== null) {
    return t('kid.homeworkUntil', { time: formatClock(homeworkUntil) });
  }
  if (c.override_until !== null) {
    return t('kid.bonusUntil', { time: formatClock(c.override_until) });
  }
  if (inWinddown(c) && c.curfew) {
    return t('kid.winddown', { time: formatWallClock(c.curfew) });
  }
  if (c.curfew) {
    return c.minutes_until_curfew > 0
      ? t('kid.curfewIn', { time: formatDuration(c.minutes_until_curfew) })
      : t('kid.curfewAt', { time: formatWallClock(c.curfew) });
  }
  return t('kid.noCurfew');
}

export interface KidCardProps {
  child: ChildStatus;
  /** End of the homework time, or null while none runs. */
  homeworkUntil: string | null;
  busyAction: QuickActionId | null;
  disabled: boolean;
  onQuickAction: (action: QuickActionId) => void;
}

export function KidCard({ child, homeworkUntil, busyAction, disabled, onQuickAction }: KidCardProps) {
  const tone = kidTone(child);
  const showRemaining = tone !== 'bad' && child.curfew !== null && child.minutes_until_curfew > 0;

  return (
    <article className="kid-card" data-testid={`kid-card-${child.name}`} data-tone={tone}>
      <header className="kid-head">
        <span className={`dot dot-${tone}`} aria-hidden="true" />
        <h2 className="kid-name">{child.name}</h2>
        <span className="kid-state">{t(`kid.status.${tone}`)}</span>
        {showRemaining && (
          <span className="kid-remaining">{formatDuration(child.minutes_until_curfew)}</span>
        )}
      </header>
      <p className="kid-next">{nextEventLine(child, homeworkUntil)}</p>
      {child.budget && <BudgetBar budget={child.budget} />}
      <QuickActions
        kid={child.name}
        actions={quickActions(child, homeworkUntil !== null)}
        busyAction={busyAction}
        disabled={disabled}
        onAction={onQuickAction}
      />
    </article>
  );
}
