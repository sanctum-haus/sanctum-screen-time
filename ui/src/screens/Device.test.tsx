/*
 * Devices screen behavior tests. ../testEngine.ts answers the requests.
 *
 * Gates:
 *  - one row per screen, one for all shared devices, and the kids' devices
 *  - HoldBadge: «Bloqué par un parent · depuis 19 h 30 · jusqu'à demain 9 h 00»
 *  - CoverageBadges: how firmly, and what the firewall confirmed
 *  - block/unblock post the right payloads and settle on engine truth
 *  - slow lane: POST /screen/slowlane {target, mbit, duration_minutes}
 *    (duration REQUIRED), DELETE /screen/slowlane/{target} to lift
 *  - honesty: a refusal → red ErrorBanner, NO state flip
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { BROKEN, startTestEngine } from '../testEngine';
import type { ConsolePlaytime, DeviceCoverage, ScreenStatus, StatusResponse } from '../types';
import { confirmation, CoverageBadges, coverageText } from '../components/CoverageBadges';
import { failureLine } from '../components/ErrorBanner';
import { holdLine, type Held } from '../components/HoldBadge';
import { ApiError } from '../api';
import { ErrorBanner } from '../components/ErrorBanner';
import { deviceTone, Devices, playtimeLine } from './Device';

const engine = startTestEngine();

async function renderDevices() {
  render(<Devices />);
  await screen.findByTestId('device-salon_tv');
}

/** The engine's status, with other values in the rows of the TV and the console. */
function withScreens(change: Partial<ScreenStatus>): void {
  const real = globalThis.fetch;
  vi.stubGlobal('fetch', async (path: string, init?: RequestInit) => {
    const reply = await real(path, init);
    if (path !== '/screen/status') return reply;
    const status = (await reply.json()) as StatusResponse;
    const screens = status.screens.map((s) => ({ ...s, ...change }));
    return new Response(JSON.stringify({ ...status, screens }));
  });
}

const row = (target: string) => screen.getByTestId(`device-${target}`);
/** The buttons of a row. */
const labels = (target: string) =>
  within(row(target)).queryAllByRole('button').map((b) => b.textContent);
const tap = (target: string, name: string) =>
  fireEvent.click(within(row(target)).getByRole('button', { name }));

describe('holdLine (pure)', () => {
  const now = new Date('2026-07-17T20:45:00');
  const held = (change: Partial<Held>): Held => ({
    hold_kind: 'manual',
    held_by: 'parent',
    held_since: '2026-07-17T19:30:00',
    hold_expires_at: '2026-07-18T09:00:00',
    hold_reason: null,
    next_wake: '2026-07-18T07:00:00',
    ...change,
  });

  it('says what, since when, and until when', () => {
    expect(holdLine(held({}), now)).toBe(
      "Bloqué par un parent · depuis 19 h 30 · jusqu'à demain 9 h 00",
    );
    expect(holdLine(held({ hold_kind: 'pause', hold_expires_at: '2026-07-17T21:45:00' }), now)).toBe(
      "En pause · depuis 19 h 30 · jusqu'à 21 h 45",
    );
  });

  it('a curfew ends with the next opening', () => {
    const curfew = held({ hold_kind: 'curfew', hold_expires_at: null });
    expect(holdLine(curfew, now)).toBe("Couvre-feu · depuis 19 h 30 · jusqu'à demain 7 h 00");
  });

  it('a pause that ends in the curfew says what follows', () => {
    const tv = { hold_kind: 'pause', curfew: '21:00', curfew_active: false };
    const line = (end: string, change: Partial<Held> = {}) =>
      holdLine(held({ ...tv, hold_expires_at: `2026-07-17T${end}:00`, ...change }), now);
    const then = " · puis couvre-feu jusqu'à demain 7 h 00";
    expect(line('21:45')).toBe(`En pause · depuis 19 h 30 · jusqu'à 21 h 45${then}`);
    expect(line('20:55')).toBe("En pause · depuis 19 h 30 · jusqu'à 20 h 55");
    expect(line('20:55', { curfew_active: true })).toContain(then);
    expect(line('21:45', { curfew: null })).not.toContain(then);
  });

  it('a hold from yesterday says so, and an unknown kind is still a block', () => {
    expect(holdLine(held({ hold_kind: 'new', held_since: '2026-07-16T22:00:00' }), now)).toBe(
      "Bloqué · depuis hier 22 h 00 · jusqu'à demain 9 h 00",
    );
  });
});

describe('coverage (pure)', () => {
  const device = (change: Partial<DeviceCoverage> = {}): DeviceCoverage => ({
    mac: '02:00:00:00:00:09',
    name: 'X',
    enforcement_class: 'hard-pause',
    last_verified_block: true,
    known_bypasses: [],
    ...change,
  });
  const unseen = device({ last_verified_block: null });
  const refuted = device({ last_verified_block: false });

  it('says how firmly the network closes a device', () => {
    expect(coverageText('hard-pause')).toBe('Coupe son accès à internet par la maison');
    expect(coverageText('services-dns')).toBe('Coupe certains services');
    expect(coverageText('presence-only')).toBe('Suivi seulement, aucun blocage');
    expect(coverageText('new-class')).toBe('new-class');
  });

  it('claims a confirmed block only when every device is confirmed', () => {
    expect(confirmation([device()])).toEqual({ text: 'blocage confirmé', ok: true });
    expect(confirmation([device(), unseen])).toEqual({ text: 'confirmé sur 1 de 2', ok: false });
    expect(confirmation([refuted, unseen])).toEqual({ text: 'pas encore confirmé', ok: false });
  });

  it('confirms nothing where the network cannot block, or where nothing is blocked', () => {
    expect(confirmation([device({ enforcement_class: 'presence-only' })])).toBeNull();
    render(<CoverageBadges devices={[device(), device()]} blocked={false} />);
    // One badge per class.
    expect(screen.getByText('Coupe son accès à internet par la maison')).toBeTruthy();
    expect(screen.queryByText('blocage confirmé')).toBeNull();
  });
});

describe('failureLine (pure)', () => {
  it('names the device where the home has a name for it', () => {
    const names = new Map([['tv', 'Télé'], ['02:00:00:00:00:04', 'Console']]);
    const refused = { mac: '02:00:00:00:00:04', error: 'block_failed' };
    expect(failureLine({ ...refused, target: 'tv' }, names)).toBe('Télé · 02:00:00:00:00:04 · block_failed');
    expect(failureLine(refused, names)).toBe('Console · 02:00:00:00:00:04 · block_failed');
    expect(failureLine(refused)).toBe('02:00:00:00:00:04 · block_failed');
    expect(failureLine({ target: 'x', error: null }, names)).toBe('x');
    expect(failureLine({ error: null })).toBe('?');
  });

  it('two failures of one device are two lines', () => {
    const failures = [{ mac: 'a', error: 'one' }, { mac: 'a', error: 'two' }];
    render(<ErrorBanner error={new ApiError('partial', 'x', { failures })} />);
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual(['a · one', 'a · two']);
  });
});

describe('deviceTone / playtimeLine (pure)', () => {
  it('device tone: blocked → bad, slow lane → warn, else ok', () => {
    const slow = { mbit: 5, expires_at: '2026-07-17T21:45:00' };
    expect(deviceTone(true, slow)).toBe('bad');
    expect(deviceTone(false, slow)).toBe('warn');
    expect(deviceTone(false, undefined)).toBe('ok');
  });

  it("the console maker's own playtime", () => {
    const line = (row: ConsolePlaytime) => playtimeLine('PlayStation', row);
    const left = { remaining_seconds: 9000, today_limit_seconds: 14400 };
    const locked = { blocked: true, reason: 'outside_window' };
    const unread = { text: 'PlayStation · lecture impossible', locked: false };

    expect(line({ blocked: false, reason: 'within_limit', ...left })).toEqual({
      text: 'PlayStation · 2 h 30 restantes',
      locked: false,
    });
    expect(line({ blocked: false, reason: 'unrestricted' }).text).toBe('PlayStation · ouvert');
    expect(line(locked)).toEqual({ text: 'PlayStation · bloqué · hors des heures', locked: true });
    expect(line({ blocked: null, reason: 'no_credentials', configured: false })).toEqual({
      text: 'PlayStation · pas connecté',
      locked: false,
    });
    expect(line({ blocked: null, reason: 'multiple_children', configured: true }).text).toBe(
      'PlayStation · plusieurs enfants',
    );
    // A read that failed: nothing yet, or the values from before.
    expect(line({ blocked: null, reason: 'read_failed', configured: false, error: 'x' })).toEqual(unread);
    expect(line({ ...locked, ...left, configured: true, error: 'x' })).toEqual(unread);
  });
});

describe('rendering from status + coverage', () => {
  it('shows screen rows, one shared row, and kids’ devices', async () => {
    await renderDevices();
    expect(row('salon_tv').textContent).toContain('Télé du salon');
    expect(row('shared').textContent).toContain('Ordi de la famille');
    // Kids' devices (coverage rows with an owner) — badges only.
    const phone = screen.getByTestId('kid-device-02:00:00:00:00:01');
    expect(phone.textContent).toBe("Téléphone d'AlexCoupe son accès à internet par la maison");
    expect(screen.getByTestId('kid-device-02:00:00:00:00:02').textContent).toContain('Tablette de Sam');
    expect(
      screen.getByText("Les données cellulaires d'un téléphone ne sont pas coupées."),
    ).toBeTruthy();
  });

  it('the buttons of a device stand in a group with its name', async () => {
    await renderDevices();
    for (const [target, name, first] of [
      ['salon_tv', 'Télé du salon', 'Bloquer'],
      ['console', 'Console du sous-sol', 'Débloquer'],
      ['shared', 'Ordi de la famille', 'Bloquer'],
    ] as const) {
      expect(within(row(target)).getByRole('group', { name })).toBeTruthy();
      expect(labels(target)).toEqual([first, "Jusqu'à…", 'Ralentir']);
    }
  });

  describe('a screen without a known device', () => {
    it('says so, and offers nothing that the engine refuses', async () => {
      withScreens({ device_count: 0 });
      await renderDevices();
      expect(row('salon_tv').textContent).toContain('Aucun appareil connu pour cet écran');
      expect(labels('salon_tv')).toEqual([]);
      // It was blocked before, so a parent can still open it.
      expect(labels('console')).toEqual(['Débloquer', "Jusqu'à…"]);
      expect(row('shared').textContent).not.toContain('Aucun appareil');
    });

    it('can still be closed by the account of its maker, once a parent connected it', async () => {
      withScreens({ device_count: 0, psn: { blocked: false, reason: 'unrestricted' } });
      await renderDevices();
      expect(labels('salon_tv')).toEqual(['Bloquer', "Jusqu'à…"]);
    });

    it('gets its full speed back', async () => {
      withScreens({ device_count: 0, slowlane: { mbit: 5, expires_at: '2026-07-17T21:45:00' } });
      await renderDevices();
      expect(labels('salon_tv')).toEqual(['Rétablir la vitesse']);
    });
  });

  describe('the end of more time on a screen', () => {
    const EARLY = '2026-07-17T20:55:00'; // the curfew is at 21:00
    const LATE = '2026-07-17T21:30:00';
    it.each<[string, Partial<ScreenStatus>, boolean]>([
      ['before the curfew nothing closes then', { override_until: EARLY }, false],
      [
        'but it moves the timer of a connected maker',
        { override_until: EARLY, psn: { blocked: false, reason: 'unrestricted' } },
        true,
      ],
      ['after the curfew it closes then', { override_until: LATE }, true],
      ['it does not open what a parent blocked', { override_until: LATE, blocked: true }, false],
    ])('%s', async (_why, change, shown) => {
      withScreens(change);
      await renderDevices();
      expect(row('salon_tv').textContent?.includes("Débloqué jusqu'à")).toBe(shown);
    });
  });

  it('the blocked console says by whom, until when, and what is confirmed', async () => {
    await renderDevices();
    expect(row('console').dataset['tone']).toBe('bad');
    expect(row('console').textContent).toContain(
      "Bloqué par un parent · depuis 19 h 30 · jusqu'à demain 9 h 00",
    );
    // Its cable is confirmed. Its Wi-Fi was never seen, and the row says so.
    expect(row('console').textContent).toContain('confirmé sur 1 de 2');
    // Nothing is claimed for a device that is open.
    expect(row('salon_tv').textContent).not.toContain('confirmé');
  });

  it("a paused child's devices say whether the block is confirmed", async () => {
    await fetch('/screen/pause', { method: 'POST', body: '{"who": ["Sam"], "until": "wake"}' });
    await renderDevices();
    expect(screen.getByTestId('kid-device-02:00:00:00:00:02').textContent).toContain('pas encore confirmé');
    expect(screen.getByTestId('kid-device-02:00:00:00:00:01').textContent).not.toContain('confirmé');
  });
});

describe('keep open until a clock time', () => {
  it.each([
    ['salon_tv', "Laisser l'accès ouvert : Télé du salon"],
    ['shared', "Laisser l'accès ouvert : Ordi de la famille"],
  ])("«Jusqu'à…» on %s posts /screen/override with until", async (target, title) => {
    await renderDevices();
    tap(target, "Jusqu'à…");
    const dialog = screen.getByRole('dialog', { name: title });
    fireEvent.click(within(dialog).getByRole('button', { name: '23 h 30' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Laisser ouvert' }));
    await waitFor(() => expect(row(target).textContent).toContain("Débloqué jusqu'à 23 h 30"));
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(engine.actions).toEqual([['POST', '/screen/override', { target, until: '23:30' }]]);
  });

  it('sends the hour that a parent types', async () => {
    await renderDevices();
    tap('salon_tv', "Jusqu'à…");
    const dialog = within(screen.getByRole('dialog'));
    fireEvent.change(dialog.getByLabelText('Ou choisir une heure'), { target: { value: '22:15' } });
    fireEvent.click(dialog.getByRole('button', { name: 'Laisser ouvert' }));
    await waitFor(() => expect(row('salon_tv').textContent).toContain("Débloqué jusqu'à 22 h 15"));
    expect(engine.actions).toEqual([
      ['POST', '/screen/override', { target: 'salon_tv', until: '22:15' }],
    ]);
  });
});

describe('block / unblock', () => {
  it.each([
    ['salon_tv', '7 h 00'],
    ['shared', '8 h 30'],
  ])('«Bloquer» on %s holds it until its next opening', async (target, opening) => {
    await renderDevices();
    tap(target, 'Bloquer');
    await waitFor(() => expect(row(target).dataset['tone']).toBe('bad'));
    expect(engine.actions).toEqual([['POST', '/screen/block', { target }]]);
    expect(row(target).textContent).toContain(
      `Bloqué par un parent · depuis 20 h 45 · jusqu'à demain ${opening}`,
    );
    expect(row(target).textContent).toContain('pas encore confirmé');
    expect(within(row(target)).getByRole('button', { name: 'Débloquer' })).toBeTruthy();
  });

  it('«Débloquer» opens the console', async () => {
    await renderDevices();
    tap('console', 'Débloquer');
    await waitFor(() => expect(row('console').dataset['tone']).toBe('ok'));
    expect(engine.actions).toEqual([['POST', '/screen/unblock', { target: 'console' }]]);
    expect(row('console').textContent).not.toContain('Bloqué par un parent');
  });

  it('one tap at a time: no button works before the engine has answered', async () => {
    await renderDevices();
    let answers = () => {};
    engine.gate = new Promise((resolve) => {
      answers = resolve;
    });
    tap('salon_tv', 'Bloquer');
    for (const b of screen.getAllByRole<HTMLButtonElement>('button')) expect(b.disabled).toBe(true);
    answers();
    await waitFor(() => expect(row('salon_tv').dataset['tone']).toBe('bad'));
    expect(engine.actions).toHaveLength(1);
  });
});

describe('slow lane', () => {
  it.each([
    ['salon_tv', 'Voie lente : Télé du salon'],
    ['shared', 'Voie lente : Ordi de la famille'],
  ])('%s: the sheet requires a duration, the row shows the throttle, DELETE lifts it', async (target, title) => {
    await renderDevices();
    tap(target, 'Ralentir');

    const dialog = within(screen.getByRole('dialog', { name: title }));
    expect(dialog.getByRole('radio', { name: '5 Mbit/s', checked: true })).toBeTruthy();
    const confirm = dialog.getByRole<HTMLButtonElement>('button', { name: 'Ralentir' });
    expect(confirm.disabled).toBe(true);
    fireEvent.click(dialog.getByRole('radio', { name: '1 h' }));
    expect(confirm.disabled).toBe(false);
    fireEvent.click(confirm);

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(row(target).dataset['tone']).toBe('warn');
    expect(row(target).textContent).toContain("Ralenti à 5 Mbit/s · jusqu'à 21 h 45");

    tap(target, 'Rétablir la vitesse');
    await waitFor(() => expect(row(target).dataset['tone']).toBe('ok'));
    expect(row(target).textContent).not.toContain('Ralenti à');
    expect(engine.actions).toEqual([
      ['POST', '/screen/slowlane', { target, mbit: 5, duration_minutes: 60 }],
      ['DELETE', `/screen/slowlane/${target}`],
    ]);
  });

  it.each([
    ['1 Mbit/s', '30 min', { mbit: 1, duration_minutes: 30 }],
    ['10 Mbit/s', '2 h', { mbit: 10, duration_minutes: 120 }],
  ])('sends the speed and the duration of the buttons: %s, %s', async (speed, duration, sent) => {
    await renderDevices();
    tap('salon_tv', 'Ralentir');
    const dialog = within(screen.getByRole('dialog'));
    fireEvent.click(dialog.getByRole('radio', { name: speed }));
    fireEvent.click(dialog.getByRole('radio', { name: duration }));
    fireEvent.click(dialog.getByRole('button', { name: 'Ralentir' }));
    await waitFor(() => expect(row('salon_tv').textContent).toContain(`Ralenti à ${speed}`));
    expect(engine.actions).toEqual([['POST', '/screen/slowlane', { target: 'salon_tv', ...sent }]]);
  });
});

describe('honest errors (the honesty gate)', () => {
  it('502 on block → red ErrorBanner with the engine message, row unchanged', async () => {
    await renderDevices();
    engine.broken = 'actions';
    tap('salon_tv', 'Bloquer');

    const banner = await screen.findByRole('alert');
    expect(banner.className).toBe('error-banner');
    expect(banner.textContent).toContain('Le serveur a renvoyé une erreur.');
    expect(banner.textContent).toContain(BROKEN);
    expect(row('salon_tv').dataset['tone']).toBe('ok');
    expect(within(row('salon_tv')).getByRole('button', { name: 'Bloquer' })).toBeTruthy();
  });

  it('a TV that does not obey is named', async () => {
    await renderDevices();
    engine.state.refuses = new Set(['02:00:00:00:00:03']);
    tap('salon_tv', 'Bloquer');
    const banner = await screen.findByRole('alert');
    expect(banner.textContent).toContain('Télé du salon · 02:00:00:00:00:03 · block_failed');
    expect(row('salon_tv').dataset['tone']).toBe('ok');
  });

  it('a firewall without a slow lane → the reason in the sheet, which stays open', async () => {
    await renderDevices();
    engine.state.slowLane = false;
    tap('salon_tv', 'Ralentir');
    const dialog = screen.getByRole('dialog', { name: 'Voie lente : Télé du salon' });
    fireEvent.click(within(dialog).getByRole('radio', { name: '30 min' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Ralentir' }));

    const banner = await screen.findByRole('alert');
    expect(dialog.contains(banner)).toBe(true);
    expect(banner.textContent).toContain('slow lane unavailable');
    expect(row('salon_tv').dataset['tone']).toBe('ok');

    // Another sheet starts without the old refusal.
    fireEvent.click(within(dialog).getByRole('button', { name: 'Annuler' }));
    tap('salon_tv', "Jusqu'à…");
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
