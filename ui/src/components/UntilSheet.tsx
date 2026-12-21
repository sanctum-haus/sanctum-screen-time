/*
 * UntilSheet — a parent keeps one screen open until a clock time
 * ("until 1am"), instead of stacking 30-minute grants.
 * The time input posts HH:MM, which POST /screen/override accepts as `until`.
 */

import { useState } from 'react';
import { t } from '../i18n';
import { ConfirmSheet } from './ConfirmSheet';

const PRESETS = ['23:30', '00:30', '01:00'];

export interface UntilSheetProps {
  name: string;
  busy?: boolean;
  onConfirm: (until: string) => void;
  onCancel: () => void;
}

export function UntilSheet({ name, busy = false, onConfirm, onCancel }: UntilSheetProps) {
  const [time, setTime] = useState('01:00');
  return (
    <ConfirmSheet
      title={t('devices.untilTitle', { name })}
      confirmLabel={t('devices.untilConfirm')}
      confirmDisabled={time.length < 4}
      busy={busy}
      onConfirm={() => onConfirm(time)}
      onCancel={onCancel}
    >
      <p className="sheet-section-label">{t('devices.untilPresets')}</p>
      <div className="until-presets" role="group" aria-label={t('devices.untilPresets')}>
        {PRESETS.map((preset) => (
          <button
            key={preset}
            type="button"
            className="device-btn"
            aria-pressed={time === preset}
            onClick={() => setTime(preset)}
          >
            {preset}
          </button>
        ))}
      </div>
      <label className="sheet-section-label" htmlFor="until-clock">
        {t('devices.untilClock')}
        <input
          id="until-clock"
          type="time"
          value={time}
          onChange={(event) => setTime(event.target.value)}
        />
      </label>
    </ConfirmSheet>
  );
}
