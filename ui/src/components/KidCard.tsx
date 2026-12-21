/*
 * KidCard — one child on the Home screen (plan Task 3): status dot
 * (ok/warn/bad from blocked/winddown state), time remaining until curfew,
 * budget bar if configured, next-event line, quick actions.
 *
 * kidTone/nextEventLine are exported pure functions — unit-tested directly.
 */

import type { ChildStatus } from '../types';
import { t } from '../i18n';
import { formatClock, formatDuration, formatWallClock } from '../time';
import { BudgetBar } from './BudgetBar';
import { QuickActions, type QuickActionId } from './QuickActions';

export type KidTone = 'ok' | 'warn' | 'bad';

function inWinddown(c: ChildStatus): boolean {
  return (
    c.wind_down_minutes !== null &&
    c.minutes_until_curfew > 0 &&
    c.minutes_until_curfew <= c.wind_down_minutes
  );
}

/** Status dot: bad when blocked, warn inside the wind-down window, else ok. */
export function kidTone(c: ChildStatus): KidTone {
  if (c.personal_blocked || c.curfew_active) return 'bad';
  if (inWinddown(c)) return 'warn';
  return 'ok';
}

/**
 * The one-line "what happens next" sentence. Precedence: hold/curfew block
 * → homework → bonus override → wind-down → curfew countdown → no curfew.
 */
export function nextEventLine(c: ChildStatus, homeworkUntil: string | null): string {
  if (c.personal_blocked || c.curfew_active) {
    if (c.hold) {
      return c.hold.expires_at === null
        ? t('kid.pausedUntilWake')
        : t('kid.pausedUntil', { time: formatClock(c.hold.expires_at) });
    }
    if (c.curfew_active) {
      return c.wake
        ? t('kid.curfewActive', { time: formatWallClock(c.wake) })
        : t('kid.curfewActiveNoWake');
    }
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
  /** Local homework window (engine has no status field for it yet). */
  homeworkUntil: string | null;
  busyAction: QuickActionId | null;
  onQuickAction: (action: QuickActionId) => void;
}

export function KidCard({ child, homeworkUntil, busyAction, onQuickAction }: KidCardProps) {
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
      <QuickActions kid={child.name} busyAction={busyAction} onAction={onQuickAction} />
    </article>
  );
}
