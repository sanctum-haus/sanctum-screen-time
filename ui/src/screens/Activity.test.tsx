/*
 * Activity screen behavior tests (Task 4 gate).
 *
 * Gates:
 *  - one card per kid from the /screen/status roster (nothing hardcoded)
 *  - by-group bars from /screen/limits (used/cap through Intl-style
 *    durations; capless groups read «sans limite» with no bar)
 *  - budget view: BudgetBar when configured, honest absence otherwise
 *  - credits + earned lines
 *  - fill tone is status: warn from 80% of cap, bad when spent
 */

import { cleanup, render, screen, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  buildStatus,
  getLimits,
  injected502,
  makeDemoState,
  type DemoState,
  type Reply,
} from '../../demo/fixtures';
import { setLocale } from '../i18n';
import { Activity, groupLabel, usageTone } from './Activity';

const NOW = new Date('2026-07-17T20:45:00');

let state: DemoState;
let failReads = false;
const fetchMock = vi.fn<typeof fetch>();

function json(reply: Reply): Response {
  return new Response(JSON.stringify(reply.body), {
    status: reply.http,
    headers: { 'Content-Type': 'application/json' },
  });
}

function installRoutes(): void {
  fetchMock.mockImplementation(async (input) => {
    const url = new URL(String(input), 'http://test.local');
    if (failReads) return json(injected502());
    if (url.pathname === '/screen/status') {
      return json({ http: 200, body: buildStatus(state, NOW) });
    }
    if (url.pathname === '/screen/limits') {
      return json(getLimits(state, url.searchParams.get('member')));
    }
    return json({ http: 404, body: { error: `not found: ${url.pathname}` } });
  });
}

beforeEach(() => {
  setLocale('fr-CA');
  state = makeDemoState(NOW);
  failReads = false;
  vi.stubGlobal('fetch', fetchMock);
  fetchMock.mockReset();
  installRoutes();
  window.localStorage.clear();
});

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

async function renderActivity() {
  render(<Activity />);
  await screen.findByTestId('activity-Alex');
  await screen.findByTestId('activity-Sam');
}

describe('usageTone / groupLabel (pure)', () => {
  it('classifies capped groups: ok / warn (≥80%) / bad (spent)', () => {
    const base = { used_minutes: 84, cap_minutes: 120, remaining_minutes: 36, session_minutes: 0 };
    expect(usageTone(base)).toBe('ok'); // 70%
    expect(usageTone({ ...base, used_minutes: 55, cap_minutes: 60, remaining_minutes: 5 })).toBe(
      'warn',
    ); // 91.7%
    expect(usageTone({ ...base, used_minutes: 60, cap_minutes: 60, remaining_minutes: 0 })).toBe(
      'bad',
    );
    expect(usageTone({ ...base, cap_minutes: null, remaining_minutes: null })).toBe('ok');
  });

  it('translates known groups and falls back to the raw key honestly', () => {
    expect(groupLabel('entertainment')).toBe('Divertissement');
    expect(groupLabel('games')).toBe('Jeux');
    expect(groupLabel('educational')).toBe('Éducatif');
    expect(groupLabel('quantum_chess')).toBe('quantum_chess'); // unknown → raw
  });
});

describe('per-kid cards', () => {
  it('renders group bars with fr-CA durations', async () => {
    await renderActivity();
    const alex = screen.getByTestId('activity-Alex');
    const entertainment = within(alex).getByTestId('usage-entertainment');
    expect(entertainment.textContent).toContain('Divertissement');
    expect(entertainment.textContent).toContain('1 h 24 / 2 h'); // 84 / 120 min
    expect(entertainment.querySelector('.usage-fill.usage-ok')).not.toBeNull();

    // Capless group: numbers only, no bar — an honest absence.
    const educational = within(alex).getByTestId('usage-educational');
    expect(educational.textContent).toContain('22 min · sans limite');
    expect(educational.querySelector('.usage-track')).toBeNull();

    // Sam's games are at 55/60 → warn fill.
    const samGames = within(screen.getByTestId('activity-Sam')).getByTestId('usage-games');
    expect(samGames.textContent).toContain('55 min / 1 h');
    expect(samGames.querySelector('.usage-fill.usage-warn')).not.toBeNull();
  });

  it('budget view: bar for Alex, honest absence for Sam', async () => {
    await renderActivity();
    const alex = screen.getByTestId('activity-Alex');
    expect(alex.querySelector('.budget')).not.toBeNull();
    expect(alex.textContent).toContain("Il reste 36 min aujourd'hui");

    const sam = screen.getByTestId('activity-Sam');
    expect(sam.querySelector('.budget')).toBeNull();
    expect(sam.textContent).toContain('Pas de budget configuré — le temps est suivi, pas limité.');
  });

  it('credits + earned lines from /screen/limits', async () => {
    await renderActivity();
    const alex = screen.getByTestId('activity-Alex');
    expect(alex.textContent).toContain('Crédits en banque — 15 min');
    expect(alex.textContent).toContain("Gagné aujourd'hui — éducatif 10 min · marche 5 min");
  });
});

describe('honest errors', () => {
  it('a failing read renders the red ErrorBanner, never a fake card', async () => {
    failReads = true;
    render(<Activity />);
    const banner = await screen.findByRole('alert');
    expect(banner.className).toBe('error-banner');
    expect(banner.textContent).toContain('injected server error (demo)');
    expect(screen.queryByTestId('activity-Alex')).toBeNull();
  });
});
