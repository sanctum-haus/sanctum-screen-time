/*
 * CoverageBadges — how firmly the network can close a device, and whether the
 * firewall confirmed the block: «Coupe son accès à internet par la maison»
 * «blocage confirmé». It never sees a phone's mobile data.
 * Colors are STATUS, never decoration: confirmed --ok, all else --unknown.
 */

import type { DeviceCoverage } from '../types';
import { t } from '../i18n';

/** The engine's class in plain words. A class that is new here shows its raw name. */
export function coverageText(enforcementClass: string): string {
  switch (enforcementClass) {
    case 'hard-pause':
      return t('coverage.hardPause');
    case 'services-dns':
      return t('coverage.services');
    case 'presence-only':
      return t('coverage.presence');
    default:
      return enforcementClass;
  }
}

/**
 * What the firewall saw of a block, for all devices of one row. It looks every
 * 30 seconds, and it does not see a device that sleeps. Null: nothing to confirm.
 */
export function confirmation(devices: DeviceCoverage[]): { text: string; ok: boolean } | null {
  const closable = devices.filter((d) => d.enforcement_class === 'hard-pause');
  if (closable.length === 0) return null;
  const count = closable.filter((d) => d.last_verified_block === true).length;
  if (count === closable.length) return { text: t('coverage.confirmed'), ok: true };
  if (count === 0) return { text: t('coverage.unconfirmed'), ok: false };
  return { text: t('coverage.confirmedSome', { count, total: closable.length }), ok: false };
}

export function CoverageBadges({ devices, blocked }: { devices: DeviceCoverage[]; blocked: boolean }) {
  const classes = [...new Set(devices.map((d) => d.enforcement_class))];
  const seen = blocked ? confirmation(devices) : null;
  return (
    <span className="coverage">
      {classes.map((c) => (
        <span key={c} className="coverage-badge">
          {coverageText(c)}
        </span>
      ))}
      {seen && (
        <span className={seen.ok ? 'coverage-badge coverage-ok' : 'coverage-badge'}>{seen.text}</span>
      )}
    </span>
  );
}
