/*
 * Every sheet stands on ConfirmSheet, so its keyboard is proven here once.
 */

import { cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, expect, it } from 'vitest';
import { useState } from 'react';
import { setLocale } from '../i18n';
import { ConfirmSheet } from './ConfirmSheet';

beforeEach(() => setLocale('fr-CA'));
afterEach(cleanup);

function House({ ready = true }: { ready?: boolean }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <button onClick={() => setOpen(true)}>Pause</button>
      {open && (
        <ConfirmSheet
          title="Pause"
          confirmLabel="Oui"
          confirmDisabled={!ready}
          onConfirm={() => {}}
          onCancel={() => setOpen(false)}
        >
          <input aria-label="Durée" />
        </ConfirmSheet>
      )}
      <button>Behind</button>
    </>
  );
}

const button = (name: string) => screen.getByRole('button', { name });

function open(ready = true) {
  render(<House ready={ready} />);
  button('Pause').focus();
  fireEvent.click(button('Pause'));
  expect(document.activeElement).toBe(screen.getByRole('dialog'));
}

/** jsdom does not move the focus. What the sheet leaves alone is the browser's own step. */
const tab = (shiftKey = false) => fireEvent.keyDown(document.activeElement!, { key: 'Tab', shiftKey });

it('Tab stays in the sheet, in both directions', () => {
  open();
  tab(true);
  expect(document.activeElement).toBe(button('Oui'));
  tab();
  expect(document.activeElement).toBe(screen.getByLabelText('Durée'));
  expect(tab()).toBe(true); // in the middle the browser does the step
  tab(true);
  expect(document.activeElement).toBe(button('Oui'));

  button('Behind').focus(); // a finger or a screen reader got out
  tab();
  expect(document.activeElement).toBe(screen.getByLabelText('Durée'));
});

it('a button that is not ready is no stop', () => {
  open(false);
  tab(true);
  expect(document.activeElement).toBe(button('Annuler'));
});

it('Escape closes it, and the focus goes back to the button that opened it', () => {
  open();
  fireEvent.keyDown(window, { key: 'Escape' });
  expect(screen.queryByRole('dialog')).toBeNull();
  expect(document.activeElement).toBe(button('Pause'));
});
