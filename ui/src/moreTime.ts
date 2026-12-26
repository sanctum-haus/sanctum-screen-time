/*
 * «+15 min» and «+30 min».
 *
 * The engine takes a number of minutes from now, or an end. A new grant takes
 * the place of the old one, and it only acts on the curfew. So the app counts
 * from the latest of three: now, the curfew that is still ahead, and the end
 * that the child already has. Two taps on +15 give 30, and none takes time away.
 */

import { addMinutes, isoLocal, nextAt, parseLocalIso } from './time';
import type { ChildStatus } from './types';

export interface MoreTime {
  end: Date;
  /** The body of POST /screen/override. */
  body: { target: string } & ({ minutes: number } | { until: string });
}

/** `now` is the engine's clock. */
export function moreTime(child: ChildStatus, minutes: number, now: Date): MoreTime {
  const { name: target, curfew, curfew_active: inCurfew, override_until: had } = child;
  let start = now;
  for (const moment of [
    had === null ? null : parseLocalIso(had),
    curfew === null || inCurfew ? null : nextAt(curfew, now),
  ]) {
    if (moment !== null && moment > start) start = moment;
  }
  const end = addMinutes(start, minutes);
  return { end, body: start === now ? { target, minutes } : { target, until: isoLocal(end) } };
}
