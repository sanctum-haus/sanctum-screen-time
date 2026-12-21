/*
 * Schedule screen behavior tests (Task 4 gate).
 *
 * Gates:
 *  - the standing week per kid (semaine, vendredi, samedi, dimanche,
 *    fin de semaine, congés, études)
 *  - a Friday with a friday layer is marked «En vigueur»
 *  - a child with no named days still marks fin de semaine
 *  - unset layer reads «Pas défini»
 *  - the engine's "study" type marks Études, including «Activé jusqu'au»
 *  - edit posts {layer, curfew, wake} to /screen/schedule/{target}
 *  - both times REQUIRED before save
 *  - honesty: 502 → red ErrorBanner, sheet stays open, values unchanged
 */

import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  applyScheduleWrite,
  buildSchedule,
  injected502,
  makeDemoState,
  type DemoState,
  type Reply,
} from '../../demo/fixtures';
import { setLocale } from '../i18n';
import { layerLine, layerNote, Schedule } from './Schedule';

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

    if (method === 'GET' && path === '/screen/schedule') {
      return json({ http: 200, body: buildSchedule(state, NOW) });
    }
    if (method === 'POST' && failWith !== null) {
      return json(failWith);
    }
    if (method === 'POST' && path.startsWith('/screen/schedule/')) {
      const target = decodeURIComponent(path.slice('/screen/schedule/'.length));
      return json(applyScheduleWrite(state, actor, NOW, target, body));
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

async function renderSchedule() {
  render(<Schedule />);
  await screen.findByTestId('schedule-Alex');
  await screen.findByTestId('schedule-Sam');
}

describe('layerLine (pure)', () => {
  it('formats set layers and reads «Pas défini» for unset ones', () => {
    const alex = state.schedules['Alex']!;
    expect(layerLine(alex, 'friday')).toBe('Couvre-feu 23 h 00 · réveil 16 h 00');
    expect(layerLine(alex, 'weekend')).toBe('Couvre-feu 22 h 00 · réveil 7 h 30');
    const sam = state.schedules['Sam']!;
    expect(layerLine(sam, 'friday')).toBe('Pas défini');
    expect(layerLine(sam, 'study_mode')).toBe('Pas défini');
    expect(layerNote(sam, 'weekend')).toContain("n'est pas défini");
    expect(layerNote(alex, 'friday')).toBeNull();
  });
});

describe('standing week', () => {
  it('marks Friday for a named week and weekend when the named days are absent', async () => {
    await renderSchedule();
    expect(screen.getByText("Aujourd'hui — vendredi 17 juillet")).toBeTruthy();

    const alex = screen.getByTestId('schedule-Alex');
    const order = ['Semaine', 'Vendredi', 'Samedi', 'Dimanche', 'Fin de semaine', 'Congés', 'Études'];
    let at = -1;
    for (const label of order) {
      const next = alex.textContent!.indexOf(label, at + 1);
      expect(next).toBeGreaterThan(at);
      at = next;
    }

    const friday = screen.getByTestId('layer-Alex-friday');
    expect(friday.textContent).toContain('En vigueur');
    expect(friday.textContent).toContain('Couvre-feu 23 h 00 · réveil 16 h 00');
    expect(screen.getByTestId('layer-Alex-weekend').textContent).not.toContain('En vigueur');
    expect(screen.getByTestId('layer-Alex-weekend').textContent).toContain(
      "Seulement si vendredi, samedi ou dimanche n'est pas défini.",
    );
    expect(screen.getByTestId('layer-Alex-weekday').textContent).toContain('Lundi au jeudi.');

    // Sam has no named days: Friday night still falls through to weekend.
    expect(screen.getByTestId('layer-Sam-friday').textContent).toContain('Pas défini');
    expect(screen.getByTestId('layer-Sam-weekend').textContent).toContain('En vigueur');
    expect(screen.getByTestId('layer-Sam-study_mode').textContent).toContain('Pas défini');
  });

  it('marks Études when the engine reports study, and shows the until date', async () => {
    const sam = state.schedules['Sam']!;
    sam.schedule_type = 'study';
    sam.effective_curfew = '20:00';
    sam.effective_wake = '07:00';
    sam.study_mode = { curfew: '20:00', wake: '07:00', enabled: true, until: '2026-07-20' };

    await renderSchedule();
    const study = screen.getByTestId('layer-Sam-study_mode');
    expect(study.textContent).toContain('En vigueur');
    expect(study.textContent).toContain("Activé jusqu'au 20 juillet");
    expect(screen.getByTestId('layer-Sam-weekend').textContent).not.toContain('En vigueur');
  });

  it('does not call a past study date active', async () => {
    const sam = state.schedules['Sam']!;
    sam.study_mode = { curfew: '20:00', wake: '07:00', enabled: true, until: '2026-06-25' };

    await renderSchedule();
    const study = screen.getByTestId('layer-Sam-study_mode');
    expect(study.textContent).toContain('La date est passée.');
    expect(study.textContent).not.toContain('En vigueur');
    expect(screen.getByTestId('layer-Sam-weekend').textContent).toContain('En vigueur');
  });
});

describe('layer edit (POST /screen/schedule/{target})', () => {
  it('posts {layer, curfew, wake} and settles on engine truth', async () => {
    await renderSchedule();
    fireEvent.click(screen.getByRole('button', { name: 'Modifier — Alex — Semaine' }));

    const dialog = screen.getByRole('dialog', { name: 'Alex — Semaine' });
    const curfew = within(dialog).getByLabelText('Couvre-feu');
    const wake = within(dialog).getByLabelText('Réveil');
    // Prefilled from the current layer.
    expect((curfew as HTMLInputElement).value).toBe('21:30');
    expect((wake as HTMLInputElement).value).toBe('07:00');

    fireEvent.change(curfew, { target: { value: '21:00' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enregistrer' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/screen/schedule/Alex') && init?.method === 'POST',
    )!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({
      layer: 'weekday',
      curfew: '21:00',
      wake: '07:00',
    });
    expect(screen.getByTestId('layer-Alex-weekday').textContent).toContain(
      'Couvre-feu 21 h 00 · réveil 7 h 00',
    );
  });

  it('posts a Friday layer and keeps that row in effect', async () => {
    await renderSchedule();
    fireEvent.click(screen.getByRole('button', { name: 'Modifier — Alex — Vendredi' }));

    const dialog = screen.getByRole('dialog', { name: 'Alex — Vendredi' });
    const curfew = within(dialog).getByLabelText('Couvre-feu');
    const wake = within(dialog).getByLabelText('Réveil');
    expect((curfew as HTMLInputElement).value).toBe('23:00');
    expect((wake as HTMLInputElement).value).toBe('16:00');

    fireEvent.change(curfew, { target: { value: '23:30' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enregistrer' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const post = fetchMock.mock.calls.find(
      ([url, init]) => String(url).includes('/screen/schedule/Alex') && init?.method === 'POST',
    )!;
    expect(JSON.parse(String(post[1]?.body))).toEqual({
      layer: 'friday',
      curfew: '23:30',
      wake: '16:00',
    });
    const friday = screen.getByTestId('layer-Alex-friday');
    expect(friday.textContent).toContain('En vigueur');
    expect(friday.textContent).toContain('Couvre-feu 23 h 30 · réveil 16 h 00');
  });

  it('requires both times before save', async () => {
    await renderSchedule();
    fireEvent.click(screen.getByRole('button', { name: 'Modifier — Sam — Études' }));
    const dialog = screen.getByRole('dialog', { name: 'Sam — Études' });
    const save = within(dialog).getByRole('button', { name: 'Enregistrer' });
    // Unset layer → empty inputs → save disabled + hint shown.
    expect((save as HTMLButtonElement).disabled).toBe(true);
    expect(dialog.textContent).toContain('Choisis le couvre-feu et le réveil pour continuer.');

    fireEvent.change(within(dialog).getByLabelText('Couvre-feu'), { target: { value: '20:00' } });
    expect((save as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText('Réveil'), { target: { value: '07:00' } });
    expect((save as HTMLButtonElement).disabled).toBe(false);
  });

  it('502 on save → red ErrorBanner, sheet stays open, times unchanged', async () => {
    await renderSchedule();
    failWith = injected502();

    fireEvent.click(screen.getByRole('button', { name: 'Modifier — Alex — Semaine' }));
    const dialog = screen.getByRole('dialog', { name: 'Alex — Semaine' });
    fireEvent.change(within(dialog).getByLabelText('Couvre-feu'), { target: { value: '19:00' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enregistrer' }));

    const banner = await screen.findByRole('alert');
    expect(banner.className).toBe('error-banner');
    expect(banner.textContent).toContain('injected server error (demo)');
    // The sheet stays open; the read view still shows engine truth.
    expect(screen.getByRole('dialog', { name: 'Alex — Semaine' })).toBeTruthy();
    expect(screen.getByTestId('layer-Alex-weekday').textContent).toContain(
      'Couvre-feu 21 h 30 · réveil 7 h 00',
    );
  });
});
