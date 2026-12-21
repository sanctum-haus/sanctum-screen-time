/*
 * HoldBadge — the v4 no-invisible-state doctrine on one line:
 * «Bloqué manuellement par papa · expire à 10 h 00». Every hold shows its
 * owner AND its expiry; a null expiry is the schedule-owned «expire au
 * réveil», never silence.
 *
 * holdLine is an exported pure function — unit-tested directly.
 */

import type { Hold } from '../types';
import { t } from '../i18n';
import { formatClock } from '../time';

function holdWho(hold: Hold): string {
  switch (hold.reason) {
    case 'manual':
      return t('hold.manual', { by: hold.created_by });
    case 'pause':
      return t('hold.pause', { by: hold.created_by });
    case 'homework':
      return t('hold.homework', { by: hold.created_by });
    case 'curfew':
      return t('hold.curfew');
    default:
      return t('hold.generic', { by: hold.created_by });
  }
}

/** «Bloqué manuellement par papa · expire à 10 h 00» */
export function holdLine(hold: Hold): string {
  const expiry =
    hold.expires_at === null
      ? t('hold.untilWake')
      : t('hold.expiresAt', { time: formatClock(hold.expires_at) });
  return `${holdWho(hold)} · ${expiry}`;
}

export function HoldBadge({ hold }: { hold: Hold }) {
  return <p className="hold-badge">{holdLine(hold)}</p>;
}
