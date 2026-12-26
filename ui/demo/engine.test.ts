/*
 * The demo engine gives the same answers as the real one.
 *
 * The real engine recorded one evening in ../contract/engine.json. This test
 * plays it again on the demo, request by request, until the recorded clock
 * moves on. An answer that differs in one value is red.
 */

import { describe, expect, it } from 'vitest';
import recorded from '../contract/engine.json' with { type: 'json' };
import { answer, devicesFor, makeDemoState } from './engine';

interface Exchange {
  method: string;
  path: string;
  body?: unknown;
  setup?: { refuses?: string[]; slow_lane?: boolean; clock?: string };
  status: number;
  reply: unknown;
}

const evening = Object.entries(recorded.exchanges as unknown as Record<string, Exchange>);
const clockMoves = evening.findIndex(([, exchange]) => exchange.setup?.clock !== undefined);
const played = evening.slice(0, clockMoves);

/** As it goes over the network, without the engine's own checksum. */
function wire(reply: unknown): unknown {
  return JSON.parse(JSON.stringify(reply, (key, value) => (key === 'schedule_hash' ? 'x' : value)));
}

describe('the recorded evening, played on the demo', () => {
  const state = makeDemoState();

  it('covers the evening until the curfew', () => {
    expect(played.length).toBeGreaterThan(55);
  });

  it.each(played)('%s', (_name, exchange) => {
    state.refuses = new Set(exchange.setup?.refuses);
    state.slowLane = exchange.setup?.slow_lane ?? true;
    const got = answer(state, exchange.method, exchange.path, exchange.body ?? null);
    expect(got.http).toBe(exchange.status);
    expect(wire(got.body)).toStrictEqual(wire(exchange.reply));
  });
});

describe('what the recorded evening does not show', () => {
  const post = (path: string, body: unknown, state = makeDemoState()) => answer(state, 'POST', path, body);

  it('refuses a stranger in a pause, with the words of the engine', () => {
    expect(post('/screen/pause', { who: ['papa'], duration_minutes: 5 })).toEqual({
      http: 400,
      body: { error: 'not child members: papa (only role: child members can be paused)' },
    });
  });

  it.each([
    ['/screen/pause', { who: 'kids', until: 'noon' }, 'until must be "wake"'],
    ['/screen/pause', { who: 'kids', duration_minutes: 1441 }, 'duration_minutes must be 1-1440'],
    ['/screen/pause', { who: 'kids', duration_minutes: 'x' }, 'duration_minutes must be an integer'],
    ['/screen/override', { target: 'Alex', minutes: 5, until: '23:00' }, 'pass minutes or until, not both'],
    ['/screen/homework', { target: 'Alex', action: 'x' }, 'action must be start or stop'],
    ['/screen/mirror/Alex', { platform: ' ' }, 'platform required (non-empty string)'],
    ['/screen/block', { target: 'nobody' }, 'Unknown target: nobody'],
    [
      '/screen/schedule/Sam',
      { layer: 'sunday', curfew: '00:30', wake: '10:00' },
      'the sunday row counts for that day alone, so its curfew must be 12:00 or later',
    ],
    [
      '/screen/schedule/Sam',
      { layer: 'friday', curfew: '11:59', wake: '10:00' },
      'the friday row counts for that day alone, so its curfew must be 12:00 or later',
    ],
  ])('POST %s %o is refused', (path, body, error) => {
    expect(post(path, body)).toEqual({ http: 400, body: { error } });
  });

  it('a Friday of its own replaces the weekend, and Saturday follows the weekend', () => {
    const state = makeDemoState();
    post('/screen/schedule/Sam', { layer: 'friday', curfew: '21:15', wake: '15:00' }, state);
    const { body } = answer(state, 'GET', '/screen/status');
    expect(body).toMatchObject({
      children: [{}, { schedule_type: 'friday', curfew: '21:15', next_wake: '2026-07-18T07:00:00' }],
    });
  });

  it('a pause of 24 hours can end in the next night', () => {
    const state = makeDemoState();
    expect(post('/screen/schedule/Sam', { layer: 'saturday', curfew: '20:00', wake: '10:00' }, state).http).toBe(200);
    post('/screen/pause', { who: ['Sam'], duration_minutes: 1440 }, state);
    const { body } = answer(state, 'GET', '/screen/status');
    expect(body).toMatchObject({
      children: [{ then_curfew_until: null }, { then_curfew_until: '2026-07-19T07:00:00' }],
      shared_devices: [{ then_curfew_until: '2026-07-19T08:30:00' }], // Alex sleeps longer
      screens: [{ then_curfew_until: null }, {}],
    });
  });

  it('more time that goes past a pause leaves no curfew to name', () => {
    const state = makeDemoState();
    const sam = () => (answer(state, 'GET', '/screen/status').body as { children: unknown[] }).children[1];
    post('/screen/pause', { who: ['Sam'], duration_minutes: 45 }, state); // until 21:30, the curfew begins at 21:00
    post('/screen/override', { target: 'Sam', minutes: 30 }, state);
    expect(sam()).toMatchObject({ hold_kind: 'pause', then_curfew_until: '2026-07-18T07:00:00' });
    post('/screen/override', { target: 'Sam', minutes: 60 }, state);
    expect(sam()).toMatchObject({ hold_kind: 'pause', then_curfew_until: null });
  });

  it('asks a device only when something is closed on it', () => {
    const state = makeDemoState();
    state.refuses.add('02:00:00:00:00:03'); // the TV
    expect(post('/screen/override', { target: 'salon_tv', minutes: 5 }, state).body).not.toHaveProperty('failures');
    const end = post('/screen/homework', { target: 'Sam', action: 'stop' }, state); // none runs
    expect(end.body).toEqual({ status: 'stopped', target: 'Sam' });
  });

  it('a curfew at noon is one of that day', () => {
    expect(post('/screen/schedule/Sam', { layer: 'friday', curfew: '12:00', wake: '10:00' }).http).toBe(200);
  });

  it('an unknown route is a 404', () => {
    expect(answer(makeDemoState(), 'GET', '/screen/nothing').http).toBe(404);
  });

  it('names the devices of a request in the order of the engine', () => {
    expect(devicesFor('/screen/pause', { who: ['Sam'] })).toEqual([
      '02:00:00:00:00:03',
      '02:00:00:00:00:04',
      '02:00:00:00:00:05',
      '02:00:00:00:00:06',
      '02:00:00:00:00:02',
    ]);
    const both = ['02:00:00:00:00:04', '02:00:00:00:00:05'];
    expect(devicesFor('/screen/block', { target: 'console' })).toEqual(both);
    expect(devicesFor('/screen/slowlane/console', null)).toEqual(both);
    expect(devicesFor('/screen/status', null)).toEqual([]);
    const homework = devicesFor('/screen/homework', { target: 'Sam', action: 'start' });
    expect(homework[0]).toBe('02:00:00:00:00:06'); // the family computer, not Sam's own tablet
  });
});
