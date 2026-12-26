/*
 * The shell: 5 screens, and what a parent still has to see after a change of
 * the screen. testEngine.ts answers the requests.
 */

import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { expect, it } from 'vitest';
import { App } from './App';
import { startTestEngine } from './testEngine';

const engine = startTestEngine();

const go = (name: string) =>
  fireEvent.click(within(screen.getByRole('navigation')).getByRole('button', { name }));

it('a refusal that comes late is shown on the screen that is open now, with the names of the home', async () => {
  render(<App />);
  const sam = await screen.findByTestId('kid-card-Sam');
  let answerNow!: () => void;
  engine.gate = new Promise((resolve) => (answerNow = resolve));
  engine.state.refuses = new Set(['02:00:00:00:00:03']);
  fireEvent.click(within(sam).getByRole('button', { name: 'Dodo maintenant' }));

  go('Appareils');
  await screen.findByTestId('device-salon_tv');
  expect(screen.queryByRole('alert')).toBeNull();

  await act(async () => answerNow());
  const banner = await screen.findByRole('alert');
  expect(banner.textContent).toContain('Ta dernière action');
  expect(banner.textContent).toContain('Télé du salon · 02:00:00:00:00:03 · block_failed');

  // It stays until the parent has seen it.
  go('Accueil');
  await screen.findByTestId('kid-card-Sam');
  fireEvent.click(within(screen.getByRole('alert')).getByRole('button', { name: 'Fermer' }));
  expect(screen.queryByRole('alert')).toBeNull();
});
