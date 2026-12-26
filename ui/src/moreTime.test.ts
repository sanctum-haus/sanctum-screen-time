import { describe, expect, it } from 'vitest';
import { makeDemoState, answer } from '../demo/engine';
import { moreTime } from './moreTime';
import { isoLocal } from './time';
import type { ChildStatus, StatusResponse } from './types';

const NOW = new Date('2026-07-17T20:45:00');

function child(name: string, change: Partial<ChildStatus> = {}): ChildStatus {
  const status = answer(makeDemoState(), 'GET', '/screen/status').body as StatusResponse;
  const found = status.children.find((c) => c.name === name);
  if (!found) throw new Error(`no child ${name}`);
  return { ...found, ...change };
}

const IN_CURFEW = { curfew_active: true, minutes_until_curfew: 0 };

describe('moreTime', () => {
  it('counts from the curfew that is still ahead', () => {
    const { end, body } = moreTime(child('Alex'), 15, NOW); // curfew 22:00
    expect(isoLocal(end)).toBe('2026-07-17T22:15:00');
    expect(body).toEqual({ target: 'Alex', until: '2026-07-17T22:15:00' });
  });

  it('adds to the time that the child has, and never takes some away', () => {
    const had = { override_until: '2026-07-17T22:30:00' };
    expect(moreTime(child('Alex', had), 15, NOW).body).toEqual({
      target: 'Alex',
      until: '2026-07-17T22:45:00',
    });
    expect(
      moreTime(child('Sam', { ...IN_CURFEW, override_until: '2026-07-17T21:10:00.250000' }), 15, NOW).body,
    ).toEqual({ target: 'Sam', until: '2026-07-17T21:25:00' });
  });

  it('counts from now in a curfew, also after an end that has passed', () => {
    expect(moreTime(child('Sam', IN_CURFEW), 30, NOW).body).toEqual({ target: 'Sam', minutes: 30 });
    expect(
      moreTime(child('Sam', { ...IN_CURFEW, override_until: '2026-07-17T20:30:00' }), 30, NOW).body,
    ).toEqual({ target: 'Sam', minutes: 30 });
  });

  it('counts from a curfew after midnight', () => {
    const late = new Date('2026-07-17T23:50:00');
    expect(moreTime(child('Alex', { curfew: '00:30' }), 15, late).body).toEqual({
      target: 'Alex',
      until: '2026-07-18T00:45:00',
    });
  });
});
