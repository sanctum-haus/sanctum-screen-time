/*
 * Schedule screen behavior tests. ../testEngine.ts answers the requests.
 *
 * Gates:
 *  - the standing week per kid (semaine, vendredi, samedi, dimanche,
 *    fin de semaine, congés, études)
 *  - a Friday with a friday layer is marked «En vigueur»
 *  - a child with no named days still marks fin de semaine
 *  - unset layer reads «Pas défini»
 *  - the engine's "study" type marks Études, including «Activé jusqu'au»
 *  - hours in force that no row shows stand below the name
 *  - edit posts {layer, curfew, wake} to /screen/schedule/{target}
 *  - both times REQUIRED before save
 *  - honesty: 502 → red ErrorBanner, sheet stays open, values unchanged
 */

import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import * as api from '../api';
import { BROKEN, startTestEngine } from '../testEngine';
import type { MemberSchedule, ScheduleResponse } from '../types';
import { effectiveLine, layerLine, layerNote, Schedule } from './Schedule';

const engine = startTestEngine();
afterEach(() => vi.restoreAllMocks());

const week = () => api.apiGet<ScheduleResponse>('/screen/schedule');

/** The engine's week, with another state for Sam. */
function withSam(change: Partial<MemberSchedule>): void {
  const real = api.apiGet;
  vi.spyOn(api, 'apiGet').mockImplementation(async <T,>(path: string) => {
    const reply = (await real(path)) as ScheduleResponse;
    Object.assign(reply.schedules['Sam']!, change);
    return reply as T;
  });
}

async function renderSchedule() {
  render(<Schedule />);
  await screen.findByTestId('schedule-Alex');
  await screen.findByTestId('schedule-Sam');
}

describe('layerLine (pure)', () => {
  it('formats set layers and reads «Pas défini» for unset ones', async () => {
    const { schedules } = await week();
    const alex = schedules['Alex']!;
    expect(layerLine(alex, 'friday')).toBe('Couvre-feu 22 h 00 · réveil 15 h 00');
    expect(layerLine(alex, 'weekend')).toBe('Couvre-feu 22 h 00 · réveil 7 h 30');
    const sam = schedules['Sam']!;
    expect(layerLine(sam, 'friday')).toBe('Pas défini');
    expect(layerLine(sam, 'study_mode')).toBe('Pas défini');
    expect(layerNote(sam, 'weekend')).toContain("n'est pas défini");
    expect(layerNote(alex, 'friday')).toBeNull();
  });
});

describe('effectiveLine (pure)', () => {
  it('names the hours in force only when no row shows them', async () => {
    const sam = (await week()).schedules['Sam']!;
    const line = (change: Partial<MemberSchedule>) => effectiveLine({ ...sam, ...change });
    expect(line({})).toBeNull();
    // The engine has hours of its own for a layer without any.
    const study = { schedule_type: 'study', study_mode: { enabled: true } };
    expect(line({ ...study, effective_curfew: '20:00', effective_wake: '07:00' })).toBe(
      'En ce moment : couvre-feu 20 h 00 · réveil 7 h 00',
    );
    expect(line({ schedule_type: 'legacy' })).toBe(
      'En ce moment : couvre-feu 21 h 00 · réveil 7 h 00',
    );
    expect(line({ effective_wake: '09:00' })).toBe(
      'En ce moment : couvre-feu 21 h 00 · réveil 9 h 00',
    );
    expect(line({ effective_curfew: null })).toBe("Pas de couvre-feu aujourd'hui");
  });
});

describe('standing week', () => {
  it('marks Friday for a named week and weekend when the named days are absent', async () => {
    await renderSchedule();
    expect(screen.getByText("Aujourd'hui : vendredi 17 juillet")).toBeTruthy();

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
    expect(friday.textContent).toContain('Couvre-feu 22 h 00 · réveil 15 h 00');
    expect(screen.getByTestId('layer-Alex-weekend').textContent).not.toContain('En vigueur');
    expect(screen.getByTestId('layer-Alex-weekend').textContent).toContain(
      "Si vendredi ou samedi n'est pas défini, et le dimanche matin si dimanche n'est pas défini.",
    );
    expect(screen.getByTestId('layer-Alex-weekday').textContent).toContain(
      "Lundi au jeudi, et dimanche s'il n'est pas défini.",
    );

    // Sam has no named days: Friday night still falls through to weekend.
    expect(screen.getByTestId('layer-Sam-friday').textContent).toContain('Pas défini');
    expect(screen.getByTestId('layer-Sam-weekend').textContent).toContain('En vigueur');
    expect(screen.getByTestId('layer-Sam-study_mode').textContent).toContain('Pas défini');
  });

  it('marks Études when the engine reports study, and shows the until date', async () => {
    withSam({
      schedule_type: 'study',
      study_mode: { curfew: '20:00', wake: '07:00', enabled: true, until: '2026-07-20' },
    });
    await renderSchedule();
    const study = screen.getByTestId('layer-Sam-study_mode');
    expect(study.textContent).toContain('En vigueur');
    expect(study.textContent).toContain("Activé jusqu'au 20 juillet");
    expect(screen.getByTestId('layer-Sam-weekend').textContent).not.toContain('En vigueur');
  });

  it('does not call a past study date active', async () => {
    withSam({ study_mode: { curfew: '20:00', wake: '07:00', enabled: true, until: '2026-06-25' } });
    await renderSchedule();
    const study = screen.getByTestId('layer-Sam-study_mode');
    expect(study.textContent).toContain('La date est passée.');
    expect(study.textContent).not.toContain('En vigueur');
    expect(screen.getByTestId('layer-Sam-weekend').textContent).toContain('En vigueur');
  });

  it('the last study night holds until noon, so its date has not passed in the morning', async () => {
    withSam({
      schedule_type: 'study',
      study_mode: { enabled: true, until: '2026-07-16' },
      effective_curfew: '20:00',
    });
    await renderSchedule();
    const study = screen.getByTestId('layer-Sam-study_mode');
    expect(study.textContent).toContain('En vigueur');
    expect(study.textContent).toContain("Activé jusqu'au 16 juillet");
    expect(study.textContent).not.toContain('La date est passée.');
    // Its row has no hours, so the card names those of the engine.
    expect(screen.getByTestId('schedule-Sam').textContent).toContain(
      'En ce moment : couvre-feu 20 h 00 · réveil 7 h 00',
    );
    expect(screen.getByTestId('schedule-Alex').textContent).not.toContain('En ce moment');
  });
});

describe('layer edit (POST /screen/schedule/{target})', () => {
  it('posts {layer, curfew, wake} and settles on engine truth', async () => {
    await renderSchedule();
    fireEvent.click(screen.getByRole('button', { name: 'Modifier, Alex, Semaine' }));

    const dialog = screen.getByRole('dialog', { name: 'Alex · Semaine' });
    const curfew = within(dialog).getByLabelText('Couvre-feu');
    const wake = within(dialog).getByLabelText('Réveil');
    // Prefilled from the current layer.
    expect((curfew as HTMLInputElement).value).toBe('20:30');
    expect((wake as HTMLInputElement).value).toBe('07:00');

    fireEvent.change(curfew, { target: { value: '21:00' } });
    fireEvent.change(wake, { target: { value: '06:30' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enregistrer' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(engine.actions).toEqual([
      ['POST', '/screen/schedule/Alex', { layer: 'weekday', curfew: '21:00', wake: '06:30' }],
    ]);
    expect(screen.getByTestId('layer-Alex-weekday').textContent).toContain(
      'Couvre-feu 21 h 00 · réveil 6 h 30',
    );
  });

  it('opens no other row before the engine has answered: its answer would close it', async () => {
    await renderSchedule();
    let answers = () => {};
    engine.gate = new Promise((resolve) => {
      answers = resolve;
    });
    fireEvent.click(screen.getByRole('button', { name: 'Modifier, Alex, Semaine' }));
    fireEvent.click(screen.getByRole('button', { name: 'Enregistrer' }));
    fireEvent.click(screen.getByRole('button', { name: 'Annuler' }));
    const other = screen.getByRole<HTMLButtonElement>('button', { name: 'Modifier, Sam, Semaine' });
    expect(other.disabled).toBe(true);
    answers();
    await waitFor(() => expect(other.disabled).toBe(false));
  });

  it('posts a Friday layer and keeps that row in effect', async () => {
    await renderSchedule();
    fireEvent.click(screen.getByRole('button', { name: 'Modifier, Alex, Vendredi' }));

    const dialog = screen.getByRole('dialog', { name: 'Alex · Vendredi' });
    const curfew = within(dialog).getByLabelText('Couvre-feu');
    const wake = within(dialog).getByLabelText('Réveil');
    expect((curfew as HTMLInputElement).value).toBe('22:00');
    expect((wake as HTMLInputElement).value).toBe('15:00');

    fireEvent.change(curfew, { target: { value: '22:30' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enregistrer' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(engine.actions).toEqual([
      ['POST', '/screen/schedule/Alex', { layer: 'friday', curfew: '22:30', wake: '15:00' }],
    ]);
    const friday = screen.getByTestId('layer-Alex-friday');
    expect(friday.textContent).toContain('En vigueur');
    expect(friday.textContent).toContain('Couvre-feu 22 h 30 · réveil 15 h 00');
  });

  it('requires both times before save', async () => {
    await renderSchedule();
    fireEvent.click(screen.getByRole('button', { name: 'Modifier, Sam, Études' }));
    const dialog = screen.getByRole('dialog', { name: 'Sam · Études' });
    const save = within(dialog).getByRole('button', { name: 'Enregistrer' });
    // Unset layer → empty inputs → save disabled + hint shown.
    expect((save as HTMLButtonElement).disabled).toBe(true);
    expect(dialog.textContent).toContain('Choisis le couvre-feu et le réveil pour continuer.');

    fireEvent.change(within(dialog).getByLabelText('Couvre-feu'), { target: { value: '20:00' } });
    expect((save as HTMLButtonElement).disabled).toBe(true);
    fireEvent.change(within(dialog).getByLabelText('Réveil'), { target: { value: '07:00' } });
    expect((save as HTMLButtonElement).disabled).toBe(false);
  });

  it.each([
    ['Vendredi', 'Fin de semaine'],
    ['Samedi', 'Fin de semaine'],
    ['Dimanche', 'Semaine'],
    ['Fin de semaine', null],
  ])('a curfew after midnight in the row %s: the sheet names the row %s', async (name, other) => {
    await renderSchedule();
    fireEvent.click(screen.getByRole('button', { name: `Modifier, Alex, ${name}` }));
    const dialog = within(screen.getByRole('dialog'));
    const save = dialog.getByRole<HTMLButtonElement>('button', { name: 'Enregistrer' });
    const type = (field: string, value: string) =>
      fireEvent.change(dialog.getByLabelText(field), { target: { value } });
    const hint = () => dialog.queryByText(/à partir de midi/)?.textContent ?? null;

    type('Réveil', '09:00');
    type('Couvre-feu', '00:30');
    expect(save.disabled).toBe(other !== null);
    if (other === null) expect(hint()).toBeNull();
    else expect(hint()).toContain(`va dans la ligne «\u00a0${other}\u00a0»`);
    type('Couvre-feu', '12:00');
    expect([save.disabled, hint()]).toEqual([false, null]);
  });

  it('502 on save → red ErrorBanner, sheet stays open, times unchanged', async () => {
    await renderSchedule();
    engine.broken = 'actions';
    fireEvent.click(screen.getByRole('button', { name: 'Modifier, Alex, Semaine' }));
    const dialog = screen.getByRole('dialog', { name: 'Alex · Semaine' });
    fireEvent.change(within(dialog).getByLabelText('Couvre-feu'), { target: { value: '19:00' } });
    fireEvent.click(within(dialog).getByRole('button', { name: 'Enregistrer' }));

    const banner = await screen.findByRole('alert');
    expect(banner.className).toBe('error-banner');
    expect(banner.textContent).toContain(BROKEN);
    // The sheet stays open with the reason; the read view still shows engine truth.
    const save = within(dialog).getByRole<HTMLButtonElement>('button', { name: 'Enregistrer' });
    await waitFor(() => expect(save.disabled).toBe(false));
    expect(document.contains(dialog)).toBe(true);
    expect(dialog.contains(banner)).toBe(true);
    expect(screen.getByTestId('layer-Alex-weekday').textContent).toContain(
      'Couvre-feu 20 h 30 · réveil 7 h 00',
    );

    // Another sheet starts without the old refusal.
    fireEvent.click(within(dialog).getByRole('button', { name: 'Annuler' }));
    fireEvent.click(screen.getByRole('button', { name: 'Modifier, Sam, Semaine' }));
    expect(screen.queryByRole('alert')).toBeNull();
  });
});
