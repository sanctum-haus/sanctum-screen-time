/*
 * Activity screen behavior tests. ../testEngine.ts answers the requests.
 *
 * Gates:
 *  - one card per kid from the /screen/status roster (nothing hardcoded)
 *  - by-group bars from /screen/limits (used/cap through Intl-style
 *    durations; capless groups read «sans limite» with no bar)
 *  - it says when limits and budget are only counted
 *  - budget view: BudgetBar when configured, honest absence otherwise
 *  - credits + earned lines
 *  - fill tone is status: warn from 80% of cap, bad when spent
 */

import { render, screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import * as api from '../api';
import { budgetLine, budgetTone } from '../components/BudgetBar';
import { BROKEN, startTestEngine } from '../testEngine';
import { groupLabel } from '../groups';
import { Activity, usageTone } from './Activity';

const engine = startTestEngine();
afterEach(() => vi.restoreAllMocks());

async function renderActivity() {
  render(<Activity />);
  await screen.findByTestId('activity-Alex');
}

const card = (kid: string) => screen.getByTestId(`activity-${kid}`);
const usage = (kid: string, group: string) => within(card(kid)).getByTestId(`usage-${group}`);

describe('usageTone / groupLabel (pure)', () => {
  it('classifies capped groups: ok / warn (≥80%) / bad (spent)', () => {
    const base = { used_minutes: 84, cap_minutes: 120, remaining_minutes: 36, session_minutes: 0 };
    expect(usageTone(base)).toBe('ok'); // 70%
    expect(usageTone({ ...base, used_minutes: 55, cap_minutes: 60, remaining_minutes: 5 })).toBe('warn');
    expect(usageTone({ ...base, used_minutes: 60, cap_minutes: 60, remaining_minutes: 0 })).toBe('bad');
    expect(usageTone({ ...base, cap_minutes: null, remaining_minutes: null })).toBe('ok');
  });

  it("translates the engine's groups and falls back to the raw key honestly", () => {
    expect(groupLabel('gaming')).toBe('Jeux');
    expect(groupLabel('video_streaming')).toBe('Vidéo');
    expect(groupLabel('social')).toBe('Réseaux sociaux');
    expect(groupLabel('educational')).toBe('Éducatif');
    expect(groupLabel('quantum_chess')).toBe('quantum_chess'); // unknown → raw
  });
});

describe('budgetTone / budgetLine (pure)', () => {
  const budget = { daily_minutes: 120, used_minutes: 84, remaining_minutes: 36, warn_at_pct: 80, armed: true };

  it('says what is left, and when it only counts', () => {
    expect(budgetTone(budget)).toBe('ok');
    expect(budgetLine(budget)).toBe('Budget : il reste 36 min');
    expect(budgetLine({ ...budget, armed: false })).toBe(
      'Budget : il reste 36 min · compté, pas appliqué',
    );
    expect(budgetTone({ ...budget, used_minutes: 96, remaining_minutes: 24 })).toBe('warn');

    const spent = { ...budget, used_minutes: 130, remaining_minutes: 0 };
    expect(budgetTone(spent)).toBe('bad');
    expect(budgetLine(spent)).toBe("Budget d'écran épuisé");
  });
});

describe('per-kid cards', () => {
  it('renders group bars with fr-CA durations', async () => {
    await renderActivity();
    expect(usage('Alex', 'video_streaming').textContent).toBe('Vidéo49 min / 1 h 30');
    expect(usage('Alex', 'video_streaming').querySelector('.usage-fill.usage-ok')).not.toBeNull();

    // Capless group: numbers only, no bar — an honest absence.
    expect(usage('Alex', 'educational').textContent).toBe('Éducatif22 min · sans limite');
    expect(usage('Alex', 'educational').querySelector('.usage-track')).toBeNull();

    // Sam's games are at 55/60 → warn fill.
    expect(usage('Sam', 'gaming').textContent).toBe('Jeux55 min / 1 h');
    expect(usage('Sam', 'gaming').querySelector('.usage-fill.usage-warn')).not.toBeNull();
  });

  it('budget view: bar for Alex, honest absence for Sam', async () => {
    await renderActivity();
    expect(card('Alex').textContent).toContain('Budget : il reste 36 min · compté, pas appliqué');
    expect(card('Sam').querySelector('.budget')).toBeNull();
    expect(card('Sam').textContent).toContain("Pas de budget d'écran pour cet enfant.");
  });

  it('credits + earned lines from /screen/limits', async () => {
    await renderActivity();
    expect(card('Alex').textContent).toContain('Crédits en banque : 15 min');
    expect(card('Alex').textContent).toContain("Gagné aujourd'hui : éducatif 10 min · marche 5 min");
  });
});

describe('limits that only count', () => {
  const COUNTED_ONLY = 'Les limites sont comptées, pas appliquées.';

  it('says it once, above the cards', async () => {
    await renderActivity();
    expect(screen.getAllByText(COUNTED_ONLY)).toHaveLength(1);
  });

  it('says nothing when the engine enforces them', async () => {
    const real = api.apiGet;
    vi.spyOn(api, 'apiGet').mockImplementation(async <T,>(path: string) => {
      const reply = await real<T>(path);
      return path.startsWith('/screen/limits') ? { ...reply, enforced: true } : reply;
    });
    await renderActivity();
    expect(screen.queryByText(COUNTED_ONLY)).toBeNull();
  });
});

describe('honest errors', () => {
  it('a failing read renders the red ErrorBanner, never a fake card', async () => {
    engine.broken = 'reads';
    render(<Activity />);
    const banner = await screen.findByRole('alert');
    expect(banner.className).toBe('error-banner');
    expect(banner.textContent).toContain(BROKEN);
    expect(screen.queryByTestId('activity-Alex')).toBeNull();
  });
});
