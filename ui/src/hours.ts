/*
 * What the coming night does to the end of more time.
 *
 * Pure functions on a row of the engine's status. `now` is the engine's clock.
 */

import { nextAt, parseLocalIso } from './time';

/** More time, and the night that it changes. */
export interface Bonus {
  override_until: string | null;
  /** The curfew that runs or comes, or null. */
  curfew: string | null;
  curfew_active: boolean;
  next_wake: string;
}

/** The night is over at this moment, so the devices are open then anyway. */
export function afterTheNight({ next_wake }: Bonus, end: string): boolean {
  return parseLocalIso(end) >= parseLocalIso(next_wake);
}

/**
 * The end of more time, when it changes this evening: in a curfew, or after
 * the coming one. In whole minutes, because the engine's end can be a part of
 * a second after the curfew.
 */
export function bonusEnd(row: Bonus, now: Date): string | null {
  const end = row.override_until;
  if (end === null || row.curfew_active) return end;
  if (row.curfew === null) return null;
  const late = parseLocalIso(end).getTime() - nextAt(row.curfew, now).getTime();
  return late >= 60_000 ? end : null;
}
