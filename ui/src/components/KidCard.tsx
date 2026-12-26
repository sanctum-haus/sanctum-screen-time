/*
 * KidCard — one child on the Home screen: the state in one word and a dot,
 * the time that is left this evening, the one line that says what comes next,
 * the budget bar if there is a budget, and the quick actions.
 *
 * «Bloqué» stands here only when the firewall closed the devices. The curfew
 * alone is a clock: a device can miss it, and a parent has to see that.
 *
 * kidTone/nextEventLine are exported pure functions — unit-tested directly.
 * `now` is the engine's clock.
 */

import type { ChildStatus } from '../types';
import { t, type MessageKey } from '../i18n';
import {
  formatClock,
  formatDuration,
  formatMoment,
  formatWallClock,
  nextAt,
  parseLocalIso,
} from '../time';
import { BudgetBar } from './BudgetBar';
import { QuickActions, quickActions, type QuickActionId } from './QuickActions';

export type KidTone = 'ok' | 'warn' | 'bad';

/**
 * More time opens a curfew, in the engine's next round: 30 seconds at most.
 * It does not open what a parent paused or blocked.
 */
function bonusRuns(c: ChildStatus): boolean {
  return c.override_until !== null && c.hold_kind !== 'pause' && c.hold_kind !== 'manual';
}

/** The curfew runs, and the devices are open all the same. */
function stillOpen(c: ChildStatus): boolean {
  return c.curfew_active && !c.personal_blocked && !bonusRuns(c);
}

/**
 * The end of more time, when it changes this evening: in a curfew, or after
 * the coming one. In whole minutes, because the engine's end can be a part of
 * a second after the curfew.
 */
function bonusEnd(c: ChildStatus, now: Date): Date | null {
  if (c.override_until === null) return null;
  const end = parseLocalIso(c.override_until);
  if (c.curfew_active) return end;
  const counts = c.curfew !== null && end.getTime() - nextAt(c.curfew, now).getTime() >= 60_000;
  return counts ? end : null;
}

/** Minutes until the devices close: at the end of more time, or at the curfew. */
function minutesLeft(c: ChildStatus, now: Date): number {
  const end = bonusEnd(c, now);
  if (end !== null) return (end.getTime() - now.getTime()) / 60_000;
  return c.curfew === null || c.curfew_active ? 0 : c.minutes_until_curfew;
}

function bedtimeSoon(c: ChildStatus, now: Date): boolean {
  const left = minutesLeft(c, now);
  return left > 0 && left <= c.wind_down_minutes;
}

/** Status dot: bad when closed, warn when a parent should look or bedtime is near, else ok. */
export function kidTone(c: ChildStatus, now: Date): KidTone {
  if (c.personal_blocked && !bonusRuns(c)) return 'bad';
  return stillOpen(c) || bedtimeSoon(c, now) ? 'warn' : 'ok';
}

function kidState(c: ChildStatus, now: Date): MessageKey {
  const tone = kidTone(c, now);
  if (tone !== 'warn') return `kid.status.${tone}`;
  return stillOpen(c) ? 'kid.status.stillOpen' : 'kid.status.winddown';
}

/** A pause or a block that ends in the night: the curfew keeps the devices closed. */
function endsInCurfew(c: ChildStatus, end: string, now: Date): boolean {
  const over = parseLocalIso(end);
  if (over >= parseLocalIso(c.next_wake)) return false;
  return c.curfew_active || (c.curfew !== null && over >= nextAt(c.curfew, now));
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
  if (endsInCurfew(c, end, now)) {
    const time = formatClock(c.next_wake);
    return t(paused ? 'kid.pausedThenCurfew' : 'kid.blockedThenCurfew', { time });
  }
  if (paused && end === c.next_wake) return t('kid.pausedUntilWake', { time: formatClock(end) });
  return t(paused ? 'kid.pausedUntil' : 'kid.blockedUntil', { time: formatMoment(end, now) });
}

/**
 * The one-line "what happens next" sentence. Precedence: what closes the
 * child → a curfew that is not obeyed → homework → more time → the curfew.
 */
export function nextEventLine(c: ChildStatus, homeworkUntil: string | null, now: Date): string {
  if (kidTone(c, now) === 'bad') return closedLine(c, now);
  if (stillOpen(c)) return t('kid.curfewNotObeyed');
  if (homeworkUntil !== null) {
    return t('kid.homeworkUntil', { time: formatClock(homeworkUntil) });
  }
  if (c.override_until !== null && bonusEnd(c, now) !== null) {
    return t('kid.bonusUntil', { time: formatClock(c.override_until) });
  }
  if (c.curfew === null) return t('kid.noCurfew');
  if (bedtimeSoon(c, now) || c.minutes_until_curfew <= 0) {
    return t('kid.curfewAt', { time: formatWallClock(c.curfew) });
  }
  return t('kid.curfewIn', { time: formatDuration(c.minutes_until_curfew) });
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
  const left = tone === 'bad' ? 0 : minutesLeft(child, now);

  return (
    <article className="kid-card" data-testid={`kid-card-${child.name}`} data-tone={tone}>
      <header className="kid-head">
        <span className={`dot dot-${tone}`} aria-hidden="true" />
        <h2 className="kid-name">{child.name}</h2>
        <span className="kid-state">{t(kidState(child, now))}</span>
        {left > 0 && <span className="kid-remaining">{formatDuration(left)}</span>}
      </header>
      <p className="kid-next">{nextEventLine(child, homeworkUntil, now)}</p>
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
