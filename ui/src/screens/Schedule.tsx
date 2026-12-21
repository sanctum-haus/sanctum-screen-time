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

import { useCallback, useEffect, useState } from 'react';
import { ApiError, apiGet, apiPost } from '../api';
import { intlLocale, t } from '../i18n';
import { formatWallClock, parseLocalIso } from '../time';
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
import { ErrorBanner } from '../components/ErrorBanner';

function asApiError(err: unknown): ApiError {
  if (err instanceof ApiError) return err;
  return new ApiError('network', String(err), { cause: err });
}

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
 * Why this row exists. Study mode says «Activé» only while its date still
 * covers today. A stored switch whose date has passed is not tonight.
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
      const expired = Boolean(slot.until && today && slot.until < today);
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

export function Schedule() {
  const [schedule, setSchedule] = useState<ScheduleResponse | null>(null);
  const [loadError, setLoadError] = useState<ApiError | null>(null);
  const [actionError, setActionError] = useState<ApiError | null>(null);
  const [edit, setEdit] = useState<EditState | null>(null);
  const [saving, setSaving] = useState(false);

  const refresh = useCallback(async () => {
    setSchedule(await apiGet<ScheduleResponse>('/screen/schedule'));
    setLoadError(null);
  }, []);

  useEffect(() => {
    refresh().catch((err) => setLoadError(asApiError(err)));
  }, [refresh]);

  function openEdit(member: string, layer: ScheduleLayerId, current: MemberSchedule): void {
    const slot = layerSlot(current, layer);
    setEdit({
      member,
      layer,
      curfew: slot.curfew ?? '',
      wake: slot.wake ?? '',
    });
  }

  async function save(): Promise<void> {
    if (edit === null || edit.curfew === '' || edit.wake === '') return;
    setSaving(true);
    setActionError(null);
    try {
      await apiPost<ScheduleWriteResponse>(`/screen/schedule/${encodeURIComponent(edit.member)}`, {
        layer: edit.layer,
        curfew: edit.curfew,
        wake: edit.wake,
      });
    } catch (err) {
      // Failure: sheet stays open, banner says exactly what went wrong.
      setActionError(asApiError(err));
      setSaving(false);
      return;
    }
    try {
      await refresh(); // engine truth replaces the local view
    } catch (err) {
      setActionError(asApiError(err));
    }
    setSaving(false);
    setEdit(null);
  }

  if (loadError && schedule === null) {
    return (
      <section className="screen">
        <h1 className="screen-title">{t('nav.schedule')}</h1>
        <ErrorBanner
          error={loadError}
          onRetry={() => refresh().catch((e) => setLoadError(asApiError(e)))}
        />
      </section>
    );
  }

  if (schedule === null) {
    return (
      <section className="screen">
        <h1 className="screen-title">{t('nav.schedule')}</h1>
        <p className="screen-placeholder">{t('common.loading')}</p>
      </section>
    );
  }

  const todayLine = t('schedule.intro', {
    date: new Intl.DateTimeFormat(intlLocale(), {
      weekday: 'long',
      day: 'numeric',
      month: 'long',
    }).format(parseLocalIso(`${schedule.date}T00:00:00`)),
  });

  return (
    <section className="screen">
      <h1 className="screen-title">{t('nav.schedule')}</h1>
      <p className="schedule-intro">{todayLine}</p>
      {schedule.is_holiday && schedule.holiday_name !== null && (
        <p className="schedule-holiday">{t('schedule.holiday', { name: schedule.holiday_name })}</p>
      )}

      {actionError && <ErrorBanner error={actionError} onDismiss={() => setActionError(null)} />}

      <div className="schedule-list">
        {Object.entries(schedule.schedules).map(([member, memberSchedule]) => (
          <article className="schedule-card" key={member} data-testid={`schedule-${member}`}>
            <h2 className="schedule-member">{member}</h2>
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
                      {effective && <span className="layer-badge">{t('schedule.effectiveNow')}</span>}
                    </span>
                    <span className="layer-times">{layerLine(memberSchedule, layer)}</span>
                    {note && <span className="layer-note">{note}</span>}
                    <button
                      type="button"
                      className="device-btn layer-edit"
                      aria-label={`${t('schedule.edit')} — ${member} — ${layerLabel(layer)}`}
                      onClick={() => openEdit(member, layer, memberSchedule)}
                    >
                      {t('schedule.edit')}
                    </button>
                  </li>
                );
              })}
            </ul>
          </article>
        ))}
      </div>

      {edit && (
        <ConfirmSheet
          title={t('schedule.editTitle', { name: edit.member, layer: layerLabel(edit.layer) })}
          confirmLabel={t('schedule.save')}
          confirmDisabled={edit.curfew === '' || edit.wake === ''}
          busy={saving}
          onConfirm={() => void save()}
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
        </ConfirmSheet>
      )}
    </section>
  );
}
