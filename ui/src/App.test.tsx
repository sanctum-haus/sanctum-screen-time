/*
 * The shell: 5 screens, and what a parent still has to see after a change of
 * the screen. testEngine.ts answers the requests.
 */

import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { App } from './App';
import { startTestEngine } from './testEngine';

const engine = startTestEngine();

const go = (name: string) =>
  fireEvent.click(within(screen.getByRole('navigation')).getByRole('button', { name }));

/** Sam has to go to bed, and the parent looks at the devices before the TV refuses. Returns what lets it answer. */
async function leaveBeforeTheAnswer() {
  render(<App />);
  const sam = await screen.findByTestId('kid-card-Sam');
  let answerNow!: () => void;
  engine.gate = new Promise((resolve) => (answerNow = resolve));
  engine.state.refuses = new Set(['02:00:00:00:00:03']);
  fireEvent.click(within(sam).getByRole('button', { name: 'Dodo maintenant' }));
  go('Appareils');
  await screen.findByTestId('device-salon_tv');
  return () => act(async () => answerNow());
}

it('a refusal that comes late is shown on the screen that is open now, with the names of the home', async () => {
  const refuse = await leaveBeforeTheAnswer();
  expect(screen.queryByRole('alert')).toBeNull();

  await refuse();
  const banner = await screen.findByRole('alert');
  expect(banner.textContent).toContain("Une action sur un autre écran n'a pas marché :");
  expect(banner.textContent).toContain('Télé du salon · 02:00:00:00:00:03 · block_failed');

  // It stays until the parent has seen it.
  go('Accueil');
  await screen.findByTestId('kid-card-Sam');
  fireEvent.click(within(screen.getByRole('alert')).getByRole('button', { name: 'Fermer' }));
  expect(screen.queryByRole('alert')).toBeNull();
});

it('one that comes behind an open sheet is still there after the sheet', async () => {
  const refuse = await leaveBeforeTheAnswer();
  fireEvent.click(within(screen.getByTestId('device-shared')).getByRole('button', { name: "Jusqu'à…" }));
  await refuse();
  await screen.findByRole('alert');
  fireEvent.click(screen.getByRole('button', { name: 'Laisser ouvert' }));
  await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  expect(screen.getByRole('alert').textContent).toContain('Télé du salon · 02:00:00:00:00:03');
});
