/*
 * Home screen behavior tests (Task 3 gate).
 *
 * The fetch mock speaks the SAME contract as demo/server.mjs by reusing
 * demo/fixtures.ts (typed against src/types.ts) as an in-test engine:
 * GET /screen/status is built from live DemoState, mutations apply to it
 * honestly, and failure cases reuse the injected 502/partial replies.
 *
 * Gates:
 *  - KidCard per child from the roster (nothing hardcoded)
 *  - status dot ok/warn/bad from blocked/wind-down state
 *  - budget bar only when configured
 *  - Pause flow: armed --bad button → ConfirmSheet → REQUIRED duration →
 *    optimistic flip → engine truth
 *  - honesty: 502/partial → revert + red ErrorBanner (failures listed),
 *    NEVER success UI
 *  - quick actions post the right payloads (+15/+30 override, bedtime
 *    until_wake pause, homework start)
 *  - fr-CA copy by default («Pause internet», «Jusqu'au réveil»)
 */

import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  applyHomework,
  applyOverride,
  applyPause,
  buildStatus,
  injected502,
  injectedPartial,
  makeDemoState,
  type DemoState,
  type Reply,
} from '../../demo/fixtures';
import { setLocale, t } from '../i18n';
import { formatClock } from '../time';
import type { ChildStatus } from '../types';
import { kidTone, nextEventLine } from '../components/KidCard';
import { Home } from './Home';

// Same pinned instant the demo server uses — fixtures are TZ-independent.
const NOW = new Date('2026-07-17T20:45:00');

let state: DemoState;
const fetchMock = vi.fn<typeof fetch>();

function json(reply: Reply): Response {
  return new Response(JSON.stringify(reply.body), {
    status: reply.http,
    headers: { 'Content-Type': 'application/json' },
  });
}

/** Route table: mutations marked failing reply injected, state untouched. */
let failWith: Reply | null = null;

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
    if (method === 'POST' && failWith !== null) {
      return json(failWith); // injected failure — state NEVER mutates
    }
    if (method === 'POST' && path === '/screen/pause') {
      return json(applyPause(state, actor, NOW, body));
    }
    if (method === 'POST' && path === '/screen/override') {
      return json(applyOverride(state, actor, NOW, body));
    }
    if (method === 'POST' && path === '/screen/homework') {
      return json(applyHomework(state, actor, NOW, body));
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

async function renderHome() {
  render(<Home />);
  // Wait for the roster to land (fixture kids, never hardcoded names).
  await screen.findByTestId('kid-card-Alex');
  await screen.findByTestId('kid-card-Sam');
}

function alexFixture(): ChildStatus {
  const c = state.children.find((k) => k.name === 'Alex');
  if (!c) throw new Error('fixture kid Alex missing');
  return c;
}

describe('kidTone / nextEventLine (pure)', () => {
  it('classifies ok / warn (wind-down) / bad (blocked)', () => {
    const alex = alexFixture(); // 75 min out, 30 min wind-down → ok
    expect(kidTone(alex)).toBe('ok');

    const sam = state.children.find((k) => k.name === 'Sam')!; // 15 min out → warn
    expect(kidTone(sam)).toBe('warn');

    expect(kidTone({ ...alex, personal_blocked: true })).toBe('bad');
    expect(kidTone({ ...alex, curfew_active: true })).toBe('bad');
  });

  it('next-event precedence: hold > bonus > wind-down > curfew countdown', () => {
    const alex = alexFixture();
    setLocale('fr-CA');

    expect(nextEventLine(alex, null)).toBe('Couvre-feu dans 1 h 15');

    const paused: ChildStatus = {
      ...alex,
      personal_blocked: true,
      hold: {
        target: 'Alex',
        created_by: 'app',
        created_at: '2026-07-17T20:45:00',
        expires_at: '2026-07-17T21:45:00',
        reason: 'pause',
      },
    };
    expect(nextEventLine(paused, null)).toBe(
      t('kid.pausedUntil', { time: formatClock('2026-07-17T21:45:00') }),
    );

    const untilWake: ChildStatus = { ...paused, hold: { ...paused.hold!, expires_at: null } };
    expect(nextEventLine(untilWake, null)).toBe("En pause jusqu'au réveil");

    const bonus: ChildStatus = { ...alex, override_until: '2026-07-17T21:15:00' };
    expect(nextEventLine(bonus, null)).toBe(
      t('kid.bonusUntil', { time: formatClock('2026-07-17T21:15:00') }),
    );

    expect(nextEventLine(alex, '2026-07-17T22:45:00')).toBe(
      t('kid.homeworkUntil', { time: formatClock('2026-07-17T22:45:00') }),
    );

    const sam = state.children.find((k) => k.name === 'Sam')!;
    expect(nextEventLine(sam, null)).toBe(
      t('kid.winddown', { time: formatClock('2026-07-17T21:00:00') }),
    );
  });
});

describe('rendering from the roster', () => {
  it('renders a KidCard per child with status dots and fr-CA copy', async () => {
    await renderHome();
    expect(screen.getByTestId('kid-card-Alex').dataset['tone']).toBe('ok');
    expect(screen.getByTestId('kid-card-Sam').dataset['tone']).toBe('warn');
    // THE pause button, fr default («Pause internet»), not armed yet.
    const pause = screen.getByRole('button', { name: 'Pause internet' });
    expect(pause.className).toBe('pause-button');
  });

  it('shows the budget bar only for the kid with a configured budget', async () => {
    await renderHome();
    const alexCard = screen.getByTestId('kid-card-Alex');
    const samCard = screen.getByTestId('kid-card-Sam');
    expect(alexCard.querySelector('.budget')).not.toBeNull();
    expect(samCard.querySelector('.budget')).toBeNull();
    // 36 min remaining out of 120.
    expect(alexCard.textContent).toContain("Il reste 36 min aujourd'hui");
  });
});

describe('pause flow (ConfirmSheet)', () => {
  it('arms the button (--bad class) while the sheet is open and requires a duration', async () => {
    await renderHome();
    const pause = screen.getByRole('button', { name: 'Pause internet' });
    fireEvent.click(pause);

    // Armed: --bad only while armed.
    expect(pause.className).toBe('pause-button pause-armed');

    const dialog = screen.getByRole('dialog', { name: 'Pause internet' });
    expect(dialog).toBeTruthy();
    // Who: «Tous les enfants» preselected + one option per roster kid.
    expect(screen.getByRole('radio', { name: 'Tous les enfants' }).getAttribute('aria-checked')).toBe('true');
    expect(screen.getByRole('radio', { name: 'Alex' })).toBeTruthy();
    expect(screen.getByRole('radio', { name: 'Sam' })).toBeTruthy();

    // REQUIRED duration: confirm disabled until one is chosen.
    const confirm = screen.getByRole('button', { name: 'Mettre en pause' });
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    fireEvent.click(screen.getByRole('radio', { name: 'Souper 1 h' }));
    expect((confirm as HTMLButtonElement).disabled).toBe(false);

    // Custom requires a positive integer.
    fireEvent.click(screen.getByRole('radio', { name: 'Personnalisé' }));
    expect((confirm as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Durée (minutes)'), { target: { value: '45' } });
    expect((confirm as HTMLButtonElement).disabled).toBe(false);
  });

  it('confirm posts pause, flips cards optimistically, then settles on engine truth', async () => {
    await renderHome();
    fireEvent.click(screen.getByRole('button', { name: 'Pause internet' }));
    fireEvent.click(screen.getByRole('radio', { name: 'Souper 1 h' }));
    fireEvent.click(screen.getByRole('button', { name: 'Mettre en pause' }));

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).toBeNull(); // closed on success only
    });
    // Disarmed: --bad was only for the armed state.
    expect(screen.getByRole('button', { name: 'Pause internet' }).className).toBe('pause-button');

    const pausePost = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/screen/pause') && init?.method === 'POST',
    );
    expect(pausePost).toBeTruthy();
    expect(JSON.parse(String(pausePost![1]?.body))).toEqual({ target: 'all', minutes: 60 });

    // Engine truth: both kids blocked with the app-owned hold.
    expect(screen.getByTestId('kid-card-Alex').dataset['tone']).toBe('bad');
    expect(screen.getByTestId('kid-card-Sam').dataset['tone']).toBe('bad');
    const until = t('kid.pausedUntil', { time: formatClock('2026-07-17T21:45:00') });
    expect(screen.getByTestId('kid-card-Alex').textContent).toContain(until);
  });

  it("«Jusqu'au réveil» posts until_wake:true for a single kid", async () => {
    await renderHome();
    fireEvent.click(screen.getByRole('button', { name: 'Pause internet' }));
    fireEvent.click(screen.getByRole('radio', { name: 'Sam' }));
    fireEvent.click(screen.getByRole('radio', { name: "Jusqu'au réveil" }));
    fireEvent.click(screen.getByRole('button', { name: 'Mettre en pause' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/screen/pause') && init?.method === 'POST',
    )!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({ target: 'Sam', until_wake: true });

    expect(screen.getByTestId('kid-card-Sam').textContent).toContain("En pause jusqu'au réveil");
    expect(screen.getByTestId('kid-card-Alex').dataset['tone']).toBe('ok'); // untouched
  });
});

describe('honest errors (the honesty gate)', () => {
  it('502 on pause → revert, red ErrorBanner with the specific message, NO success UI', async () => {
    await renderHome();
    failWith = injected502();

    fireEvent.click(screen.getByRole('button', { name: 'Pause internet' }));
    fireEvent.click(screen.getByRole('radio', { name: 'Souper 1 h' }));
    fireEvent.click(screen.getByRole('button', { name: 'Mettre en pause' }));

    const banner = await screen.findByRole('alert');
    // Classified copy + the engine's own message — specific, not generic-green.
    expect(banner.textContent).toContain("Le serveur a renvoyé une erreur. Rien n'a été modifié.");
    expect(banner.textContent).toContain('injected server error (demo)');
    expect(banner.className).toBe('error-banner'); // the red surface

    // Reverted: nobody blocked, no paused copy anywhere.
    expect(screen.getByTestId('kid-card-Alex').dataset['tone']).toBe('ok');
    expect(screen.getByTestId('kid-card-Sam').dataset['tone']).toBe('warn');
    expect(screen.queryByText(/En pause/)).toBeNull();
    // Sheet stays open for retry — failure never pretends to finish.
    expect(screen.getByRole('dialog')).toBeTruthy();
  });

  it('partial failure → failures[] listed verbatim in the banner', async () => {
    await renderHome();
    failWith = injectedPartial('paused', 'all');

    fireEvent.click(screen.getByRole('button', { name: 'Pause internet' }));
    fireEvent.click(screen.getByRole('radio', { name: 'Souper 1 h' }));
    fireEvent.click(screen.getByRole('button', { name: 'Mettre en pause' }));

    const banner = await screen.findByRole('alert');
    expect(banner.textContent).toContain("Ça n'a pas fonctionné partout");
    expect(banner.textContent).toContain('Appareils en échec (1)');
    expect(banner.textContent).toContain('FA:CE:DE:CA:CA:04');
    expect(banner.textContent).toContain('bridge timeout (injected)');

    // Reverted — a 502 can NEVER leave success state on screen.
    expect(screen.getByTestId('kid-card-Alex').dataset['tone']).toBe('ok');
  });

  it('failed quick action reverts the optimistic bonus', async () => {
    await renderHome();
    failWith = injected502();

    const alexCard = screen.getByTestId('kid-card-Alex');
    fireEvent.click(
      screen.getByRole('group', { name: 'Actions rapides pour Alex' }).querySelector('button')!,
    );

    await screen.findByRole('alert');
    expect(alexCard.textContent).not.toContain('Temps bonus');
    expect(alexCard.textContent).toContain('Couvre-feu dans 1 h 15'); // back to truth
  });
});

describe('quick actions', () => {
  function quickButton(kid: string, label: string): HTMLButtonElement {
    const group = screen.getByRole('group', { name: `Actions rapides pour ${kid}` });
    const btn = Array.from(group.querySelectorAll('button')).find((b) => b.textContent === label);
    if (!btn) throw new Error(`quick action ${label} not found for ${kid}`);
    return btn;
  }

  it('+15 min posts an override and shows the bonus window', async () => {
    await renderHome();
    fireEvent.click(quickButton('Alex', '+15 min'));

    await waitFor(() => {
      expect(screen.getByTestId('kid-card-Alex').textContent).toContain(
        t('kid.bonusUntil', { time: formatClock('2026-07-17T21:00:00') }),
      );
    });
    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/screen/override') && init?.method === 'POST',
    )!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({ target: 'Alex', minutes: 15 });
  });

  it('«Dodo maintenant» pauses that kid until wake', async () => {
    await renderHome();
    fireEvent.click(quickButton('Sam', 'Dodo maintenant'));

    await waitFor(() => {
      expect(screen.getByTestId('kid-card-Sam').textContent).toContain("En pause jusqu'au réveil");
    });
    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/screen/pause') && init?.method === 'POST',
    )!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({ target: 'Sam', until_wake: true });
  });

  it('«Devoirs» starts homework and surfaces the window from the engine reply', async () => {
    await renderHome();
    fireEvent.click(quickButton('Alex', 'Devoirs'));

    await waitFor(() => {
      expect(screen.getByTestId('kid-card-Alex').textContent).toContain(
        t('kid.homeworkUntil', { time: formatClock('2026-07-17T22:45:00') }),
      );
    });
    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/screen/homework') && init?.method === 'POST',
    )!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({ target: 'Alex', action: 'start' });
  });
});

describe('language', () => {
  it('en toggle flips the pause copy', async () => {
    setLocale('en');
    await renderHome();
    expect(screen.getByRole('button', { name: 'Pause the internet' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Pause the internet' }));
    expect(screen.getByRole('radio', { name: 'Until morning' })).toBeTruthy();
  });
});
