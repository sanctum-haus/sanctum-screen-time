/*
 * Home screen behavior tests. ../testEngine.ts answers the requests.
 *
 * Gates:
 *  - KidCard per child from the roster (nothing hardcoded)
 *  - status dot ok/warn/bad from blocked/wind-down state
 *  - budget bar only when configured, and it says when it only counts
 *  - Pause flow: armed --bad button → sheet → REQUIRED duration → engine truth
 *  - a pause can be ended, for all and for one child
 *  - a paused or blocked child gets the one button that helps
 *  - honesty: a refusal → old state + red ErrorBanner (devices named),
 *    NEVER success UI
 *  - quick actions post the right payloads
 *  - fr-CA copy by default («Pause internet», «Jusqu'au réveil»)
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { setLocale } from '../i18n';
import { BROKEN, startTestEngine } from '../testEngine';
import type { ChildStatus } from '../types';
import { kidTone, nextEventLine } from '../components/KidCard';
import { pauseRequest } from '../components/PauseSheet';
import { quickActions } from '../components/QuickActions';
import { Home, stillBlockedLine } from './Home';

const engine = startTestEngine();

async function renderHome() {
  render(<Home />);
  await screen.findByTestId('kid-card-Alex');
}

const card = (kid: string) => screen.getByTestId(`kid-card-${kid}`);
const button = (name: string) => screen.getByRole<HTMLButtonElement>('button', { name });
const pick = (name: string) => fireEvent.click(screen.getByRole('radio', { name }));

/** The buttons of one child. */
const quick = (kid: string) => within(screen.getByRole('group', { name: `Actions rapides pour ${kid}` }));
const labels = (kid: string) => quick(kid).getAllByRole('button').map((b) => b.textContent);
const tap = (kid: string, name: string) => fireEvent.click(quick(kid).getByRole('button', { name }));

function pauseForSupper(): void {
  fireEvent.click(button('Pause internet'));
  pick('Souper 1 h');
  fireEvent.click(button('Mettre en pause'));
}

function child(name: string, change: Partial<ChildStatus> = {}): ChildStatus {
  const found = engine.status().children.find((c) => c.name === name);
  if (!found) throw new Error(`no child ${name}`);
  return { ...found, ...change };
}

const PAUSED: Partial<ChildStatus> = {
  personal_blocked: true,
  hold_kind: 'pause',
  held_by: 'parent',
  held_since: '2026-07-17T20:45:00',
  hold_expires_at: '2026-07-17T21:45:00',
};
const BLOCKED: Partial<ChildStatus> = {
  ...PAUSED,
  hold_kind: 'manual',
  hold_expires_at: '2026-07-18T08:30:00',
};
const CURFEW: Partial<ChildStatus> = {
  personal_blocked: true,
  curfew_active: true,
  hold_kind: 'curfew',
  held_by: 'system',
  minutes_until_curfew: 0,
};
const BONUS: Partial<ChildStatus> = { override_until: '2026-07-17T21:15:00' };

describe('kidTone / nextEventLine (pure)', () => {
  const line = (change: Partial<ChildStatus>, homework: string | null = null) =>
    nextEventLine(child('Alex', change), homework);

  it('classifies ok / warn (wind-down) / bad (blocked)', () => {
    expect(kidTone(child('Alex'))).toBe('ok'); // 75 min out, 30 min wind-down
    expect(kidTone(child('Sam'))).toBe('warn'); // 15 min out
    expect(kidTone(child('Alex', { personal_blocked: true }))).toBe('bad');
    expect(kidTone(child('Alex', { curfew_active: true }))).toBe('bad');
    expect(kidTone(child('Alex', { wind_down_minutes: 0, minutes_until_curfew: 0 }))).toBe('ok');
  });

  it('more time opens a curfew, not a pause and not a block', () => {
    expect(kidTone(child('Alex', { ...CURFEW, ...BONUS }))).toBe('ok');
    expect(kidTone(child('Alex', { ...PAUSED, ...BONUS }))).toBe('bad');
    expect(kidTone(child('Alex', { ...BLOCKED, ...BONUS }))).toBe('bad');
  });

  it('says what comes next: what closes the child first, then homework, bonus, curfew', () => {
    expect(line({})).toBe('Couvre-feu dans 1 h 15');
    expect(line(PAUSED)).toBe("En pause jusqu'à 21 h 45");
    expect(line({ ...PAUSED, hold_expires_at: '2026-07-18T08:30:00' })).toBe(
      "En pause jusqu'au réveil, 8 h 30",
    );
    expect(line(BLOCKED)).toBe("Bloqué par un parent jusqu'à 8 h 30");
    expect(line(CURFEW)).toBe('Couvre-feu, de retour à 8 h 30');
    expect(line({ personal_blocked: true })).toBe('Bloqué');
    expect(line({ ...PAUSED, ...BONUS }, '2026-07-17T22:45:00')).toBe("En pause jusqu'à 21 h 45");

    expect(line(BONUS, '2026-07-17T22:45:00')).toBe("Devoirs jusqu'à 22 h 45");
    expect(line(BONUS)).toBe("Temps bonus jusqu'à 21 h 15");
    expect(nextEventLine(child('Sam'), null)).toBe('Ralenti avant le dodo, couvre-feu à 21 h 00');
    expect(line({ minutes_until_curfew: 0 })).toBe('Couvre-feu à 22 h 00');
    expect(line({ curfew: null, minutes_until_curfew: 0 })).toBe("Pas de couvre-feu aujourd'hui");
  });
});

describe('quickActions (pure)', () => {
  it.each([
    ['open', {}, ['plus15', 'plus30', 'homework', 'bedtime']],
    ['in a curfew', CURFEW, ['plus15', 'plus30', 'homework', 'bedtime']],
    ['paused', PAUSED, ['resume', 'homework']],
    ['blocked', BLOCKED, ['unblock', 'homework']],
    ['still closed after a missed release', { personal_blocked: true }, ['unblock', 'homework']],
  ])('a child who is %s', (_when, change, expected) => {
    expect(quickActions(child('Alex', change), false)).toEqual(expected);
  });
});

describe('pauseRequest (pure)', () => {
  it('always has an end, within the limits of the engine', () => {
    expect(pauseRequest('kids', null, '')).toBeNull();
    expect(pauseRequest('kids', 'dinner', '')).toEqual({ who: 'kids', duration_minutes: 60 });
    expect(pauseRequest(['Sam'], 'until_wake', '')).toEqual({ who: ['Sam'], until: 'wake' });
    expect(pauseRequest('kids', 'custom', '1440')).toEqual({ who: 'kids', duration_minutes: 1440 });
    for (const minutes of ['', '0', '1441', '7.5', 'x']) {
      expect(pauseRequest('kids', 'custom', minutes)).toBeNull();
    }
  });
});

describe('rendering from the roster', () => {
  it('renders a KidCard per child with status dots and fr-CA copy', async () => {
    await renderHome();
    expect(card('Alex').dataset['tone']).toBe('ok');
    expect(card('Sam').dataset['tone']).toBe('warn');
    // THE pause button, fr default («Pause internet»), not armed yet.
    expect(button('Pause internet').className).toBe('pause-button');
    expect(screen.queryByRole('button', { name: 'Reprendre internet' })).toBeNull();
  });

  it('shows the budget only for the child who has one, and that it only counts', async () => {
    await renderHome();
    expect(card('Sam').querySelector('.budget')).toBeNull();
    expect(card('Alex').textContent).toContain("Il reste 36 min aujourd'hui · compté, pas appliqué");
  });
});

describe('pause flow', () => {
  it('arms the button (--bad class) while the sheet is open and requires a duration', async () => {
    await renderHome();
    fireEvent.click(button('Pause internet'));
    expect(button('Pause internet').className).toBe('pause-button pause-armed');

    const dialog = screen.getByRole('dialog', { name: 'Pause internet' });
    expect(dialog.textContent).toContain(
      "Les écrans et les appareils partagés s'arrêtent aussi, pour tout le monde.",
    );
    // Who: «Tous les enfants» preselected + one option per roster kid.
    expect(screen.getByRole('radio', { name: 'Tous les enfants', checked: true })).toBeTruthy();
    expect(screen.getByRole('radio', { name: 'Alex', checked: false })).toBeTruthy();
    expect(screen.getByRole('radio', { name: 'Sam', checked: false })).toBeTruthy();

    expect(button('Mettre en pause').disabled).toBe(true);
    pick('Souper 1 h');
    expect(button('Mettre en pause').disabled).toBe(false);
    pick('Personnalisé');
    expect(button('Mettre en pause').disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Durée (1 à 1440 minutes)'), { target: { value: '45' } });
    expect(button('Mettre en pause').disabled).toBe(false);
  });

  it('pauses all children, and says what else stopped', async () => {
    await renderHome();
    pauseForSupper();
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull()); // closed on success only

    expect(engine.actions).toEqual([
      ['POST', '/screen/pause', { who: 'kids', duration_minutes: 60 }],
    ]);
    expect(button('Pause internet').className).toBe('pause-button'); // disarmed
    for (const kid of ['Alex', 'Sam']) {
      expect(card(kid).dataset['tone']).toBe('bad');
      expect(card(kid).textContent).toContain("En pause jusqu'à 21 h 45");
    }
    expect(screen.getByRole('status').textContent).toBe(
      'En pause aussi, pour tout le monde : Télé du salon, Console du sous-sol, Ordi de la famille.',
    );
  });

  it("«Jusqu'au réveil» for one child ends at that child's own hour", async () => {
    await renderHome();
    fireEvent.click(button('Pause internet'));
    pick('Sam');
    pick("Jusqu'au réveil");
    fireEvent.click(button('Mettre en pause'));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    expect(engine.actions).toEqual([['POST', '/screen/pause', { who: ['Sam'], until: 'wake' }]]);
    expect(card('Sam').textContent).toContain("En pause jusqu'au réveil, 7 h 00");
    expect(card('Alex').dataset['tone']).toBe('ok'); // untouched
  });
});

describe('the end of a pause', () => {
  it('«Reprendre internet» ends it for all, and names what stays closed', async () => {
    await renderHome();
    pauseForSupper();
    fireEvent.click(await screen.findByRole('button', { name: 'Reprendre internet' }));

    // Another hold still closes the console: a parent blocked it before.
    await screen.findByText('Encore bloqué : Console du sous-sol (bloqué par un parent).');
    expect(engine.actions.at(-1)).toEqual(['POST', '/screen/resume', { who: 'kids' }]);
    expect(card('Alex').dataset['tone']).toBe('ok');
    expect(card('Sam').dataset['tone']).toBe('warn');
    expect(screen.queryByRole('button', { name: 'Reprendre internet' })).toBeNull();
  });

  it('«Reprendre» on a card ends the pause of that child', async () => {
    await renderHome();
    pauseForSupper();
    await waitFor(() => expect(labels('Sam')).toEqual(['Reprendre', 'Devoirs']));
    tap('Sam', 'Reprendre');

    await waitFor(() => expect(labels('Sam')).toContain('+15 min'));
    expect(engine.actions.at(-1)).toEqual(['POST', '/screen/resume', { who: ['Sam'] }]);
    expect(card('Alex').dataset['tone']).toBe('bad'); // still paused
    expect(button('Reprendre internet')).toBeTruthy();
  });

  it('the line about the last action goes with the next one', async () => {
    await renderHome();
    pauseForSupper();
    await waitFor(() => expect(screen.getByRole('status').textContent).not.toBe(''));
    tap('Alex', 'Devoirs');
    await waitFor(() => expect(screen.getByRole('status').textContent).toBe(''));
  });

  it('stillBlockedLine: the reasons of the engine, and a new one in its own words', () => {
    const rows = [
      { target: 'tv', reason: 'curfew' },
      { target: 'console', reason: 'manual hold' },
      { target: 'x', reason: 'new reason' },
    ];
    expect(stillBlockedLine(rows, new Map([['tv', 'Télé']]))).toBe(
      'Encore bloqué : Télé (couvre-feu), console (bloqué par un parent), x (new reason).',
    );
  });
});

describe('honest errors (the honesty gate)', () => {
  it('502 on pause → the old state, the reason in the sheet, NO success UI', async () => {
    await renderHome();
    engine.broken = 'actions';
    pauseForSupper();

    const banner = await screen.findByRole('alert'); // one, and not a second one behind the sheet
    expect(banner.textContent).toContain('Le serveur a renvoyé une erreur.');
    expect(banner.textContent).toContain(BROKEN);
    expect(screen.getByRole('dialog').contains(banner)).toBe(true); // stays open for a new try

    await waitFor(() => expect(card('Alex').dataset['tone']).toBe('ok'));
    expect(screen.queryByText(/En pause/)).toBeNull();

    // It stays on the screen after the sheet, until the parent closes it.
    fireEvent.click(button('Annuler'));
    expect(screen.getByRole('alert').textContent).toContain(BROKEN);
    fireEvent.click(button('Fermer'));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('one deaf TV → its name in the banner, and the others are really paused', async () => {
    await renderHome();
    engine.state.refuses = new Set(['02:00:00:00:00:03']);
    pauseForSupper();

    const banner = await screen.findByRole('alert');
    expect(banner.textContent).toContain("Ça n'a pas fonctionné partout.");
    expect(banner.textContent).toContain("Appareils qui n'ont pas obéi : 1");
    expect(banner.textContent).toContain('Télé du salon · 02:00:00:00:00:03 · block_failed');
    expect(screen.getByRole('dialog')).toBeTruthy();
    await waitFor(() => expect(card('Alex').textContent).toContain("En pause jusqu'à 21 h 45"));

    // The TV obeys the next tap.
    engine.state.refuses = new Set();
    fireEvent.click(button('Mettre en pause'));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('a refused quick action gives the old state back', async () => {
    await renderHome();
    engine.broken = 'actions';
    tap('Alex', '+15 min');
    await screen.findByRole('alert');
    expect(card('Alex').textContent).toContain('Couvre-feu dans 1 h 15');
    expect(card('Alex').textContent).not.toContain('Temps bonus');
  });

  it('no answer at the start → the banner and no card, and a new try helps', async () => {
    engine.broken = 'reads';
    render(<Home />);
    expect((await screen.findByRole('alert')).textContent).toContain(BROKEN);
    expect(screen.queryByTestId('kid-card-Alex')).toBeNull();

    engine.broken = null;
    fireEvent.click(button('Réessayer'));
    await screen.findByTestId('kid-card-Alex');
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('quick actions', () => {
  it.each([
    ['+15 min', 15, "Temps bonus jusqu'à 21 h 00"],
    ['+30 min', 30, "Temps bonus jusqu'à 21 h 15"],
  ])('%s gives more time', async (name, minutes, expected) => {
    await renderHome();
    tap('Alex', name);
    await waitFor(() => expect(card('Alex').textContent).toContain(expected));
    expect(engine.actions).toEqual([['POST', '/screen/override', { target: 'Alex', minutes }]]);
  });

  it('«Dodo maintenant» pauses that child until morning, and says what else stopped', async () => {
    await renderHome();
    tap('Sam', 'Dodo maintenant');
    await screen.findByText(/En pause aussi, pour tout le monde : Télé du salon/);
    expect(engine.actions).toEqual([['POST', '/screen/pause', { who: ['Sam'], until: 'wake' }]]);
    expect(card('Sam').textContent).toContain("En pause jusqu'au réveil, 7 h 00");
  });

  it('«Débloquer» opens a child that a parent blocked', async () => {
    await fetch('/screen/block', { method: 'POST', body: '{"target": "Sam"}' });
    engine.actions = [];
    await renderHome();
    expect(card('Sam').textContent).toContain("Bloqué par un parent jusqu'à 7 h 00");
    tap('Sam', 'Débloquer');
    await waitFor(() => expect(card('Sam').dataset['tone']).toBe('warn'));
    expect(engine.actions).toEqual([['POST', '/screen/unblock', { target: 'Sam' }]]);
  });

  it('«Devoirs» starts homework, and the same button ends it', async () => {
    await renderHome();
    tap('Alex', 'Devoirs');
    await waitFor(() => expect(card('Alex').textContent).toContain("Devoirs jusqu'à 22 h 45"));
    await waitFor(() => expect(quick('Alex').getByRole<HTMLButtonElement>('button', { name: 'Fin des devoirs' }).disabled).toBe(false));
    tap('Alex', 'Fin des devoirs');
    await waitFor(() => expect(card('Alex').textContent).toContain('Couvre-feu dans 1 h 15'));
    expect(engine.actions).toEqual([
      ['POST', '/screen/homework', { target: 'Alex', action: 'start' }],
      ['POST', '/screen/homework', { target: 'Alex', action: 'stop' }],
    ]);
  });

  it('homework that another phone started shows here too', async () => {
    await fetch('/screen/homework', {
      method: 'POST',
      body: '{"target": "Alex", "action": "start"}',
    });
    await renderHome();
    expect(card('Alex').textContent).toContain("Devoirs jusqu'à 22 h 45");
    expect(labels('Alex')).toContain('Fin des devoirs');
  });
});

describe('language', () => {
  it('en toggle flips the pause copy', async () => {
    setLocale('en');
    await renderHome();
    fireEvent.click(button('Pause the internet'));
    expect(screen.getByRole('radio', { name: 'Until morning' })).toBeTruthy();
  });
});
