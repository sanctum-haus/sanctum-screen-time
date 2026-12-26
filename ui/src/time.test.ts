import { beforeEach, describe, expect, it } from 'vitest';
import { setLocale } from './i18n';
import { formatDayTime, formatMoment } from './time';

const NOW = new Date('2026-07-17T20:45:00');

beforeEach(() => setLocale('fr-CA'));

describe('formatDayTime / formatMoment', () => {
  it('names yesterday, today and tomorrow, and dates every other day', () => {
    expect(formatDayTime('2026-07-17T08:05:00', NOW)).toBe("aujourd'hui 8 h 05");
    expect(formatDayTime('2026-07-16T23:59:00', NOW)).toBe('hier 23 h 59');
    expect(formatDayTime('2026-07-18T00:00:00', NOW)).toBe('demain 0 h 00');
    expect(formatDayTime('2026-07-12T21:30:00', NOW)).toMatch(/12 juill\. 21 h 30$/);
    expect(formatDayTime('2026-07-19T07:00:00', NOW)).toMatch(/19 juill\. 7 h 00$/);
  });

  it('leaves the day out when it is today', () => {
    expect(formatMoment('2026-07-17T19:30:00', NOW)).toBe('19 h 30');
    expect(formatMoment('2026-07-18T09:00:00', NOW)).toBe('demain 9 h 00');
  });

  it('counts calendar days, also over the two clock changes and a new year', () => {
    const day = (iso: string, now: string) => formatDayTime(iso, new Date(now)).split(' ')[0];
    expect(day('2026-03-08T07:00:00', '2026-03-07T23:30:00')).toBe('demain');
    expect(day('2026-11-01T23:30:00', '2026-11-02T00:10:00')).toBe('hier');
    expect(day('2027-01-01T07:00:00', '2026-12-31T21:00:00')).toBe('demain');
  });

  it('speaks English too', () => {
    setLocale('en');
    expect(formatDayTime('2026-07-16T18:02:00', NOW)).toMatch(/^yesterday 6:02/);
  });
});
