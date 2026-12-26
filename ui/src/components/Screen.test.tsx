/*
 * The frame of a screen: what went wrong stands above the content.
 */

import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../api';
import { setLocale } from '../i18n';
import { Screen, sheetBanner, type ScreenProps } from './Screen';

beforeEach(() => setLocale('fr-CA'));
afterEach(cleanup);

function frame(change: Partial<ScreenProps<string>['source']>, sheetOpen = false) {
  const source = {
    truth: 'the last truth',
    names: new Map(),
    loadError: null,
    actionError: null,
    clearActionError: vi.fn(),
    refresh: vi.fn(async () => {}),
    ...change,
  };
  render(
    <Screen title="Maison" source={source} sheetOpen={sheetOpen}>
      {(truth) => <p>{truth}</p>}
    </Screen>,
  );
  expect(screen.getByText('the last truth')).toBeTruthy();
  return screen.queryAllByRole('alert').map((banner) => banner.textContent);
}

const OLD_VIEW = new ApiError('server', 'the view is old');
const REFUSED = new ApiError('partial', 'the TV refused');
const CUT = new ApiError('network', 'cut');

describe('the banners', () => {
  it('a refused action does not hide that the view is old', () => {
    const banners = frame({ actionError: REFUSED, loadError: OLD_VIEW });
    expect(banners).toHaveLength(2);
    expect(banners[0]).toContain('the TV refused');
    expect(banners[1]).toContain('the view is old');
  });

  it('one cut network is one banner, and its button asks again', () => {
    const [banner, ...more] = frame({ actionError: CUT, loadError: CUT });
    expect(more).toEqual([]);
    expect(banner).toContain('Réessayer');
  });

  it('after the network is back, a failed tap says that it is about the last action', () => {
    const [banner, ...more] = frame({ actionError: CUT });
    expect(more).toEqual([]);
    expect(banner).toContain('Ta dernière action :Impossible de joindre le serveur.');
  });

  it('an open sheet covers them, so it shows the newest one itself', () => {
    const both = { actionError: REFUSED, loadError: OLD_VIEW, names: new Map() };
    expect(frame(both, true)).toEqual([]);
    cleanup();
    render(sheetBanner(both));
    expect(screen.getByRole('alert').textContent).toContain('the TV refused');
    cleanup();
    render(sheetBanner({ ...both, actionError: null }));
    expect(screen.getByRole('alert').textContent).toContain('the view is old');
    expect(sheetBanner({ ...both, actionError: null, loadError: null })).toBeNull();
  });
});
