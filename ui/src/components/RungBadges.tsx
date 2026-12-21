/*
 * RungBadges — enforcement-ladder coverage for one device (plan Task 4):
 * réseau ✓ / miroir ✓|⚠︎ périmé / agent ✓|—. Colors are STATUS, never
 * decoration: ok --ok, stale --warn, missing/unknown --unknown.
 */

import type { DeviceCoverage, RungState } from '../types';
import { t } from '../i18n';

const GLYPHS: Record<RungState, string> = {
  ok: '✓',
  stale: '⚠︎',
  missing: '—',
  unknown: '?',
};

/** «réseau ✓» / «miroir ⚠︎ périmé» / «agent —» — exported pure for tests. */
export function rungText(rung: 'network' | 'mirror' | 'agent', state: RungState): string {
  const label = t(`rung.${rung}`);
  const glyph = GLYPHS[state];
  return state === 'stale' ? `${label} ${glyph} ${t('rung.stale')}` : `${label} ${glyph}`;
}

const RUNGS = ['network', 'mirror', 'agent'] as const;

export function RungBadges({ coverage }: { coverage: DeviceCoverage }) {
  return (
    <span className="rungs">
      {RUNGS.map((rung) => {
        const state = coverage[rung];
        return (
          <span
            key={rung}
            className={`rung rung-${state}`}
            aria-label={`${t(`rung.${rung}`)} — ${t(`rung.state.${state}`)}`}
          >
            {rungText(rung, state)}
          </span>
        );
      })}
    </span>
  );
}
