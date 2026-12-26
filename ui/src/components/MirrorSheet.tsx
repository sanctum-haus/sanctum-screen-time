/*
 * MirrorSheet — where did a parent copy the schedule? Asked once per child or
 * screen, for the mirror list in Settings. The engine keeps the answer.
 */

import { useState, type ReactNode } from 'react';
import { t } from '../i18n';
import { ConfirmSheet } from './ConfirmSheet';

/** The engine's word → the maker's own name, the same in every language. */
const PLATFORMS: [id: string, name: string][] = [
  ['apple_downtime', 'Apple'],
  ['nintendo', 'Nintendo'],
  ['psn', 'PlayStation'],
  ['xbox', 'Xbox'],
  ['quest_family_center', 'Meta Quest'],
  ['steam_families', 'Steam'],
];

export function platformName(platform: string): string {
  return PLATFORMS.find(([id]) => id === platform)?.[1] ?? platform;
}

export interface MirrorSheetProps {
  /** Display name of the child or screen (title only). */
  name: string;
  busy?: boolean;
  banner?: ReactNode;
  onConfirm: (platform: string) => void;
  onCancel: () => void;
}

export function MirrorSheet({ name, busy = false, banner, onConfirm, onCancel }: MirrorSheetProps) {
  const [platform, setPlatform] = useState<string | null>(null);
  return (
    <ConfirmSheet
      title={t('settings.mirrors.sheetTitle', { name })}
      confirmLabel={t('settings.mirrors.done')}
      confirmDisabled={platform === null}
      busy={busy}
      banner={banner}
      onConfirm={() => {
        if (platform !== null) onConfirm(platform);
      }}
      onCancel={onCancel}
    >
      <p className="sheet-section-label" id="mirror-where-label">
        {t('settings.mirrors.where')}
      </p>
      <div className="segment-row" role="radiogroup" aria-labelledby="mirror-where-label">
        {PLATFORMS.map(([id, label]) => (
          <button
            key={id}
            type="button"
            role="radio"
            aria-checked={platform === id}
            className={platform === id ? 'segment segment-on' : 'segment'}
            onClick={() => setPlatform(id)}
          >
            {label}
          </button>
        ))}
      </div>
    </ConfirmSheet>
  );
}
