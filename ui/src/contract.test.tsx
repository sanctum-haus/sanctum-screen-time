/*
 * The screens and the types against the real engine.
 *
 * ../contract/engine.json holds one invented evening with the engine's own
 * answers. tests/test_app_contract.py records it, and is red when the engine
 * answers in other words. Here the real screens go through that evening. Each
 * tap has to send exactly the recorded request (method, path and body), and
 * each screen has to show what the engine answered.
 */

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import recorded from '../contract/engine.json' with { type: 'json' };
import { setLocale } from './i18n';
import { Activity } from './screens/Activity';
import { Devices } from './screens/Device';
import { Home } from './screens/Home';
import { Schedule } from './screens/Schedule';
import { Settings } from './screens/Settings';
import type {
  AuditResponse,
  CoverageResponse,
  HomeworkResponse,
  HomeworkStatusResponse,
  LimitsResponse,
  MirrorResponse,
  MutationResponse,
  PauseResponse,
  ResumeResponse,
  ScheduleResponse,
  ScheduleWriteResponse,
  SlowlaneResponse,
  StatusResponse,
} from './types';

const { exchanges } = recorded;
type Name = keyof typeof exchanges;

interface Exchange {
  method: string;
  path: string;
  body?: unknown;
  status: number;
  reply: unknown;
}
const exchange = (name: Name): Exchange => exchanges[name];

let reads: Map<string, Exchange>;
let expected: { action: Exchange; after: Name[] }[];
let sent: { method: string; path: string; body?: unknown }[];

/** From now on the engine gives these recorded answers. */
function engineSays(...names: Name[]): void {
  for (const name of names) reads.set(exchange(name).path, exchange(name));
}

/** The next action has to be this recorded one. After it, the engine says `after`. */
function expectAction(action: Name, ...after: Name[]): void {
  expected.push({ action: exchange(action), after });
}

beforeEach(() => {
  reads = new Map();
  expected = [];
  sent = [];
  setLocale('fr-CA');
  window.localStorage.clear();
  vi.stubGlobal('fetch', async (path: string, { method = 'GET', body }: RequestInit = {}) => {
    let found = method === 'GET' ? reads.get(path) : undefined;
    if (method !== 'GET') {
      const step = expected[sent.length];
      sent.push({ method, path, body: typeof body === 'string' ? JSON.parse(body) : undefined });
      found = step?.action;
      engineSays(...(step?.after ?? []));
    } else if (found === undefined) {
      sent.push({ method, path }); // a read that was never recorded
    }
    return new Response(JSON.stringify(found?.reply), { status: found?.status ?? 500 });
  });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  expect(sent).toEqual(expected.map(({ action: { method, path, body } }) => ({ method, path, body })));
});

const button = (name: string) => screen.getByRole<HTMLButtonElement>('button', { name });
const click = (name: string) => fireEvent.click(button(name));
const pick = (name: string) => fireEvent.click(screen.getByRole('radio', { name }));
const shows = (id: string, text: string) =>
  waitFor(() => expect(screen.getByTestId(id).textContent).toContain(text));
const inside = (id: string) => within(screen.getByTestId(id));

describe('Home', () => {
  const card = (kid: string) => `kid-card-${kid}`;

  /** One tap on a child's card, when no other action runs. */
  async function tap(kid: string, name: string): Promise<void> {
    const quick = await inside(card(kid)).findByRole<HTMLButtonElement>('button', { name });
    await waitFor(() => expect(quick.disabled).toBe(false));
    fireEvent.click(quick);
  }

  async function open(...names: Name[]): Promise<void> {
    engineSays('homework_at_rest', ...names);
    render(<Home />);
    await screen.findByTestId(card('Alex'));
  }

  it('pauses all children, and ends it', async () => {
    await open('status_at_rest');
    expectAction('pause_everyone', 'status_everyone_paused');
    click('Pause internet');
    pick('Souper 1 h');
    click('Mettre en pause');
    await shows(card('Alex'), "En pause jusqu'à 21 h 45");
    await shows(card('Sam'), "En pause, puis couvre-feu jusqu'à 7 h 00");
    // Not the console: a parent had blocked it before.
    await screen.findByText('En pause aussi, pour tout le monde : Télé du salon, Ordi de la famille.');

    expectAction('resume_everyone', 'status_resumed');
    click('Reprendre internet');
    await screen.findByText('Encore bloqué : Console du sous-sol (bloqué par un parent).');
    await shows(card('Alex'), 'Couvre-feu dans 1 h 15');
  });

  it('sends one child to bed, and takes it back', async () => {
    await open('status_at_rest');
    expectAction('pause_sam_until_wake', 'status_sam_paused');
    await tap('Sam', 'Dodo maintenant');
    await shows(card('Sam'), "En pause jusqu'au réveil, 7 h 00");
    await shows(card('Alex'), 'Couvre-feu dans 1 h 15');

    expectAction('resume_sam', 'status_sam_resumed');
    await tap('Sam', 'Reprendre');
    await shows(card('Sam'), 'Couvre-feu à 21 h 00');
    await screen.findByText(
      'Ouvert aussi, pour tout le monde : Télé du salon, Ordi de la famille. ' +
        'Encore bloqué : Console du sous-sol (bloqué par un parent).',
    );
  });

  it('opens a child that a parent blocked', async () => {
    await open('status_sam_blocked');
    await shows(card('Sam'), "Bloqué par un parent jusqu'à demain 7 h 00");
    expectAction('unblock_sam', 'status_sam_unblocked');
    await tap('Sam', 'Débloquer');
    await shows(card('Sam'), 'Couvre-feu à 21 h 00');
  });

  it('offers no more time where the engine would not open the devices', async () => {
    for (const name of ['status_more_time_in_a_pause', 'status_more_time_in_a_block'] as const) {
      await open(name);
      expect(inside(card('Sam')).queryByRole('button', { name: '+15 min' })).toBeNull();
      expect(screen.getByTestId(card('Sam')).dataset['tone']).toBe('bad');
      cleanup();
    }
  });

  it('gives more time after the curfew of tonight', async () => {
    await open('status_at_rest');
    expectAction('more_time_alex');
    await tap('Alex', '+15 min');
    await shows(card('Alex'), "Temps bonus jusqu'à 22 h 15");
    cleanup();
    await open('status_more_time'); // after 30 minutes more
    await shows(card('Alex'), "Temps bonus jusqu'à 22 h 45");
  });

  it('more time from an old card counts from now', async () => {
    await open('status_at_rest'); // 20:45, and the curfew of Sam is at 21:00
    vi.setSystemTime(Date.now() + 25 * 60_000); // the phone slept
    engineSays('status_in_curfew');
    expectAction('more_time_in_curfew', 'status_more_time_in_curfew');
    await tap('Sam', '+15 min');
    await shows(card('Sam'), "Temps bonus jusqu'à 21 h 25, mais ses appareils sont encore bloqués");
  });

  it('a computer without the unlock of the parents can look, and a tap says what to do', async () => {
    engineSays('look_without_unlock', 'status_at_rest');
    render(<Home />);
    await screen.findByTestId(card('Alex'));
    expectAction('pause_without_unlock');
    click('Pause internet');
    pick('Souper 1 h');
    click('Mettre en pause');
    expect((await screen.findByRole('alert')).textContent).toContain(
      "Déverrouille d'abord le contrôle parental sur l'ordinateur.",
    );
  });

  it('starts homework, and ends it', async () => {
    await open('status_at_rest');
    expectAction('homework_start', 'homework_running');
    await tap('Alex', 'Devoirs');
    await shows(card('Alex'), "Devoirs jusqu'à 22 h 45");
    expectAction('homework_stop', 'homework_stopped');
    await tap('Alex', 'Fin des devoirs');
    await shows(card('Alex'), 'Couvre-feu dans 1 h 15');
  });

  it('says which devices did not obey', async () => {
    await open('status_at_rest');
    click('Pause internet');
    pick('Souper 1 h');

    expectAction('pause_refused');
    click('Mettre en pause');
    expect((await screen.findByRole('alert')).textContent).toContain("Appareils qui n'ont pas obéi : 6");
    await shows(card('Alex'), 'Couvre-feu dans 1 h 15');

    expectAction('pause_partly_refused', 'status_partly_paused');
    click('Mettre en pause');
    await screen.findByText('Console du sous-sol · 02:00:00:00:00:05 · block_failed');
    await shows(card('Alex'), "En pause jusqu'à 21 h 45");

    click('Annuler');
    expectAction('resume_partly_refused', 'status_partly_resumed');
    click('Reprendre internet');
    await screen.findByText('Télé du salon · 02:00:00:00:00:03 · unblock_failed');
  });

  it('homework that a device does not follow yet runs, and the device has a name', async () => {
    await open('status_at_rest');
    expectAction('homework_partly_refused', 'homework_running_partly');
    await tap('Sam', 'Devoirs');
    await screen.findByText('Ordi de la famille · 02:00:00:00:00:06 · block_failed');
    await screen.findByText('Télé du salon · 02:00:00:00:00:03 · block_failed');
    await shows(card('Sam'), "Devoirs jusqu'à 22 h 45");

    expectAction('homework_end_refused', 'homework_stopped');
    await tap('Sam', 'Fin des devoirs');
    await screen.findByText('Ordi de la famille · 02:00:00:00:00:06 · unblock_failed');
    await shows(card('Sam'), 'Couvre-feu à 21 h 00');
  });

  it("says that a console's maker did not take the time", async () => {
    await open('status_more_time_with_consoles');
    expectAction('more_time_maker_refused');
    await tap('Alex', '+15 min');
    await screen.findByText('Nintendo · grant_failed');
  });

  it('opens the games that a spent budget closed', async () => {
    await open('status_limit_reached');
    const limited = 'Bloqué par une limite : Jeux, Réseaux sociaux, Vidéo';
    await shows(card('Alex'), limited);
    await shows(card('Alex'), "Budget d'écran épuisé");
    expect(inside(card('Sam')).queryByRole('button', { name: 'Débloquer' })).toBeNull();
    expectAction('unblock_limit', 'status_limit_opened');
    await tap('Alex', 'Débloquer');
    await waitFor(() => expect(screen.getByTestId(card('Alex')).textContent).not.toContain(limited));
    expect(inside(card('Alex')).queryByRole('button', { name: 'Débloquer' })).toBeNull();
  });

  it('in a curfew: a pause ends in the curfew, and more time opens it', async () => {
    await open('status_in_curfew');
    await shows(card('Sam'), 'Couvre-feu, de retour à 7 h 00');

    expectAction('pause_in_curfew', 'status_paused_in_curfew');
    click('Pause internet');
    pick('Personnalisé');
    fireEvent.change(screen.getByLabelText('Durée (1 à 1440 minutes)'), { target: { value: '30' } });
    click('Mettre en pause');
    await shows(card('Alex'), "En pause jusqu'à 21 h 40");
    await shows(card('Sam'), "En pause, puis couvre-feu jusqu'à 7 h 00");

    expectAction('resume_in_curfew', 'status_resumed_in_curfew');
    click('Reprendre internet');
    await screen.findByText(
      'Encore bloqué : Télé du salon (couvre-feu), Console du sous-sol (bloqué par un parent), ' +
        'Ordi de la famille (couvre-feu), Sam (couvre-feu).',
    );

    expectAction('more_time_in_curfew', 'status_more_time_in_curfew');
    await tap('Sam', '+15 min');
    await shows(card('Sam'), "Temps bonus jusqu'à 21 h 25");

    expectAction('more_time_in_curfew_again', 'status_curfew_is_back');
    await tap('Sam', '+15 min');
    await shows(card('Sam'), "Temps bonus jusqu'à 21 h 40");
    await shows(card('Sam'), 'Bientôt le dodo'); // 26 minutes are left
    expect(screen.getByTestId(card('Sam')).dataset['tone']).toBe('warn');
  });

  it('never says «Bloqué» of a child whose devices did not obey the curfew', async () => {
    await open('status_curfew_not_obeyed');
    await shows(card('Sam'), 'Encore ouvert');
    await shows(card('Sam'), 'Couvre-feu, mais ses appareils ne sont pas bloqués');
    expect(screen.getByTestId(card('Sam')).dataset['tone']).toBe('warn');
  });
});

describe('Devices', () => {
  async function tap(target: string, name: string): Promise<void> {
    const control = await inside(`device-${target}`).findByRole<HTMLButtonElement>('button', { name });
    await waitFor(() => expect(control.disabled).toBe(false));
    fireEvent.click(control);
  }

  async function open(...names: Name[]): Promise<void> {
    engineSays('coverage_at_rest', ...names);
    render(<Devices />);
    await screen.findByTestId('device-shared');
  }

  const HELD = "Bloqué par un parent · depuis 19 h 30 · jusqu'à demain 9 h 00";

  it('opens and closes a console and the shared devices', async () => {
    await open('status_at_rest');
    await shows('device-console', HELD);
    expectAction('unblock_console', 'status_console_open');
    await tap('console', 'Débloquer');
    expectAction('block_console', 'status_sam_unblocked');
    await tap('console', 'Bloquer');
    await shows('device-console', HELD);

    expectAction('block_shared', 'status_shared_blocked');
    await tap('shared', 'Bloquer');
    await shows('device-shared', "Bloqué par un parent · depuis 20 h 45 · jusqu'à demain 8 h 30");
    expectAction('unblock_shared', 'status_sam_unblocked');
    await tap('shared', 'Débloquer');
    await waitFor(() => expect(screen.getByTestId('device-shared').dataset['tone']).toBe('ok'));
  });

  it('names the curfew that follows a pause, on the shared devices too', async () => {
    await open('status_everyone_paused');
    const hour = "En pause · depuis 20 h 45 · jusqu'à 21 h 45 · puis couvre-feu jusqu'à demain ";
    await shows('device-salon_tv', `${hour}7 h 00`);
    await shows('device-shared', `${hour}8 h 30`);
    cleanup();
    await open('status_paused_in_curfew');
    await shows('device-shared', "jusqu'à 21 h 40 · puis couvre-feu jusqu'à demain 8 h 30");
  });

  it("keeps a TV and the shared devices open until 23:30", async () => {
    await open('status_at_rest');
    for (const [target, action] of [
      ['salon_tv', 'more_time_tv_until'],
      ['shared', 'more_time_shared_until'],
    ] as const) {
      expectAction(action, 'status_more_time');
      await tap(target, "Jusqu'à…");
      click('23 h 30');
      click('Laisser ouvert');
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
      await shows(`device-${target}`, "Débloqué jusqu'à 23 h 30");
    }
  });

  it('slows a console, and gives it the full speed back', async () => {
    await open('status_more_time');
    expectAction('slow_console', 'status_slow');
    await tap('console', 'Ralentir');
    pick('5 Mbit/s');
    pick('1 h');
    fireEvent.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Ralentir' }));
    await shows('device-console', "Ralenti à 5 Mbit/s · jusqu'à 21 h 45");
    await shows('device-shared', "Ralenti à 2 Mbit/s · jusqu'à 21 h 15");

    expectAction('slow_console_end', 'status_more_time');
    await tap('console', 'Rétablir la vitesse');
    await waitFor(() => expect(screen.getByTestId('device-console').dataset['tone']).toBe('ok'));
  });

  it('says what a device, or the firewall, refused', async () => {
    const refused = async (text: string) =>
      waitFor(() => expect(screen.getByRole('alert').textContent).toContain(text));

    await open('status_more_time');
    expectAction('block_refused');
    await tap('salon_tv', 'Bloquer');
    await refused('Télé du salon · 02:00:00:00:00:03 · block_failed');

    await tap('console', 'Ralentir');
    pick('5 Mbit/s');
    pick('1 h');
    const confirm = within(screen.getByRole('dialog')).getByRole<HTMLButtonElement>('button', {
      name: 'Ralentir',
    });
    expectAction('slow_refused');
    fireEvent.click(confirm);
    await refused('Console du sous-sol · 02:00:00:00:00:04 · no response');
    await waitFor(() => expect(confirm.disabled).toBe(false));
    expectAction('slow_unavailable', 'status_slow');
    fireEvent.click(confirm);
    await refused('slow lane unavailable: the box has no QoS engine');
    await waitFor(() => expect(confirm.disabled).toBe(false));
    click('Annuler');

    expectAction('slow_end_refused', 'status_partly_resumed');
    await tap('console', 'Rétablir la vitesse');
    await refused('Console du sous-sol · 02:00:00:00:00:04 · no response');
    expectAction('unblock_refused');
    await tap('salon_tv', 'Débloquer');
    await refused('Télé du salon · 02:00:00:00:00:03 · unblock_failed');
    expectAction('unblock_tv', 'status_more_time');
    await tap('salon_tv', 'Débloquer');
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());

    expectAction('block_tv', 'status_more_time_tv_refused');
    await tap('salon_tv', 'Bloquer');
    await waitFor(() => expect(screen.getByTestId('device-salon_tv').dataset['tone']).toBe('bad'));
    expectAction('more_time_tv_refused');
    await tap('salon_tv', "Jusqu'à…");
    fireEvent.change(screen.getByLabelText('Ou choisir une heure'), { target: { value: '21:00' } });
    click('Laisser ouvert');
    await refused('Télé du salon · 02:00:00:00:00:03 · unblock_failed');
    expect(screen.getByTestId('device-salon_tv').textContent).not.toContain('Débloqué'); // it is still closed
  });

  it("a home with consoles: each maker's own playtime, and a screen without a device", async () => {
    await open('status_consoles', 'coverage_consoles');
    await shows('device-ps5', 'PlayStation · bloqué · temps écoulé');
    await shows('device-switch', 'Nintendo · 35 min restantes');
    await shows('device-xbox', 'Xbox · pas connecté');
    await shows('device-chambre_tv', 'Aucun appareil connu pour cet écran');
    const red = document.querySelectorAll('.device-playtime-bad');
    expect([...red].map((line) => line.textContent)).toEqual(['PlayStation · bloqué · temps écoulé']);
    // The engine can close neither: no device is known, and nobody connected the Xbox.
    for (const target of ['xbox', 'chambre_tv']) {
      expect(inside(`device-${target}`).queryAllByRole('button')).toEqual([]);
    }
  });

  it('more time for a child opens no console that is closed already', async () => {
    await open('status_more_time_with_consoles', 'coverage_consoles');
    await shows('device-ps5', "Couvre-feu · depuis 20 h 10 · jusqu'à demain 7 h 00");
    await shows('device-switch', "Débloqué jusqu'à 21 h 00");
    // Its curfew is at 21:30, so nothing changes for it at 21:00.
    expect(screen.getByTestId('device-xbox').textContent).not.toContain('Débloqué');
  });

  it('in a curfew: says when it ends, and for how long a parent opened it', async () => {
    await open('status_in_curfew');
    await shows('device-salon_tv', "Couvre-feu · depuis 21 h 00 · jusqu'à demain 7 h 00");
    await shows('device-shared', "Couvre-feu · depuis 21 h 00 · jusqu'à demain 8 h 30");
    expectAction('unblock_in_curfew', 'status_unblocked_in_curfew');
    await tap('salon_tv', 'Débloquer');
    await shows('device-salon_tv', "Débloqué jusqu'à 21 h 13");
  });
});

describe('the other screens', () => {
  it('Activity counts what the engine counted', async () => {
    engineSays('status_at_rest', 'limits_alex', 'limits_sam');
    render(<Activity />);
    await shows('activity-Alex', 'Budget : il reste 36 min · compté, pas appliqué');
    await shows('activity-Alex', 'Vidéo49 min / 1 h 30');
    await shows('activity-Sam', 'Jeux55 min / 1 h');
  });

  it('Schedule writes one layer of the week', async () => {
    engineSays('schedule_at_rest');
    render(<Schedule />);
    await shows('layer-Alex-friday', 'Couvre-feu 22 h 00 · réveil 15 h 00');
    click('Modifier, Alex, Vendredi');
    fireEvent.change(screen.getByLabelText('Couvre-feu'), { target: { value: '22:30' } });
    expectAction('schedule_write', 'schedule_after_write');
    click('Enregistrer');
    await shows('layer-Alex-friday', 'Couvre-feu 22 h 30 · réveil 15 h 00');
  });

  it('Schedule marks the hours of a day off on the evening before it', async () => {
    for (const [name, layer] of [
      ['schedule_day_off', 'holiday'], // the next day is off too
      ['schedule_last_day_off', 'weekday'], // school tomorrow
    ] as const) {
      engineSays(name);
      render(<Schedule />);
      await screen.findByText('Au calendrier : Congé pédagogique');
      for (const kid of ['Alex', 'Sam']) {
        await shows(`layer-${kid}-${layer}`, 'En vigueur');
        expect(inside(`schedule-${kid}`).getAllByText('En vigueur')).toHaveLength(1);
        expect(inside(`schedule-${kid}`).queryByText(/^En ce moment/)).toBeNull();
      }
      cleanup();
    }
  });

  it('Settings marks a schedule as copied', async () => {
    engineSays('status_mirrors_old', 'audit_at_rest');
    render(<Settings />);
    await shows('mirror-Alex', "Apple · Périmé, l'horaire a changé");
    await shows('settings-audit', 'Pause · Tous les enfants · 1 hhier 18 h 02 · un parent');

    expectAction('mirror_alex', 'audit_after_the_evening');
    click("C'est copié, Alex");
    await shows('settings-audit', "Copie de l'horaire · Alex · Apple");
    await waitFor(() => expect(button("C'est copié, Télé du salon").disabled).toBe(false));

    expectAction('mirror_tv', 'status_mirrors_fresh');
    click("C'est copié, Télé du salon");
    pick('Apple');
    click("C'est copié");
    await shows('mirror-salon_tv', 'Apple · À jour');
    await shows('mirror-Alex', 'Apple · À jour');
  });
});

describe('the types', () => {
  // `npm run typecheck` holds each recorded answer against its type. The
  // test makes sure that a new recording gets a type too.
  const typed: Name[] = [];
  type Reply<N extends Name> = (typeof exchanges)[N]['reply'];
  function replies<N extends Name>(...names: N[]): Reply<N>[] {
    typed.push(...names);
    return names.map((name): Reply<N> => exchanges[name].reply);
  }

  replies(
    'status_at_rest',
    'status_everyone_paused',
    'status_resumed',
    'status_sam_paused',
    'status_more_time_in_a_pause',
    'status_sam_resumed',
    'status_sam_blocked',
    'status_more_time_in_a_block',
    'status_sam_unblocked',
    'status_console_open',
    'status_shared_blocked',
    'status_more_time',
    'status_slow',
    'status_mirrors_old',
    'status_mirrors_fresh',
    'status_partly_paused',
    'status_partly_resumed',
    'status_curfew_not_obeyed',
    'status_in_curfew',
    'status_paused_in_curfew',
    'status_resumed_in_curfew',
    'status_more_time_in_curfew',
    'status_open_in_curfew',
    'status_unblocked_in_curfew',
    'status_curfew_is_back',
    'status_consoles',
    'status_more_time_with_consoles',
    'status_more_time_tv_refused',
    'status_limit_reached',
    'status_limit_opened',
  ) satisfies StatusResponse[];
  replies('coverage_at_rest', 'coverage_consoles') satisfies CoverageResponse[];
  replies(
    'schedule_at_rest',
    'schedule_after_write',
    'schedule_day_off',
    'schedule_last_day_off',
  ) satisfies ScheduleResponse[];
  replies('limits_alex', 'limits_sam') satisfies LimitsResponse[];
  replies('audit_at_rest', 'audit_after_the_evening') satisfies AuditResponse[];
  replies(
    'homework_at_rest',
    'homework_running',
    'homework_stopped',
    'homework_running_partly',
    'look_without_unlock',
  ) satisfies HomeworkStatusResponse[];
  replies(
    'homework_start',
    'homework_stop',
    'homework_partly_refused',
    'homework_end_refused',
  ) satisfies HomeworkResponse[];
  replies(
    'pause_everyone',
    'pause_sam_until_wake',
    'pause_in_curfew',
    'pause_partly_refused',
    'pause_refused',
  ) satisfies PauseResponse[];
  replies(
    'resume_everyone',
    'resume_sam',
    'resume_in_curfew',
    'resume_partly_refused',
  ) satisfies ResumeResponse[];
  replies(
    'block_sam',
    'block_console',
    'block_console_again',
    'block_shared',
    'block_refused',
    'unblock_sam',
    'unblock_console',
    'unblock_shared',
    'unblock_tv',
    'unblock_refused',
    'unblock_in_curfew',
    'more_time_alex',
    'more_time_alex_again',
    'more_time_console',
    'more_time_tv_until',
    'more_time_shared_until',
    'more_time_in_a_pause',
    'more_time_in_a_block',
    'more_time_in_curfew',
    'more_time_in_curfew_again',
    'more_time_with_consoles',
    'more_time_with_consoles_again',
    'more_time_maker_refused',
    'more_time_tv_refused',
    'block_tv',
    'unblock_tv_again',
    'unblock_limit',
  ) satisfies MutationResponse[];
  replies(
    'slow_console',
    'slow_shared',
    'slow_console_end',
    'slow_shared_end',
  ) satisfies SlowlaneResponse[];
  replies('schedule_write') satisfies ScheduleWriteResponse[];
  replies('mirror_alex', 'mirror_tv') satisfies MirrorResponse[];
  replies(
    'pause_in_other_words',
    'pause_without_end',
    'more_time_too_long',
    'more_time_too_far',
    'more_time_in_the_past',
    'more_time_for_nobody',
    'limits_of_nobody',
    'schedule_after_midnight',
    'slow_refused',
    'slow_end_refused',
    'slow_unavailable',
    'old_key',
    'old_key_too_often',
    'pause_without_unlock',
  ) satisfies { error: string }[];

  it('cover every recorded answer', () => {
    expect(typed.sort()).toEqual(Object.keys(exchanges).sort());
  });
});
