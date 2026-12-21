/*
 * Devices screen behavior tests (Task 4 gate).
 *
 * Same in-test engine pattern as Home.test: demo/fixtures.ts (typed
 * against src/types.ts) serves GET /screen/status + /screen/coverage and
 * applies mutations honestly; failure cases reuse the injected replies.
 *
 * Gates:
 *  - per-screen rows + shared + kids' devices from status/coverage
 *  - HoldBadge: «Bloqué manuellement par papa · expire à 10 h 00»
 *  - RungBadges: réseau ✓ / miroir ⚠︎ périmé / agent ✓|—
 *  - block/unblock post the right payloads and settle on engine truth
 *  - slow lane: POST /screen/slowlane {target, mbit, duration_minutes}
 *    (duration REQUIRED), DELETE /screen/slowlane/{target} to lift
 *  - honesty: injected 502 → red ErrorBanner, NO state flip
 */

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  applyBlock,
  applyOverride,
  applySlowlane,
  applySlowlaneLift,
  applyUnblock,
  buildCoverage,
  buildStatus,
  injected502,
  makeDemoState,
  type DemoState,
  type Reply,
} from '../../demo/fixtures';
import { setLocale } from '../i18n';
import type { Hold } from '../types';
import { holdLine } from '../components/HoldBadge';
import { rungText } from '../components/RungBadges';
import { deviceTone, Devices } from './Device';

const NOW = new Date('2026-07-17T20:45:00');

let state: DemoState;
let failWith: Reply | null = null;
const fetchMock = vi.fn<typeof fetch>();

function json(reply: Reply): Response {
  return new Response(JSON.stringify(reply.body), {
    status: reply.http,
    headers: { 'Content-Type': 'application/json' },
  });
}

function installRoutes(): void {
  fetchMock.mockImplementation(async (input, init) => {
    const url = String(input);
    const method = init?.method ?? 'GET';
    const path = url.split('?')[0] ?? url;
    const body = (init?.body ? JSON.parse(String(init.body)) : {}) as Record<string, unknown>;
    const actor = new Headers(init?.headers).get('X-Sanctum-Actor') ?? 'test';

    if (method === 'GET' && path === '/screen/status') {
      return json({ http: 200, body: buildStatus(state, NOW) });
    }
    if (method === 'GET' && path === '/screen/coverage') {
      return json({ http: 200, body: buildCoverage(state, NOW) });
    }
    if ((method === 'POST' || method === 'DELETE') && failWith !== null) {
      return json(failWith); // injected failure — state NEVER mutates
    }
    if (method === 'POST' && path === '/screen/block') {
      return json(applyBlock(state, actor, NOW, body));
    }
    if (method === 'POST' && path === '/screen/override') {
      return json(applyOverride(state, actor, NOW, body));
    }
    if (method === 'POST' && path === '/screen/unblock') {
      return json(applyUnblock(state, actor, NOW, body));
    }
    if (method === 'POST' && path === '/screen/slowlane') {
      return json(applySlowlane(state, actor, NOW, body));
    }
    if (method === 'DELETE' && path.startsWith('/screen/slowlane/')) {
      const target = decodeURIComponent(path.slice('/screen/slowlane/'.length));
      return json(applySlowlaneLift(state, actor, NOW, target));
    }
    return json({ http: 404, body: { error: `not found: ${method} ${path}` } });
  });
}

beforeEach(() => {
  setLocale('fr-CA');
  state = makeDemoState(NOW);
  failWith = null;
  vi.stubGlobal('fetch', fetchMock);
  fetchMock.mockReset();
  installRoutes();
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function renderDevices() {
  render(<Devices />);
  await screen.findByTestId('device-salon_tv');
  await screen.findByTestId('device-console');
}

describe('holdLine / rungText / deviceTone (pure)', () => {
  it('renders the held-until exemplar: «Bloqué manuellement par papa · expire à 10 h 00»', () => {
    const hold: Hold = {
      target: 'console',
      created_by: 'papa',
      created_at: '2026-07-17T19:30:00',
      expires_at: '2026-07-18T10:00:00',
      reason: 'manual',
    };
    expect(holdLine(hold)).toBe('Bloqué manuellement par papa · expire à 10 h 00');
    expect(holdLine({ ...hold, expires_at: null })).toBe(
      'Bloqué manuellement par papa · expire au réveil',
    );
    expect(holdLine({ ...hold, reason: 'pause', created_by: 'maman' })).toBe(
      'Mis en pause par maman · expire à 10 h 00',
    );
  });

  it('renders the rung grammar: réseau ✓ / miroir ⚠︎ périmé / agent —', () => {
    expect(rungText('network', 'ok')).toBe('réseau ✓');
    expect(rungText('mirror', 'stale')).toBe('miroir ⚠︎ périmé');
    expect(rungText('mirror', 'missing')).toBe('miroir —');
    expect(rungText('agent', 'ok')).toBe('agent ✓');
    expect(rungText('agent', 'unknown')).toBe('agent ?');
  });

  it('device tone: blocked → bad, slow lane → warn, else ok', () => {
    expect(deviceTone(true, null)).toBe('bad');
    expect(deviceTone(false, { mbit: 5, expires_at: '2026-07-17T21:45:00' })).toBe('warn');
    expect(deviceTone(false, null)).toBe('ok');
  });
});

describe('rendering from status + coverage', () => {
  it('shows PlayStation, Nintendo, and Xbox playtime on the screen row', async () => {
    state.screens[0]!.psn = {
      blocked: false,
      reason: 'within_limit',
      configured: true,
      remaining_seconds: 9000,
      today_limit_seconds: 14400,
    };
    state.screens[1]!.nintendo = {
      blocked: true,
      reason: 'outside_window',
      configured: true,
      remaining_seconds: 0,
      today_limit_seconds: 0,
    };
    state.screens[1]!.xbox = {
      blocked: true,
      reason: 'platform_locked',
      configured: true,
      remaining_seconds: 0,
      today_limit_seconds: null,
    };
    await renderDevices();
    expect(screen.getByTestId('device-salon_tv').textContent).toContain(
      'PlayStation · 2 h 30 restantes',
    );
    expect(screen.getByTestId('device-console').textContent).toContain(
      'Nintendo · bloqué · hors des heures',
    );
    expect(screen.getByTestId('device-console').textContent).toContain(
      'Xbox · bloqué · verrou parental',
    );
  });

  it('shows screen rows, shared devices, and kids’ devices', async () => {
    await renderDevices();
    expect(screen.getByTestId('device-salon_tv').textContent).toContain('Télé du salon');
    expect(screen.getByTestId('device-console').textContent).toContain('Console du sous-sol');
    expect(screen.getByTestId('device-shared-ordi_famille').textContent).toContain(
      'Ordi de la famille',
    );
    // Kids' devices (coverage rows with an owner) — badges only.
    expect(screen.getByTestId(`kid-device-FA:CE:DE:CA:CA:01`).textContent).toContain(
      "Téléphone d'Alex",
    );
    expect(screen.getByTestId(`kid-device-FA:CE:DE:CA:CA:02`).textContent).toContain(
      'Tablette de Sam',
    );
  });

  it('console carries the papa hold badge and the bad tone', async () => {
    await renderDevices();
    const consoleRow = screen.getByTestId('device-console');
    expect(consoleRow.dataset['tone']).toBe('bad');
    expect(consoleRow.textContent).toContain(
      'Bloqué manuellement par papa · expire à 10 h 00',
    );
    // Its two underlying devices each show their own rungs.
    expect(consoleRow.textContent).toContain('PC de jeu');
    expect(consoleRow.textContent).toContain('agent ✓');
  });

  it('the stale-mirror fixture reads «miroir ⚠︎ périmé»', async () => {
    await renderDevices();
    const samTablet = screen.getByTestId('kid-device-FA:CE:DE:CA:CA:02');
    expect(samTablet.textContent).toContain('miroir ⚠︎ périmé');
    const tv = screen.getByTestId('device-salon_tv');
    expect(tv.textContent).toContain('réseau ✓');
    expect(tv.textContent).toContain('miroir —');
  });
});

describe('keep open until a clock time', () => {
  it('«Jusqu\'à…» posts /screen/override with until', async () => {
    await renderDevices();
    const tv = screen.getByTestId('device-salon_tv');
    fireEvent.click(within(tv).getByRole('button', { name: "Jusqu'à…" }));
    const dialog = screen.getByRole('dialog', { name: 'Garder Télé du salon ouvert' });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Garder ouvert' }));
    await waitFor(() => {
      expect(screen.getByTestId('device-salon_tv').textContent).toContain("Débloqué jusqu'à");
    });
    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/screen/override') && init?.method === 'POST',
    )!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({ target: 'salon_tv', until: '01:00' });
  });
});

describe('block / unblock', () => {
  it('«Bloquer» posts /screen/block and the row settles blocked with its hold', async () => {
    await renderDevices();
    const tv = screen.getByTestId('device-salon_tv');
    fireEvent.click(within(tv).getByRole('button', { name: 'Bloquer' }));

    await waitFor(() => {
      expect(screen.getByTestId('device-salon_tv').dataset['tone']).toBe('bad');
    });
    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/screen/block') && init?.method === 'POST',
    )!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({ target: 'salon_tv' });
    // Engine truth: until-wake manual hold, owner visible.
    expect(screen.getByTestId('device-salon_tv').textContent).toContain(
      'Bloqué manuellement par app · expire au réveil',
    );
    expect(within(screen.getByTestId('device-salon_tv')).getByRole('button', { name: 'Débloquer' })).toBeTruthy();
  });

  it('«Débloquer» posts /screen/unblock and shows the anti-re-block override window', async () => {
    await renderDevices();
    fireEvent.click(
      within(screen.getByTestId('device-console')).getByRole('button', { name: 'Débloquer' }),
    );

    await waitFor(() => {
      expect(screen.getByTestId('device-console').dataset['tone']).toBe('ok');
    });
    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/screen/unblock') && init?.method === 'POST',
    )!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({ target: 'console' });
    const row = screen.getByTestId('device-console');
    expect(row.textContent).not.toContain('Bloqué manuellement');
    expect(row.textContent).toContain("Débloqué jusqu'à 8 h 45"); // 20:45 + 12 h
  });

  it('shared devices block as the shared group (engine parity)', async () => {
    await renderDevices();
    fireEvent.click(
      within(screen.getByTestId('device-shared-ordi_famille')).getByRole('button', {
        name: 'Bloquer',
      }),
    );
    await waitFor(() => {
      expect(screen.getByTestId('device-shared-ordi_famille').dataset['tone']).toBe('bad');
    });
    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/screen/block') && init?.method === 'POST',
    )!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({ target: 'shared' });
  });
});

describe('slow lane', () => {
  it('sheet requires a duration, posts the payload, row shows the throttle, DELETE lifts it', async () => {
    await renderDevices();
    const tv = screen.getByTestId('device-salon_tv');
    fireEvent.click(within(tv).getByRole('button', { name: 'Ralentir' }));

    const dialog = screen.getByRole('dialog', { name: 'Voie lente — Télé du salon' });
    // 5 Mbit/s preselected; duration REQUIRED → confirm disabled.
    expect(
      within(dialog).getByRole('radio', { name: '5 Mbit/s' }).getAttribute('aria-checked'),
    ).toBe('true');
    const confirm = within(dialog).getByRole('button', { name: 'Ralentir' });
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(within(dialog).getByRole('radio', { name: '1 h' }));
    expect((confirm as HTMLButtonElement).disabled).toBe(false);
    fireEvent.click(confirm);

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/screen/slowlane') && init?.method === 'POST',
    )!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({
      target: 'salon_tv',
      mbit: 5,
      duration_minutes: 60,
    });

    // Engine truth: warn tone + the honest throttle line.
    const row = screen.getByTestId('device-salon_tv');
    expect(row.dataset['tone']).toBe('warn');
    expect(row.textContent).toContain("Ralenti à 5 Mbit/s · jusqu'à 21 h 45"); // 20:45 + 60

    // Lift: DELETE /screen/slowlane/{target}.
    fireEvent.click(within(row).getByRole('button', { name: 'Rétablir la vitesse' }));
    await waitFor(() => {
      expect(screen.getByTestId('device-salon_tv').dataset['tone']).toBe('ok');
    });
    const del = fetchMock.mock.calls.find(([, init]) => init?.method === 'DELETE')!;
    expect(String(del[0])).toContain('/screen/slowlane/salon_tv');
    expect(screen.getByTestId('device-salon_tv').textContent).not.toContain('Ralenti à');
  });
});

describe('honest errors (the honesty gate)', () => {
  it('502 on block → red ErrorBanner with the engine message, row unchanged', async () => {
    await renderDevices();
    failWith = injected502();

    fireEvent.click(
      within(screen.getByTestId('device-salon_tv')).getByRole('button', { name: 'Bloquer' }),
    );

    const banner = await screen.findByRole('alert');
    expect(banner.className).toBe('error-banner');
    expect(banner.textContent).toContain("Le serveur a renvoyé une erreur. Rien n'a été modifié.");
    expect(banner.textContent).toContain('injected server error (demo)');

    // NO state flip — the row still shows the last engine truth.
    const row = screen.getByTestId('device-salon_tv');
    expect(row.dataset['tone']).toBe('ok');
    expect(row.textContent).not.toContain('Bloqué manuellement');
    expect(within(row).getByRole('button', { name: 'Bloquer' })).toBeTruthy();
  });

  it('502 on slow lane → banner, sheet stays open for retry', async () => {
    await renderDevices();
    failWith = injected502();

    fireEvent.click(
      within(screen.getByTestId('device-salon_tv')).getByRole('button', { name: 'Ralentir' }),
    );
    const dialog = screen.getByRole('dialog', { name: 'Voie lente — Télé du salon' });
    fireEvent.click(within(dialog).getByRole('radio', { name: '30 min' }));
    fireEvent.click(within(dialog).getByRole('button', { name: 'Ralentir' }));

    await screen.findByRole('alert');
    expect(screen.getByRole('dialog')).toBeTruthy(); // failure never pretends to finish
    expect(screen.getByTestId('device-salon_tv').dataset['tone']).toBe('ok');
  });
});
