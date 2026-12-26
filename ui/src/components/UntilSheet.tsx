/*
 * UntilSheet — a parent keeps one screen open until a clock time
 * ("until 1am"), instead of stacking 30-minute grants.
 * The time input posts HH:MM, which POST /screen/override accepts as `until`.
 */

import { useState, type ReactNode } from 'react';
import { t } from '../i18n';
import { formatWallClock } from '../time';
import { ConfirmSheet } from './ConfirmSheet';

const PRESETS = ['23:30', '00:30', '01:00'];

export interface UntilSheetProps {
  name: string;
  busy?: boolean;
  banner?: ReactNode;
  onConfirm: (until: string) => void;
  onCancel: () => void;
}

export function UntilSheet({ name, busy = false, banner, onConfirm, onCancel }: UntilSheetProps) {
  const [time, setTime] = useState('01:00');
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
      <p className="sheet-section-label">{t('devices.untilPresets')}</p>
      <div className="segment-row" role="group" aria-label={t('devices.untilPresets')}>
        {PRESETS.map((preset) => (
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
      <label className="sheet-field">
        <span>{t('devices.untilClock')}</span>
        <input type="time" value={time} onChange={(event) => setTime(event.target.value)} />
      </label>
    </ConfirmSheet>
  );
}
