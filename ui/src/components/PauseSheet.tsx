/*
 * PauseSheet — the Pause button's confirm sheet:
 * who [«Tous les enfants» / per-kid] × duration [«Souper 1 h» /
 * «Jusqu'au réveil» / «Personnalisé»]. Duration is REQUIRED — confirm
 * stays disabled until one is chosen (custom needs 1 to 1440 minutes, the
 * engine's own limits).
 *
 * Kid names come from the /screen/status roster — never hardcoded.
 */

import { useState, type ReactNode } from 'react';
import { t } from '../i18n';
import type { PauseRequest } from '../types';
import { ConfirmSheet } from './ConfirmSheet';

export interface PauseSheetProps {
  /** Roster names from /screen/status.children. */
  kids: string[];
  busy?: boolean;
  banner?: ReactNode;
  onConfirm: (request: PauseRequest) => void;
  onCancel: () => void;
}

type DurationChoice = 'dinner' | 'until_wake' | 'custom' | null;

const DINNER_MINUTES = 60;
const MAX_MINUTES = 1440;

/** What the sheet asks of the engine, or null while a choice is missing. */
export function pauseRequest(
  who: PauseRequest['who'],
  choice: DurationChoice,
  customMinutes: string,
): PauseRequest | null {
  if (choice === null) return null;
  if (choice === 'dinner') return { who, duration_minutes: DINNER_MINUTES };
  if (choice === 'until_wake') return { who, until: 'wake' };
  const minutes = Number(customMinutes);
  if (!Number.isInteger(minutes) || minutes < 1 || minutes > MAX_MINUTES) return null;
  return { who, duration_minutes: minutes };
}

export function PauseSheet({ kids, busy = false, banner, onConfirm, onCancel }: PauseSheetProps) {
  /** Null: all children. */
  const [kid, setKid] = useState<string | null>(null);
  const [choice, setChoice] = useState<DurationChoice>(null);
  const [customMinutes, setCustomMinutes] = useState<string>('');

  const request = pauseRequest(kid === null ? 'kids' : [kid], choice, customMinutes);

  const whoOptions: { id: string | null; label: string }[] = [
    { id: null, label: t('home.pause.allKids') },
    ...kids.map((name) => ({ id: name, label: name })),
  ];

  const durationOptions: { id: Exclude<DurationChoice, null>; label: string }[] = [
    { id: 'dinner', label: t('home.pause.dinner') },
    { id: 'until_wake', label: t('home.pause.untilWake') },
    { id: 'custom', label: t('home.pause.custom') },
  ];

  return (
    <ConfirmSheet
      title={t('home.pause.sheetTitle')}
      confirmLabel={t('home.pause.confirm')}
      confirmDisabled={request === null}
      danger
      busy={busy}
      banner={banner}
      onConfirm={() => {
        if (request !== null) onConfirm(request);
      }}
      onCancel={onCancel}
    >
      <p className="sheet-section-label" id="pause-who-label">
        {t('home.pause.who')}
      </p>
      <div className="segment-row" role="radiogroup" aria-labelledby="pause-who-label">
        {whoOptions.map((opt) => (
          <button
            key={opt.id ?? ''}
            type="button"
            role="radio"
            aria-checked={kid === opt.id}
            className={kid === opt.id ? 'segment segment-on' : 'segment'}
            onClick={() => setKid(opt.id)}
          >
            {opt.label}
          </button>
        ))}
      </div>
      {/* A TV cannot stop for one child only. */}
      <p className="sheet-hint">{t('home.pause.note')}</p>

      <p className="sheet-section-label" id="pause-duration-label">
        {t('home.pause.duration')}
      </p>
      <div className="segment-row" role="radiogroup" aria-labelledby="pause-duration-label">
        {durationOptions.map((opt) => (
          <button
            key={opt.id}
            type="button"
            role="radio"
            aria-checked={choice === opt.id}
            className={choice === opt.id ? 'segment segment-on' : 'segment'}
            onClick={() => setChoice(opt.id)}
          >
            {opt.label}
          </button>
        ))}
      </div>

      {choice === 'custom' && (
        <label className="sheet-custom-minutes">
          <span>{t('home.pause.customMinutes')}</span>
          <input
            type="number"
            inputMode="numeric"
            min={1}
            max={MAX_MINUTES}
            step={5}
            value={customMinutes}
            onChange={(e) => setCustomMinutes(e.target.value)}
          />
        </label>
      )}

      {request === null && <p className="sheet-hint">{t('home.pause.durationHint')}</p>}
    </ConfirmSheet>
  );
}
