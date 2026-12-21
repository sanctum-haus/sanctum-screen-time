/*
 * Audit log → human sentences (plan Task 5):
 * «Maman a mis en pause “Tous les enfants” — 1 h — hier 18 h 02».
 *
 * Raw engine rows {ts, actor, action, target, minutes, detail} become one
 * readable line each: actor + verb + target, then the duration when the
 * action carried one, then a relative day + time. Every word goes through
 * t(); target keys resolve to display names from /screen/status.
 *
 * Pure functions — unit-tested directly.
 */

import { t, intlLocale, type MessageKey } from './i18n';
import { formatClock, formatDuration, parseLocalIso } from './time';
import type { AuditEntry, StatusResponse } from './types';

/** Engine action → sentence template. Unknown actions fall back to generic. */
const ACTION_KEYS: Record<string, MessageKey | undefined> = {
  pause: 'audit.action.pause',
  resume: 'audit.action.resume',
  block: 'audit.action.block',
  unblock: 'audit.action.unblock',
  override: 'audit.action.override',
  homework: 'audit.action.homework',
  homework_stop: 'audit.action.homework_stop',
  schedule: 'audit.action.schedule',
  slowlane: 'audit.action.slowlane',
  slowlane_lift: 'audit.action.slowlane_lift',
};

/**
 * Target key → display name, from the status roster (NO hardcoded family —
 * plan Global Constraints). Unknown targets render as their raw key.
 */
export function targetNames(status: StatusResponse | null): Record<string, string> {
  const names: Record<string, string> = {
    all: t('home.pause.allKids'),
    shared: t('devices.shared'),
  };
  if (status !== null) {
    for (const child of status.children) names[child.name] = child.name;
    for (const screenRow of status.screens) names[screenRow.key] = screenRow.name;
    for (const device of status.shared_devices) names[device.key] = device.name;
  }
  return names;
}

function sameLocalDay(a: Date, b: Date): boolean {
  return (
    a.getFullYear() === b.getFullYear() &&
    a.getMonth() === b.getMonth() &&
    a.getDate() === b.getDate()
  );
}

/** «aujourd'hui 19 h 30» / «hier 18 h 02» / «mer. 15 juill. 16 h 30». */
export function formatDayTime(iso: string, now: Date): string {
  const d = parseLocalIso(iso);
  const time = formatClock(iso);
  if (sameLocalDay(d, now)) return t('audit.when.today', { time });
  const yesterday = new Date(now);
  yesterday.setDate(yesterday.getDate() - 1);
  if (sameLocalDay(d, yesterday)) return t('audit.when.yesterday', { time });
  const day = new Intl.DateTimeFormat(intlLocale(), {
    weekday: 'short',
    day: 'numeric',
    month: 'short',
  }).format(d);
  return `${day} ${time}`;
}

function displayActor(actor: string): string {
  if (actor === 'engine' || actor === 'system') return t('audit.actor.system');
  return actor.charAt(0).toLocaleUpperCase(intlLocale()) + actor.slice(1);
}

/** One audit row as a household sentence. */
export function auditSentence(
  entry: AuditEntry,
  names: Record<string, string>,
  now: Date,
): string {
  const actor = displayActor(entry.actor);
  const target = names[entry.target] ?? entry.target;
  const key = ACTION_KEYS[entry.action];
  const main =
    key !== undefined
      ? t(key, { actor, target })
      : t('audit.action.generic', { actor, action: entry.action, target });
  const parts = [main];
  if (entry.minutes !== null) parts.push(formatDuration(entry.minutes));
  parts.push(formatDayTime(entry.ts, now));
  return parts.join(' — ');
}
