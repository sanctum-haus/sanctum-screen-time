/*
 * PauseSheet — the Pause button's confirm sheet (plan Task 3):
 * who [«Tous les enfants» / per-kid] × duration [«Souper 1 h» /
 * «Jusqu'au réveil» / «Personnalisé»]. Duration is REQUIRED — confirm
 * stays disabled until one is chosen (custom needs a positive integer).
 *
 * Kid names come from the /screen/status roster — never hardcoded.
 */

import { useState } from 'react';
import { t } from '../i18n';
import { ConfirmSheet } from './ConfirmSheet';

export type PauseDuration = { kind: 'minutes'; minutes: number } | { kind: 'until_wake' };

export interface PauseSelection {
  /** 'all' or a kid name from the roster. */
  target: string;
  duration: PauseDuration;
}

export interface PauseSheetProps {
  /** Roster names from /screen/status.children. */
  kids: string[];
  busy?: boolean;
  onConfirm: (selection: PauseSelection) => void;
  onCancel: () => void;
}

type DurationChoice = 'dinner' | 'until_wake' | 'custom' | null;

const DINNER_MINUTES = 60;

/** Resolve the sheet state into a selection, or null while incomplete. */
export function resolveSelection(
  target: string,
  choice: DurationChoice,
  customMinutes: string,
): PauseSelection | null {
  if (choice === null) return null;
  if (choice === 'dinner') return { target, duration: { kind: 'minutes', minutes: DINNER_MINUTES } };
  if (choice === 'until_wake') return { target, duration: { kind: 'until_wake' } };
  const minutes = Number(customMinutes);
  if (!Number.isInteger(minutes) || minutes < 1) return null;
  return { target, duration: { kind: 'minutes', minutes } };
}

export function PauseSheet({ kids, busy = false, onConfirm, onCancel }: PauseSheetProps) {
  const [target, setTarget] = useState<string>('all');
  const [choice, setChoice] = useState<DurationChoice>(null);
  const [customMinutes, setCustomMinutes] = useState<string>('');

  const selection = resolveSelection(target, choice, customMinutes);

  const whoOptions: { id: string; label: string }[] = [
    { id: 'all', label: t('home.pause.allKids') },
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
      confirmDisabled={selection === null}
      danger
      busy={busy}
      onConfirm={() => {
        if (selection !== null) onConfirm(selection);
      }}
      onCancel={onCancel}
    >
      <p className="sheet-section-label" id="pause-who-label">
        {t('home.pause.who')}
      </p>
      <div className="segment-row" role="radiogroup" aria-labelledby="pause-who-label">
        {whoOptions.map((opt) => (
          <button
            key={opt.id}
            type="button"
            role="radio"
            aria-checked={target === opt.id}
            className={target === opt.id ? 'segment segment-on' : 'segment'}
            onClick={() => setTarget(opt.id)}
          >
            {opt.label}
          </button>
        ))}
      </div>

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
            step={5}
            value={customMinutes}
            onChange={(e) => setCustomMinutes(e.target.value)}
          />
        </label>
      )}

      {selection === null && <p className="sheet-hint">{t('home.pause.durationHint')}</p>}
    </ConfirmSheet>
  );
}
