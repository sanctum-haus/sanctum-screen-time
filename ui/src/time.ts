/*
 * Time helpers — engine parity + Intl display (`Intl` everywhere).
 *
 * The engine emits `datetime.now().isoformat()` — LOCAL time, no offset.
 * These helpers keep that convention for optimistic values and format
 * everything user-visible through Intl in the active locale.
 */

import { intlLocale, getLocale, t } from './i18n';

/** Local-time ISO without offset — the engine's timestamp dialect. */
export function isoLocal(d: Date): string {
  const p = (n: number) => String(n).padStart(2, '0');
  return (
    `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}` +
    `T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
  );
}

export function addMinutes(d: Date, minutes: number): Date {
  return new Date(d.getTime() + minutes * 60_000);
}

/**
 * Parse an engine local-ISO string. `new Date()` on an offset-less ISO
 * string parses as local time — exactly the engine's convention.
 */
export function parseLocalIso(iso: string): Date {
  return new Date(iso);
}

/** The next moment at which a clock shows "HH:MM". */
export function nextAt(hm: string, now: Date): Date {
  const [h = 0, m = 0] = hm.split(':').map(Number);
  const d = new Date(now.getFullYear(), now.getMonth(), now.getDate(), h, m);
  if (d.getTime() <= now.getTime()) d.setDate(d.getDate() + 1);
  return d;
}

/** «21 h 00» (fr-CA) / "9:00 p.m." (en-CA) from an engine ISO timestamp. */
export function formatClock(iso: string): string {
  return new Intl.DateTimeFormat(intlLocale(), {
    hour: 'numeric',
    minute: '2-digit',
  }).format(parseLocalIso(iso));
}

/** Same, from an engine "HH:MM" wall-clock string (curfew/wake fields). */
export function formatWallClock(hm: string): string {
  const [h = 0, m = 0] = hm.split(':').map(Number);
  const d = new Date(2000, 0, 1, h, m, 0, 0);
  return new Intl.DateTimeFormat(intlLocale(), {
    hour: 'numeric',
    minute: '2-digit',
  }).format(d);
}

/**
 * Compact duration: «1 h 15» / «45 min» / «2 h» (fr-CA household style),
 * "1 hr 15 min" / "45 min" / "2 hr" in English.
 */
export function formatDuration(totalMinutes: number): string {
  const total = Math.max(0, Math.round(totalMinutes));
  const h = Math.floor(total / 60);
  const m = total % 60;
  const fr = getLocale() === 'fr-CA';
  const hourUnit = fr ? 'h' : 'hr';
  if (h === 0) return `${m} min`;
  if (m === 0) return `${h} ${hourUnit}`;
  return fr ? `${h} h ${String(m).padStart(2, '0')}` : `${h} hr ${m} min`;
}

/** Whole days from `now` to `d`: -1 is yesterday, 1 is tomorrow. */
function daysAway(d: Date, now: Date): number {
  const midnight = (x: Date) => Date.UTC(x.getFullYear(), x.getMonth(), x.getDate());
  return (midnight(d) - midnight(now)) / 86_400_000;
}

/** «aujourd'hui 19 h 30» / «hier 18 h 02» / «mer. 15 juill. 16 h 30». */
export function formatDayTime(iso: string, now: Date): string {
  const d = parseLocalIso(iso);
  const time = formatClock(iso);
  switch (daysAway(d, now)) {
    case 0:
      return t('when.today', { time });
    case -1:
      return t('when.yesterday', { time });
    case 1:
      return t('when.tomorrow', { time });
  }
  const day = new Intl.DateTimeFormat(intlLocale(), {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
  }).format(d);
  return `${day} ${time}`;
}

/** The day only when it is not today: «19 h 30», «hier 18 h 02», «demain 9 h 00». */
export function formatMoment(iso: string, now: Date): string {
  return daysAway(parseLocalIso(iso), now) === 0 ? formatClock(iso) : formatDayTime(iso, now);
}
