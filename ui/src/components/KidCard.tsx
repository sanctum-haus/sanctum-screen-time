/*
 * KidCard — one child on the Home screen: the state in one word and a dot,
 * the time that is left this evening, the one line that says what comes next,
 * what a spent limit closes, the budget bar if there is a budget, and the quick
 * actions.
 *
 * «Bloqué» stands here only when the firewall closed the devices. The curfew
 * alone is a clock: a device can miss it, and a parent has to see that.
 *
 * kidTone/nextEventLine are exported pure functions — unit-tested directly.
 * `now` is the engine's clock.
 */

import type { ChildStatus } from '../types';
import { groupLabel } from '../groups';
import { afterTheNight, bonusEnd } from '../hours';
import { t, type MessageKey } from '../i18n';
import { formatClock, formatDuration, formatMoment, formatWallClock, parseLocalIso } from '../time';
import { BudgetBar } from './BudgetBar';
import { QuickActions, quickActions, type QuickActionId } from './QuickActions';

export type KidTone = 'ok' | 'warn' | 'bad';

/**
 * The end of more time that opens the curfew of this evening, or null. It does
 * not open what a parent paused or blocked.
 */
function bonusOf(c: ChildStatus, now: Date): string | null {
  return c.hold_kind === 'pause' || c.hold_kind === 'manual' ? null : bonusEnd(c, now);
}

/** The curfew runs, and the devices are open all the same. */
function stillOpen(c: ChildStatus, now: Date): boolean {
  return c.curfew_active && !c.personal_blocked && bonusOf(c, now) === null;
}

/** Minutes until the devices close: at the end of more time, or at the curfew. */
function minutesLeft(c: ChildStatus, now: Date): number {
  if (c.personal_blocked) return 0;
  const bonus = bonusOf(c, now);
  if (bonus === null) return c.curfew === null || c.curfew_active ? 0 : c.minutes_until_curfew;
  if (afterTheNight(c, bonus)) return 0; // nothing closes this evening
  return (parseLocalIso(bonus).getTime() - now.getTime()) / 60_000;
}

function bedtimeSoon(c: ChildStatus, now: Date): boolean {
  const left = minutesLeft(c, now);
  return left > 0 && left <= c.wind_down_minutes;
}

/**
 * Status dot: bad when closed, warn when a parent should look or bedtime is
 * near, else ok. More time reaches the devices with the engine's next round,
 * 30 seconds later at most.
 */
export function kidTone(c: ChildStatus, now: Date): KidTone {
  if (c.personal_blocked) return bonusOf(c, now) === null ? 'bad' : 'warn';
  return stillOpen(c, now) || bedtimeSoon(c, now) ? 'warn' : 'ok';
}

function kidState(c: ChildStatus, now: Date): MessageKey {
  if (c.personal_blocked) return 'kid.status.bad';
  if (stillOpen(c, now)) return 'kid.status.stillOpen';
  return bedtimeSoon(c, now) ? 'kid.status.winddown' : 'kid.status.ok';
}

/** Why the devices are closed, and until when. */
function closedLine(c: ChildStatus, now: Date): string {
  const paused = c.hold_kind === 'pause';
  if (!paused && c.hold_kind !== 'manual') {
    return c.curfew_active
      ? t('kid.curfewActive', { time: formatClock(c.next_wake) })
      : t('kid.status.bad');
  }
  const end = c.hold_expires_at ?? c.next_wake;
  const opens = c.then_curfew_until;
  if (opens !== null) {
    const time = opens === c.next_wake ? formatClock(opens) : formatMoment(opens, now);
    return t(paused ? 'kid.pausedThenCurfew' : 'kid.blockedThenCurfew', { time });
  }
  if (paused && end === c.next_wake) return t('kid.pausedUntilWake', { time: formatClock(end) });
  return t(paused ? 'kid.pausedUntil' : 'kid.blockedUntil', { time: formatMoment(end, now) });
}

/**
 * The one-line "what happens next" sentence. Precedence: what closes the
 * child → what the devices do not obey → homework → more time → the curfew.
 */
export function nextEventLine(c: ChildStatus, homeworkUntil: string | null, now: Date): string {
  const bonus = bonusOf(c, now);
  if (c.personal_blocked) {
    if (bonus === null) return closedLine(c, now);
    return t('kid.bonusNotObeyed', { time: formatClock(bonus) });
  }
  if (stillOpen(c, now)) return t('kid.curfewNotObeyed');
  if (homeworkUntil !== null) {
    return t('kid.homeworkUntil', { time: formatClock(homeworkUntil) });
  }
  if (bonus !== null) {
    return afterTheNight(c, bonus)
      ? t('kid.bonusUntilWake', { time: formatClock(c.next_wake) })
      : t('kid.bonusUntil', { time: formatClock(bonus) });
  }
  if (c.curfew === null) return t('kid.noCurfew');
  if (bedtimeSoon(c, now) || c.minutes_until_curfew <= 0) {
    return t('kid.curfewAt', { time: formatWallClock(c.curfew) });
  }
  return t('kid.curfewIn', { time: formatDuration(c.minutes_until_curfew) });
}

/** What a spent limit closes on devices that are open for the rest, or null. */
export function limitsLine(c: ChildStatus): string | null {
  if (c.personal_blocked || c.limits_closed.length === 0) return null;
  return t('kid.limitsClosed', { list: c.limits_closed.map(groupLabel).join(', ') });
}

export interface KidCardProps {
  child: ChildStatus;
  /** The engine's clock. */
  now: Date;
  /** End of the homework time, or null while none runs. */
  homeworkUntil: string | null;
  busyAction: QuickActionId | null;
  disabled: boolean;
  onQuickAction: (action: QuickActionId) => void;
}

export function KidCard({ child, now, homeworkUntil, busyAction, disabled, onQuickAction }: KidCardProps) {
  const tone = kidTone(child, now);
  const left = minutesLeft(child, now);
  const limits = limitsLine(child);

  return (
    <article className="kid-card" data-testid={`kid-card-${child.name}`} data-tone={tone}>
      <header className="kid-head">
        <span className={`dot dot-${tone}`} aria-hidden="true" />
        <h2 className="kid-name">{child.name}</h2>
        <span className="kid-state">{t(kidState(child, now))}</span>
        {left > 0 && <span className="kid-remaining">{formatDuration(left)}</span>}
      </header>
      <p className="kid-next">{nextEventLine(child, homeworkUntil, now)}</p>
      {limits !== null && <p className="kid-next">{limits}</p>}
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
