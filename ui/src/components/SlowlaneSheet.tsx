/*
 * SlowlaneSheet — confirm sheet for the slow-lane action:
 * speed (Mbit/s) × duration. Duration is REQUIRED — nothing indefinite
 * exists in v4; confirm stays disabled until one is chosen.
 */

import { useState, type ReactNode } from 'react';
import { t } from '../i18n';
import { ConfirmSheet } from './ConfirmSheet';

export interface SlowlaneSelection {
  mbit: number;
  duration_minutes: number;
}

const MBIT_OPTIONS = [1, 5, 10] as const;
const DEFAULT_MBIT = 5;

const DURATION_OPTIONS: { minutes: number; labelKey: 'slowlane.d30' | 'slowlane.d60' | 'slowlane.d120' }[] = [
  { minutes: 30, labelKey: 'slowlane.d30' },
  { minutes: 60, labelKey: 'slowlane.d60' },
  { minutes: 120, labelKey: 'slowlane.d120' },
];

/** Resolve the sheet state into a selection, or null while incomplete. */
export function resolveSlowlane(mbit: number, minutes: number | null): SlowlaneSelection | null {
  if (minutes === null) return null;
  return { mbit, duration_minutes: minutes };
}

export interface SlowlaneSheetProps {
  /** Display name of the device row (title only — target is the caller's). */
  name: string;
  busy?: boolean;
  banner?: ReactNode;
  onConfirm: (selection: SlowlaneSelection) => void;
  onCancel: () => void;
}

export function SlowlaneSheet({ name, busy = false, banner, onConfirm, onCancel }: SlowlaneSheetProps) {
  const [mbit, setMbit] = useState<number>(DEFAULT_MBIT);
  const [minutes, setMinutes] = useState<number | null>(null);

  const selection = resolveSlowlane(mbit, minutes);

  return (
    <ConfirmSheet
      title={t('slowlane.sheetTitle', { name })}
      confirmLabel={t('slowlane.confirm')}
      confirmDisabled={selection === null}
      busy={busy}
      banner={banner}
      onConfirm={() => {
        if (selection !== null) onConfirm(selection);
      }}
      onCancel={onCancel}
    >
      <p className="sheet-section-label" id="slowlane-speed-label">
        {t('slowlane.speed')}
      </p>
      <div className="segment-row" role="radiogroup" aria-labelledby="slowlane-speed-label">
        {MBIT_OPTIONS.map((option) => (
          <button
            key={option}
            type="button"
            role="radio"
            aria-checked={mbit === option}
            className={mbit === option ? 'segment segment-on' : 'segment'}
            onClick={() => setMbit(option)}
          >
            {t('slowlane.mbit', { mbit: option })}
          </button>
        ))}
      </div>

      <p className="sheet-section-label" id="slowlane-duration-label">
        {t('slowlane.duration')}
      </p>
      <div className="segment-row" role="radiogroup" aria-labelledby="slowlane-duration-label">
        {DURATION_OPTIONS.map((option) => (
          <button
            key={option.minutes}
            type="button"
            role="radio"
            aria-checked={minutes === option.minutes}
            className={minutes === option.minutes ? 'segment segment-on' : 'segment'}
            onClick={() => setMinutes(option.minutes)}
          >
            {t(option.labelKey)}
          </button>
        ))}
      </div>

      {selection === null && <p className="sheet-hint">{t('slowlane.hint')}</p>}
    </ConfirmSheet>
  );
}
