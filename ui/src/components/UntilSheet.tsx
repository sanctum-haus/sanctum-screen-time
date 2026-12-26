/*
 * UntilSheet — a parent keeps one screen open until a clock time
 * ("until 1am"), instead of stacking 30-minute grants.
 * The time input posts HH:MM, which POST /screen/override accepts as `until`.
 */

import { useState, type ReactNode } from 'react';
import { t } from '../i18n';
import { formatWallClock, nextAt } from '../time';
import { ConfirmSheet } from './ConfirmSheet';

const PRESETS = ['23:30', '00:30', '01:00'];

/**
 * The engine refuses an end that is further away. A home can change that limit,
 * so an hour that a parent types always goes to the engine.
 */
const HOURS_AHEAD = 10;

function presetsAt(now: Date): string[] {
  return PRESETS.filter((hm) => nextAt(hm, now).getTime() - now.getTime() <= HOURS_AHEAD * 3_600_000);
}

export interface UntilSheetProps {
  name: string;
  /** The engine's clock. */
  now: Date;
  busy?: boolean;
  banner?: ReactNode;
  onConfirm: (until: string) => void;
  onCancel: () => void;
}

export function UntilSheet({ name, now, busy = false, banner, onConfirm, onCancel }: UntilSheetProps) {
  const presets = presetsAt(now);
  const [time, setTime] = useState(presets.at(-1) ?? '');
  return (
    <ConfirmSheet
      title={t('devices.untilTitle', { name })}
      confirmLabel={t('devices.untilConfirm')}
      confirmDisabled={time.length < 4}
      busy={busy}
      banner={banner}
      onConfirm={() => onConfirm(time)}
      onCancel={onCancel}
    >
      {presets.length > 0 && (
        <>
          <p className="sheet-section-label">{t('devices.untilPresets')}</p>
          <div className="segment-row" role="group" aria-label={t('devices.untilPresets')}>
            {presets.map((preset) => (
              <button
                key={preset}
                type="button"
                className={time === preset ? 'segment segment-on' : 'segment'}
                aria-pressed={time === preset}
                onClick={() => setTime(preset)}
              >
                {formatWallClock(preset)}
              </button>
            ))}
          </div>
        </>
      )}
      <label className="sheet-field">
        <span>{t('devices.untilClock')}</span>
        <input type="time" value={time} onChange={(event) => setTime(event.target.value)} />
      </label>
    </ConfirmSheet>
  );
}
