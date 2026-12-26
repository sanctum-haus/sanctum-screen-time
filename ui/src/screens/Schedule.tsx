/*
 * Schedule — the standing week on each child's card.
 *
 * GET /screen/schedule returns every layer the engine decides with:
 * Semaine (Mon–Thu), Vendredi, Samedi, Dimanche, Fin de semaine (only
 * when that named day is absent), Congés, Études. The row matching
 * schedule_type is marked «En vigueur». The engine reports an active
 * study block as "study"; that badge sits on Études.
 *
 * Edits post {layer, curfew, wake} to POST /screen/schedule/{target}.
 * Save → engine → refetch. A classified failure keeps the sheet open.
 */

import { useState } from 'react';
import { apiGet, apiPost } from '../api';
import { intlLocale, t } from '../i18n';
import { formatWallClock, parseLocalIso } from '../time';
import { useTruth } from '../truth';
import type {
  MemberSchedule,
  ScheduleLayer,
  ScheduleLayerId,
  ScheduleResponse,
  ScheduleWriteResponse,
} from '../types';
import { SCHEDULE_LAYERS } from '../types';
import type { MessageKey } from '../i18n';
import { ConfirmSheet } from '../components/ConfirmSheet';
import { Screen, sheetBanner } from '../components/Screen';

function layerLabel(layer: ScheduleLayerId): string {
  return t(`schedule.layer.${layer}`);
}

const LAYER_HINT: Partial<Record<ScheduleLayerId, MessageKey>> = {
  weekday: 'schedule.hint.weekday',
  weekend: 'schedule.hint.weekend',
  holiday: 'schedule.hint.holiday',
  study_mode: 'schedule.hint.study_mode',
};

function layerSlot(member: MemberSchedule, layer: ScheduleLayerId): ScheduleLayer {
  return member[layer] ?? {};
}

/** The engine's schedule_type, mapped onto a row. `study` marks Études. */
export function layerIsEffective(scheduleType: string, layer: ScheduleLayerId): boolean {
  if (scheduleType === layer) return true;
  return scheduleType === 'study' && layer === 'study_mode';
}

/** «Couvre-feu 22 h 00 · réveil 7 h 30» or «Pas défini» — pure, tested. */
export function layerLine(member: MemberSchedule, layer: ScheduleLayerId): string {
  const { curfew, wake } = layerSlot(member, layer);
  if (!curfew || !wake) return t('schedule.notSet');
  return t('schedule.times', {
    curfew: formatWallClock(curfew),
    wake: formatWallClock(wake),
  });
}

function formatStudyDate(iso: string): string {
  const [year, month, day] = iso.split('-').map(Number);
  if (!year || !month || !day) return iso;
  return new Intl.DateTimeFormat(intlLocale(), {
    day: 'numeric',
    month: 'long',
  }).format(new Date(year, month - 1, day));
}

/**
 * The hours in force, when no row of the week shows them: the engine has hours
 * of its own for a night or a layer that nobody set.
 */
export function effectiveLine(member: MemberSchedule): string | null {
  const { effective_curfew: curfew, effective_wake: wake, schedule_type: type } = member;
  if (curfew === null || wake === null) return t('kid.noCurfew');
  const row = SCHEDULE_LAYERS.find((layer) => layerIsEffective(type, layer));
  const shown = row === undefined ? {} : layerSlot(member, row);
  if (shown.curfew === curfew && shown.wake === wake) return null;
  return t('schedule.effectiveHours', {
    curfew: formatWallClock(curfew),
    wake: formatWallClock(wake),
  });
}

/**
 * Why this row exists. Study mode says «Activé» only while its date still
 * covers today. A stored switch whose date has passed is not tonight. The
 * last study night holds until noon of the next day, and the engine knows it.
 */
export function layerNote(
  member: MemberSchedule,
  layer: ScheduleLayerId,
  today = '',
): string | null {
  const parts: string[] = [];
  const hint = LAYER_HINT[layer];
  if (hint) parts.push(t(hint));
  if (layer === 'study_mode') {
    const slot = layerSlot(member, layer);
    if (slot.enabled) {
      const runs = layerIsEffective(member.schedule_type, layer);
      const expired = !runs && Boolean(slot.until && today && slot.until < today);
      if (expired) {
        parts.push(t('schedule.studyExpired'));
      } else {
        parts.push(
          slot.until
            ? t('schedule.studyUntil', { date: formatStudyDate(slot.until) })
            : t('schedule.studyOn'),
        );
      }
    }
  }
  return parts.length > 0 ? parts.join(' ') : null;
}

interface EditState {
  member: string;
  layer: ScheduleLayerId;
  curfew: string;
  wake: string;
}

/**
 * The rows of Friday, Saturday and Sunday count from midnight to midnight, so
 * the engine refuses a curfew before noon there: 00:30 in the row of Saturday
 * would close the night of Friday. This is the row that such a curfew needs.
 */
function rowForThatNight({ layer, curfew }: EditState): ScheduleLayerId | null {
  if (curfew === '' || curfew >= '12:00') return null;
  if (layer === 'sunday') return 'weekday';
  return layer === 'friday' || layer === 'saturday' ? 'weekend' : null;
}

const loadSchedule = () => apiGet<ScheduleResponse>('/screen/schedule');

export function Schedule() {
  const source = useTruth(loadSchedule);
  const [edit, setEdit] = useState<EditState | null>(null);
  const [saving, setSaving] = useState(false);
  const otherRow = edit && rowForThatNight(edit);

  function openEdit(member: string, layer: ScheduleLayerId, current: MemberSchedule): void {
    const slot = layerSlot(current, layer);
    source.clearActionError();
    setEdit({
      member,
      layer,
      curfew: slot.curfew ?? '',
      wake: slot.wake ?? '',
    });
  }

  async function save({ member, layer, curfew, wake }: EditState): Promise<void> {
    setSaving(true);
    const reply = await source.act(() =>
      apiPost<ScheduleWriteResponse>(`/screen/schedule/${encodeURIComponent(member)}`, {
        layer,
        curfew,
        wake,
      }),
    );
    setSaving(false);
    // Failure: the sheet stays open, and its banner says exactly what went wrong.
    if (reply !== null) setEdit(null);
  }

  return (
    <Screen title={t('nav.schedule')} source={source} sheetOpen={edit !== null}>
      {(schedule) => (
        <>
          <p className="schedule-intro">
            {t('schedule.intro', {
              date: new Intl.DateTimeFormat(intlLocale(), {
                weekday: 'long',
                day: 'numeric',
                month: 'long',
              }).format(parseLocalIso(`${schedule.date}T00:00:00`)),
            })}
          </p>
          {schedule.is_holiday && schedule.holiday_name !== null && (
            <p className="schedule-holiday">
              {t('schedule.holiday', { name: schedule.holiday_name })}
            </p>
          )}

          <div className="schedule-list">
            {Object.entries(schedule.schedules).map(([member, memberSchedule]) => {
              const inForce = effectiveLine(memberSchedule);
              return (
                <article className="schedule-card" key={member} data-testid={`schedule-${member}`}>
                  <h2 className="schedule-member">{member}</h2>
                  {inForce && <p className="schedule-effective">{inForce}</p>}
                  <ul className="layer-list">
                    {SCHEDULE_LAYERS.map((layer) => {
                      const effective = layerIsEffective(memberSchedule.schedule_type, layer);
                      const note = layerNote(memberSchedule, layer, schedule.date);
                      return (
                        <li
                          key={layer}
                          className={effective ? 'layer-row layer-effective' : 'layer-row'}
                          data-testid={`layer-${member}-${layer}`}
                        >
                          <span className="layer-name">
                            {layerLabel(layer)}
                            {effective && (
                              <span className="layer-badge">{t('schedule.effectiveNow')}</span>
                            )}
                          </span>
                          <span className="layer-times">{layerLine(memberSchedule, layer)}</span>
                          {note && <span className="layer-note">{note}</span>}
                          <button
                            type="button"
                            className="device-btn layer-edit"
                            aria-label={[t('schedule.edit'), member, layerLabel(layer)].join(', ')}
                            disabled={saving}
                            onClick={() => openEdit(member, layer, memberSchedule)}
                          >
                            {t('schedule.edit')}
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                </article>
              );
            })}
          </div>

          {edit && (
            <ConfirmSheet
              title={t('schedule.editTitle', { name: edit.member, layer: layerLabel(edit.layer) })}
              confirmLabel={t('schedule.save')}
              confirmDisabled={edit.curfew === '' || edit.wake === '' || otherRow !== null}
              busy={saving}
              banner={sheetBanner(source)}
              onConfirm={() => void save(edit)}
              onCancel={() => setEdit(null)}
            >
              <label className="sheet-field">
                <span>{t('schedule.curfew')}</span>
                <input
                  type="time"
                  value={edit.curfew}
                  onChange={(e) => setEdit({ ...edit, curfew: e.target.value })}
                />
              </label>
              <label className="sheet-field">
                <span>{t('schedule.wake')}</span>
                <input
                  type="time"
                  value={edit.wake}
                  onChange={(e) => setEdit({ ...edit, wake: e.target.value })}
                />
              </label>
              {(edit.curfew === '' || edit.wake === '') && (
                <p className="sheet-hint">{t('schedule.fillHint')}</p>
              )}
              {otherRow !== null && (
                <p className="sheet-hint">
                  {t('schedule.fromNoon', { layer: layerLabel(otherRow) })}
                </p>
              )}
            </ConfirmSheet>
          )}
        </>
      )}
    </Screen>
  );
}
