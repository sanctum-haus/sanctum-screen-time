/*
 * Home screen behavior tests. ../testEngine.ts answers the requests.
 *
 * Gates:
 *  - KidCard per child from the roster (nothing hardcoded)
 *  - the card says «Bloqué» only when the devices are closed
 *  - budget bar only when configured, and it says when it only counts
 *  - more time adds to the evening, and never takes some away
 *  - Pause flow: armed --bad button → sheet → REQUIRED duration → engine truth
 *  - a pause can be ended, for all and for one child
 *  - a paused or blocked child gets the one button that helps
 *  - honesty: a refusal → old state + red ErrorBanner (devices named),
 *    NEVER success UI
 *  - quick actions post the right payloads
 *  - fr-CA copy by default («Pause internet», «Jusqu'au réveil»)
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { makeDemoState } from '../../demo/engine';
import { setLocale } from '../i18n';
import { BROKEN, startTestEngine, withAnswer, XBOX_SILENT } from '../testEngine';
import type { ChildStatus } from '../types';
import { KidCard, kidTone, limitsLine, nextEventLine } from '../components/KidCard';
import { pauseRequest } from '../components/PauseSheet';
import { quickActions } from '../components/QuickActions';
import { targetNames } from '../names';
import { Home, noticeLine, pauseRuns, stillBlockedLine } from './Home';

const engine = startTestEngine();

async function renderHome() {
  render(<Home />);
  await screen.findByTestId('kid-card-Alex');
}

const card = (kid: string) => screen.getByTestId(`kid-card-${kid}`);
const button = (name: string) => screen.getByRole<HTMLButtonElement>('button', { name });
const pick = (name: string) => fireEvent.click(screen.getByRole('radio', { name }));

/** The line under the pause button. */
const notice = () => screen.getByRole('status').textContent;

/** The app comes back to the front, and looks at the engine again. */
const lookAgain = () => fireEvent(document, new Event('visibilitychange'));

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

/** The engine's clock in the invented evening. Alex: curfew 22:00, open again 8:30. */
const NOW = new Date('2026-07-17T20:45:00');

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
/** The curfew has begun, and a device did not obey. */
const NOT_OBEYED: Partial<ChildStatus> = { curfew_active: true, minutes_until_curfew: 0 };
const BONUS: Partial<ChildStatus> = { override_until: '2026-07-17T22:15:00' };
const SPENT: Partial<ChildStatus> = { limits_closed: ['gaming', 'video_streaming'] };

describe('the card of a child (pure)', () => {
  const line = (change: Partial<ChildStatus>, homework: string | null = null) =>
    nextEventLine(child('Alex', change), homework, NOW);
  const tone = (change: Partial<ChildStatus>) => kidTone(child('Alex', change), NOW);

  it('classifies ok / warn (bedtime soon) / bad (closed)', () => {
    expect(tone({})).toBe('ok'); // 75 min out, 30 min wind-down
    expect(kidTone(child('Sam'), NOW)).toBe('warn'); // 15 min out
    expect(tone({ personal_blocked: true })).toBe('bad');
    expect(tone({ wind_down_minutes: 0, minutes_until_curfew: 0 })).toBe('ok');
  });

  it('more time opens a curfew, not a pause and not a block', () => {
    expect(tone({ ...NOT_OBEYED, ...BONUS })).toBe('ok');
    expect(tone({ ...PAUSED, ...BONUS })).toBe('bad');
    expect(tone({ ...BLOCKED, ...BONUS })).toBe('bad');
  });

  it('more time that did not reach the devices yet says so', () => {
    const closed = { ...CURFEW, ...BONUS };
    const words = "Temps bonus jusqu'à 22 h 15, mais ses appareils sont encore bloqués";
    expect(tone(closed)).toBe('warn');
    expect(line(closed)).toBe(words);
    expect(line(closed, '2026-07-17T22:45:00')).toBe(words); // homework does not hide it
  });

  it('more time until after the wake: nothing closes at its end', () => {
    expect(line({ ...NOT_OBEYED, override_until: '2026-07-18T08:45:00' })).toBe(
      "Temps bonus jusqu'au réveil, 8 h 30",
    );
  });

  it('a curfew that the devices do not obey is no block', () => {
    const open = 'Couvre-feu, mais ses appareils ne sont pas bloqués';
    expect(tone(NOT_OBEYED)).toBe('warn');
    expect(line(NOT_OBEYED)).toBe(open);
    expect(line(NOT_OBEYED, '2026-07-17T22:45:00')).toBe(open); // homework does not hide it
  });

  it('more time that ends before the curfew changes nothing, so the card does not name it', () => {
    expect(line({ override_until: '2026-07-17T21:00:00' })).toBe('Couvre-feu dans 1 h 15');
    // The engine's end can be a part of a second after the curfew.
    expect(line({ override_until: '2026-07-17T22:00:00.250000' })).toBe('Couvre-feu dans 1 h 15');
    expect(line({ ...BONUS, curfew: null, minutes_until_curfew: 0 })).toBe(
      "Pas de couvre-feu aujourd'hui",
    );
  });

  it('names the curfew that follows a pause or a block, and the day of a late end', () => {
    const tonight = { then_curfew_until: '2026-07-18T08:30:00' };
    expect(line({ ...PAUSED, ...tonight })).toBe("En pause, puis couvre-feu jusqu'à 8 h 30");
    expect(line({ ...BLOCKED, ...tonight })).toBe(
      "Bloqué par un parent, puis couvre-feu jusqu'à 8 h 30",
    );
    const tomorrow = { hold_expires_at: '2026-07-18T20:45:00' };
    expect(line({ ...PAUSED, ...tomorrow })).toBe("En pause jusqu'à demain 20 h 45");
    expect(line({ ...PAUSED, ...tomorrow, then_curfew_until: '2026-07-19T08:30:00' })).toBe(
      "En pause, puis couvre-feu jusqu'à dim. 19 juill. 8 h 30",
    );
  });

  it.each([
    ['at rest', {}, 'Actif', '1 h 15'],
    ['with more time', BONUS, 'Actif', '1 h 30'],
    ['shortly before the curfew', { curfew: '21:00', minutes_until_curfew: 15 }, 'Bientôt le dodo', '15 min'],
    [
      'shortly before the end of more time',
      { ...NOT_OBEYED, override_until: '2026-07-17T21:00:00' },
      'Bientôt le dodo',
      '15 min',
    ],
    ['with more time until after the wake', { ...NOT_OBEYED, override_until: '2026-07-18T08:45:00' }, 'Actif', undefined],
    ['with more time that did not reach the devices', { ...CURFEW, ...BONUS }, 'Bloqué', undefined],
    ['in a pause', PAUSED, 'Bloqué', undefined],
    ['in the curfew', CURFEW, 'Bloqué', undefined],
    ['in a curfew that is not obeyed', NOT_OBEYED, 'Encore ouvert', undefined],
    ['without a curfew', { curfew: null, minutes_until_curfew: 0 }, 'Actif', undefined],
  ])('the headline %s', (_when, change, word, left) => {
    render(
      <KidCard
        child={child('Alex', change)}
        now={NOW}
        homeworkUntil={null}
        busyAction={null}
        disabled={false}
        onQuickAction={() => {}}
      />,
    );
    expect(card('Alex').querySelector('.kid-state')?.textContent).toBe(word);
    expect(card('Alex').querySelector('.kid-remaining')?.textContent).toBe(left);
  });

  it('says what comes next: what closes the child first, then homework, bonus, curfew', () => {
    expect(line({})).toBe('Couvre-feu dans 1 h 15');
    expect(line(PAUSED)).toBe("En pause jusqu'à 21 h 45");
    expect(line({ ...PAUSED, hold_expires_at: '2026-07-18T08:30:00' })).toBe(
      "En pause jusqu'au réveil, 8 h 30",
    );
    expect(line(BLOCKED)).toBe("Bloqué par un parent jusqu'à demain 8 h 30");
    expect(line(CURFEW)).toBe('Couvre-feu, de retour à 8 h 30');
    expect(line({ personal_blocked: true })).toBe('Bloqué');
    expect(line({ ...PAUSED, ...BONUS }, '2026-07-17T22:45:00')).toBe("En pause jusqu'à 21 h 45");

    expect(line(BONUS, '2026-07-17T22:45:00')).toBe("Devoirs jusqu'à 22 h 45");
    expect(line(BONUS)).toBe("Temps bonus jusqu'à 22 h 15");
    expect(nextEventLine(child('Sam'), null, NOW)).toBe('Couvre-feu à 21 h 00');
    expect(line({ minutes_until_curfew: 0 })).toBe('Couvre-feu à 22 h 00');
    expect(line({ curfew: null, minutes_until_curfew: 0 })).toBe("Pas de couvre-feu aujourd'hui");
  });

  it('says what a spent limit closes, while the rest is open', () => {
    const limits = (change: Partial<ChildStatus>) => limitsLine(child('Alex', change));
    expect(limits({})).toBeNull();
    expect(limits(SPENT)).toBe('Bloqué par une limite : Jeux, Vidéo');
    expect(limits({ ...SPENT, ...PAUSED })).toBeNull(); // everything is closed
    expect(tone(SPENT)).toBe('ok');
    expect(line(SPENT)).toBe('Couvre-feu dans 1 h 15');
  });
});

it('an engine that is older than the app does not know what a limit closes', () => {
  const { limits_closed, ...older } = child('Alex', { minutes_until_curfew: 91 });
  expect(limits_closed).toEqual([]);
  expect(limitsLine(older)).toBeNull();
  expect(quickActions(older, false)).toEqual(['homework', 'bedtime']);
});

describe('quickActions (pure)', () => {
  it.each([
    ['near the curfew', { minutes_until_curfew: 90 }, ['plus15', 'plus30', 'homework', 'bedtime']],
    ['in a curfew', CURFEW, ['plus15', 'plus30', 'homework', 'bedtime']],
    ['far from the curfew', { minutes_until_curfew: 91 }, ['homework', 'bedtime']],
    ['without a curfew', { curfew: null, minutes_until_curfew: 0 }, ['homework', 'bedtime']],
    ['paused', PAUSED, ['resume', 'homework']],
    ['blocked', BLOCKED, ['unblock', 'homework']],
    ['still closed after a missed release', { personal_blocked: true }, ['unblock', 'homework']],
    ['at the end of a limit', { ...SPENT, minutes_until_curfew: 91 }, ['unblock', 'homework', 'bedtime']],
    ['at the end of a limit, near the curfew', SPENT, ['unblock', 'plus15', 'plus30', 'homework', 'bedtime']],
    ['at the end of a limit, in a curfew', { ...SPENT, ...CURFEW }, ['plus15', 'plus30', 'homework', 'bedtime']],
    [
      'at the end of a limit, with more time in a curfew',
      { ...SPENT, ...CURFEW, ...BONUS, personal_blocked: false },
      ['unblock', 'plus15', 'plus30', 'homework', 'bedtime'],
    ],
    [
      'at the end of a limit, with more time that the devices did not obey yet',
      { ...SPENT, ...CURFEW, ...BONUS },
      ['plus15', 'plus30', 'homework', 'bedtime'],
    ],
    [
      'at the end of a limit, in a curfew that the devices missed',
      { ...SPENT, ...CURFEW, personal_blocked: false },
      ['plus15', 'plus30', 'homework', 'bedtime'],
    ],
    ['at the end of a limit, paused', { ...SPENT, ...PAUSED }, ['resume', 'homework']],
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
    expect(card('Alex').textContent).toContain('Budget : il reste 36 min · compté, pas appliqué');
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
    for (const [kid, line] of [
      ['Alex', "En pause jusqu'à 21 h 45"],
      ['Sam', "En pause, puis couvre-feu jusqu'à 7 h 00"], // Sam's curfew begins at 21:00
    ] as const) {
      expect(card(kid).dataset['tone']).toBe('bad');
      expect(card(kid).textContent).toContain(line);
    }
    // Not the console: a parent had blocked it before.
    expect(notice()).toBe('En pause aussi, pour tout le monde : Télé du salon, Ordi de la famille.');
  });

  it('one tap at a time: no button works before the engine has answered', async () => {
    await renderHome();
    let answers = () => {};
    engine.gate = new Promise((resolve) => {
      answers = resolve;
    });
    tap('Sam', 'Dodo maintenant');
    // A sheet that opens now would close with the answer for Sam.
    expect(button('Pause internet').disabled).toBe(true);
    for (const b of quick('Alex').getAllByRole<HTMLButtonElement>('button')) {
      expect(b.disabled).toBe(true);
    }
    answers();
    await waitFor(() => expect(button('Pause internet').disabled).toBe(false));
    expect(engine.actions).toHaveLength(1);
  });

  it('the buttons for the whole home wait for the engine too', async () => {
    await renderHome();
    engine.gate = new Promise(() => {});
    pauseForSupper();
    expect(button('Mettre en pause').disabled).toBe(true);
    expect(button('Reprendre internet').disabled).toBe(true);
  });

  it('says it when a chosen child has no device to pause', async () => {
    await renderHome();
    const recorded = globalThis.fetch;
    vi.stubGlobal('fetch', (path: string, init?: RequestInit) =>
      path === '/screen/pause'
        ? Promise.resolve(
            new Response(
              JSON.stringify({ status: 'paused', paused: ['shared'], failures: [], expires_at: null }),
            ),
          )
        : recorded(path, init),
    );
    tap('Sam', 'Dodo maintenant');
    await waitFor(() => expect(notice()).toBe("Sam n'a aucun appareil à mettre en pause."));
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

  it('«Reprendre» on a card ends the pause of that child, and says what else opened', async () => {
    await renderHome();
    pauseForSupper();
    await waitFor(() => expect(labels('Sam')).toEqual(['Reprendre', 'Devoirs']));
    tap('Sam', 'Reprendre');

    await waitFor(() => expect(labels('Sam')).toContain('+15 min'));
    expect(engine.actions.at(-1)).toEqual(['POST', '/screen/resume', { who: ['Sam'] }]);
    expect(card('Alex').dataset['tone']).toBe('bad'); // still paused
    expect(button('Reprendre internet')).toBeTruthy();
    expect(notice()).toBe(
      'Ouvert aussi, pour tout le monde : Télé du salon, Ordi de la famille. ' +
        'Encore bloqué : Console du sous-sol (bloqué par un parent).',
    );
  });

  it('pauseRuns: also when only a screen or the shared devices are paused', () => {
    const { children, screens, shared_devices: shared, ...rest } = engine.status();
    const paused = { hold_kind: 'pause' };
    const home = { ...rest, children, screens, shared_devices: shared };
    expect(pauseRuns(home)).toBe(false);
    expect(pauseRuns({ ...home, screens: screens.map((row, i) => (i === 0 ? { ...row, ...paused } : row)) })).toBe(true);
    expect(pauseRuns({ ...home, shared_devices: shared.map((row) => ({ ...row, ...paused })) })).toBe(true);
  });

  describe('the line about the last action', () => {
    afterEach(() => vi.useRealTimers());

    async function pausedForSupper(): Promise<void> {
      await renderHome();
      pauseForSupper();
      await waitFor(() => expect(notice()).not.toBe(''));
    }

    it('goes with the next action', async () => {
      await pausedForSupper();
      tap('Alex', 'Devoirs');
      await waitFor(() => expect(notice()).toBe(''));
    });

    it('goes when the pause is over', async () => {
      await pausedForSupper();
      engine.state = makeDemoState(); // the engine ended the pause
      lookAgain();
      await waitFor(() => expect(card('Alex').dataset['tone']).toBe('ok'));
      expect(notice()).toBe('');
    });

    it('goes after 10 minutes', async () => {
      await pausedForSupper();
      vi.setSystemTime(Date.now() + 9 * 60_000);
      lookAgain();
      await waitFor(() => expect(button('Pause internet').disabled).toBe(false));
      expect(notice()).not.toBe('');
      vi.setSystemTime(Date.now() + 60_000);
      lookAgain();
      await waitFor(() => expect(notice()).toBe(''));
    });
  });

  it('noticeLine names only what is true now', () => {
    const status = engine.status(); // the console is blocked, all else is open
    const line = (answered: Parameters<typeof noticeLine>[0]) =>
      noticeLine(answered, status, targetNames(status));
    expect(line({ paused: ['salon_tv', 'console', 'shared', 'Alex'], without: [] })).toBe('');
    expect(line({ resumed: ['salon_tv', 'console'], still: [] })).toBe(
      'Ouvert aussi, pour tout le monde : Télé du salon.',
    );
    const still = [
      { target: 'Sam', reason: 'curfew' },
      { target: 'console', reason: 'manual hold' },
      { target: 'shared', reason: 'curfew' },
    ];
    expect(line({ resumed: [], still })).toBe(
      'Encore bloqué : Console du sous-sol (bloqué par un parent).',
    );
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

  it("a console's maker that did not answer → its name, and the pause is there", async () => {
    await renderHome();
    withAnswer('/screen/pause', () => ({ consoles: [XBOX_SILENT] }));
    pauseForSupper();
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(screen.getByRole('alert').textContent).toContain('Xbox · read_failed');
    expect(card('Alex').textContent).toContain("En pause jusqu'à 21 h 45");
    expect(notice()).toContain('En pause aussi, pour tout le monde : Télé du salon');
  });

  it('a refused quick action gives the old state back', async () => {
    await renderHome();
    engine.broken = 'actions';
    tap('Alex', '+15 min');
    await screen.findByRole('alert');
    expect(card('Alex').textContent).toContain('Couvre-feu dans 1 h 15');
    expect(card('Alex').textContent).not.toContain('Temps bonus');

    // A new sheet starts without the old refusal.
    await waitFor(() => expect(button('Pause internet').disabled).toBe(false));
    fireEvent.click(button('Pause internet'));
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('a look that fails while a sheet is open → the banner in the sheet', async () => {
    await renderHome();
    fireEvent.click(button('Pause internet'));
    engine.broken = 'reads';
    lookAgain();
    const banner = await screen.findByRole('alert');
    expect(screen.getByRole('dialog').contains(banner)).toBe(true);
    engine.broken = null;
    lookAgain();
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  });

  it.each([
    ['old_key', "Accès refusé. Ouvre l'application avec un nouveau code"],
    ['old_key_too_often', "Accès refusé. Ouvre l'application avec un nouveau code"],
  ] as const)('an old key (%s) asks for a new code', async (refusal, words) => {
    engine.refusal = refusal;
    render(<Home />);
    expect((await screen.findByRole('alert')).textContent).toContain(words);
  });

  it('no network → it says so', async () => {
    vi.stubGlobal('fetch', () => Promise.reject(new TypeError('Failed to fetch')));
    render(<Home />);
    expect((await screen.findByRole('alert')).textContent).toContain('Impossible de joindre le serveur.');
  });

  it('a later look that fails → the banner above the last truth', async () => {
    await renderHome();
    engine.broken = 'reads';
    lookAgain();
    expect((await screen.findByRole('alert')).textContent).toContain(BROKEN);
    expect(card('Alex').textContent).toContain('Couvre-feu dans 1 h 15');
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
  it('«+30 min» moves the curfew of tonight, and «+15 min» adds to it', async () => {
    await renderHome();
    tap('Alex', '+30 min');
    await waitFor(() => expect(card('Alex').textContent).toContain("Temps bonus jusqu'à 22 h 30"));
    await waitFor(() => expect(button('Pause internet').disabled).toBe(false));
    tap('Alex', '+15 min');
    await waitFor(() => expect(card('Alex').textContent).toContain("Temps bonus jusqu'à 22 h 45"));
    expect(engine.actions).toEqual([
      ['POST', '/screen/override', { target: 'Alex', until: '2026-07-17T22:30:00' }],
      ['POST', '/screen/override', { target: 'Alex', until: '2026-07-17T22:45:00' }],
    ]);
  });

  it('in a curfew more time starts now', async () => {
    engine.state.schedules['Sam'] = { weekday: { curfew: '20:00', wake: '07:00' } };
    await renderHome();
    expect(card('Sam').textContent).toContain('Couvre-feu, mais ses appareils ne sont pas bloqués');
    tap('Sam', '+15 min');
    await waitFor(() => expect(card('Sam').textContent).toContain("Temps bonus jusqu'à 21 h 00"));
    expect(engine.actions).toEqual([['POST', '/screen/override', { target: 'Sam', minutes: 15 }]]);
  });

  describe('more time from an old card', () => {
    afterEach(() => vi.useRealTimers());

    it('looks first, and says it when that fails', async () => {
      await renderHome();
      vi.setSystemTime(Date.now() + 2 * 60_000);
      engine.broken = 'reads';
      tap('Alex', '+15 min');
      await screen.findByText('Ta dernière action :');
      expect(engine.actions).toEqual([]);
    });

    it('gives the minutes of the button', async () => {
      await renderHome();
      vi.setSystemTime(Date.now() + 2 * 60_000);
      tap('Alex', '+30 min');
      await waitFor(() =>
        expect(engine.actions).toEqual([
          ['POST', '/screen/override', { target: 'Alex', until: '2026-07-17T22:30:00' }],
        ]),
      );
    });

    it('asks for nothing when the other parent paused the child meanwhile', async () => {
      await renderHome();
      await fetch('/screen/pause', { method: 'POST', body: '{"who": ["Sam"], "until": "wake"}' });
      engine.actions = [];
      vi.setSystemTime(Date.now() + 2 * 60_000);
      tap('Sam', '+15 min');
      await waitFor(() => expect(card('Sam').textContent).toContain("En pause jusqu'au réveil, 7 h 00"));
      expect(engine.actions).toEqual([]);
    });
  });

  it('«Dodo maintenant» pauses that child until the wake, and says what else stopped', async () => {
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
    expect(card('Sam').textContent).toContain("Bloqué par un parent jusqu'à demain 7 h 00");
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
    expect(screen.getByRole('radio', { name: 'Until wake-up' })).toBeTruthy();
  });
});
