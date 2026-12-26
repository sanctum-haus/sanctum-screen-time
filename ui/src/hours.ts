/*
 * What the coming night does to the end of a pause, a block or more time.
 *
 * Pure functions on a row of the engine's status. `now` is the engine's clock.
 */

import { nextAt, parseLocalIso } from './time';

/** The shared devices close with the children, so their row has no curfew. */
export interface Night {
  next_wake: string;
  curfew?: string | null;
  curfew_active?: boolean;
}

/** The night is over at this moment, so the devices are open then anyway. */
export function afterTheNight(row: Night, end: string): boolean {
  return parseLocalIso(end) >= parseLocalIso(row.next_wake);
}

/** A pause or a block that ends in the night: the curfew keeps the devices closed. */
export function endsInCurfew(row: Night, end: string, now: Date): boolean {
  if (afterTheNight(row, end)) return false;
  if (row.curfew_active) return true;
  return row.curfew != null && parseLocalIso(end) >= nextAt(row.curfew, now);
}

/**
 * The end of more time, when it changes this evening: in a curfew, or after
 * the coming one. In whole minutes, because the engine's end can be a part of
 * a second after the curfew.
 */
export function bonusEnd(
  row: Night & { override_until: string | null },
  now: Date,
): string | null {
  const end = row.override_until;
  if (end === null || row.curfew_active) return end;
  if (row.curfew == null) return null;
  const late = parseLocalIso(end).getTime() - nextAt(row.curfew, now).getTime();
  return late >= 60_000 ? end : null;
}
