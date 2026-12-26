/*
 * HoldBadge — the v4 no-invisible-state doctrine on one line:
 * «Bloqué par un parent · depuis 19 h 30 · jusqu'à demain 9 h 00».
 * Every hold shows what it is AND its end. A curfew has no end of its own:
 * the next opening in the schedule ends it. When a curfew follows, the line
 * says that too, so nobody waits for a TV that stays closed.
 *
 * holdLine is an exported pure function — unit-tested directly.
 */

import type { HoldFields } from '../types';
import { endsInCurfew, type Night } from '../hours';
import { t } from '../i18n';
import { formatMoment } from '../time';

/** A row of the engine's status. */
export type Held = HoldFields & Night;

function holdWhat(kind: string | null): string {
  switch (kind) {
    case 'manual':
      return t('hold.manual');
    case 'pause':
      return t('hold.pause');
    case 'curfew':
      return t('hold.curfew');
    default:
      return t('hold.other');
  }
}

/** `now` is the engine's clock: a hold from yesterday says so. */
export function holdLine(held: Held, now: Date): string {
  const parts = [holdWhat(held.hold_kind)];
  if (held.held_since !== null) {
    parts.push(t('hold.since', { time: formatMoment(held.held_since, now) }));
  }
  const end = held.hold_expires_at ?? held.next_wake;
  parts.push(t('hold.until', { time: formatMoment(end, now) }));
  if (endsInCurfew(held, end, now)) {
    parts.push(t('hold.thenCurfew', { time: formatMoment(held.next_wake, now) }));
  }
  return parts.join(' · ');
}

export function HoldBadge({ held, now }: { held: Held; now: Date }) {
  if (held.hold_kind === null) return null;
  return <p className="hold-badge">{holdLine(held, now)}</p>;
}
