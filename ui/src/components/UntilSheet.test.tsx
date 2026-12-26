/*
 * The sheet «Jusqu'à…»: it offers only hours that the engine takes. An end more
 * than 10 hours away is refused, so in the morning «Ce soir» is too far.
 */

import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';
import { setLocale } from '../i18n';
import { UntilSheet } from './UntilSheet';

beforeEach(() => setLocale('fr-CA'));
afterEach(cleanup);

describe('UntilSheet', () => {
  it.each([
    ['2026-07-17T20:45:00', ['23 h 30', '0 h 30', '1 h 00'], '01:00'],
    ['2026-07-18T15:00:00', ['23 h 30', '0 h 30', '1 h 00'], '01:00'],
    ['2026-07-18T14:00:00', ['23 h 30'], '23:30'],
    ['2026-07-18T12:00:00', [], ''],
    ['2026-07-18T23:45:00', ['0 h 30', '1 h 00'], '01:00'],
    ['2026-07-19T00:45:00', ['1 h 00'], '01:00'],
  ])('at %s it offers %j', (now, offered, chosen) => {
    render(<UntilSheet name="Télé" now={new Date(now)} onConfirm={() => {}} onCancel={() => {}} />);
    const ready = screen.queryByRole('group', { name: 'Ce soir' });
    expect([...(ready?.querySelectorAll('button') ?? [])].map((b) => b.textContent)).toEqual(offered);
    expect(screen.queryByText('Ce soir') === null).toBe(offered.length === 0);
    expect(screen.getByLabelText<HTMLInputElement>('Ou choisir une heure').value).toBe(chosen);
    const confirm = screen.getByRole<HTMLButtonElement>('button', { name: 'Laisser ouvert' });
    expect(confirm.disabled).toBe(chosen === '');
  });
});
