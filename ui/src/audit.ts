/*
 * The engine's log, in the words of a home. Two short lines per request:
 *
 *   Pause · Tous les enfants · 1 h
 *   hier 18 h 02 · un parent
 *
 * The first line says what was asked, the second when, by whom, and whether
 * the engine said no. A refused request stands in the log too, so the first
 * line never claims that something happened.
 *
 * Pure functions — unit-tested directly.
 */

import { t, type MessageKey } from './i18n';
import type { Names } from './names';
import { formatDayTime, formatDuration, formatWallClock } from './time';
import { SCHEDULE_LAYERS, type AuditEntry } from './types';
import { platformName } from './components/MirrorSheet';

/** The request's body. The engine cuts it after 300 characters, and then it is empty here. */
type Body = Record<string, unknown>;

function parse(json: string | null): unknown {
  if (json === null) return null;
  try {
    return JSON.parse(json);
  } catch {
    return null;
  }
}

function bodyOf(entry: AuditEntry): Body {
  const body = parse(entry.summary);
  return typeof body === 'object' && body !== null && !Array.isArray(body) ? (body as Body) : {};
}

const text = (value: unknown) => (typeof value === 'string' && value !== '' ? value : null);
const duration = (value: unknown) => (typeof value === 'number' ? formatDuration(value) : null);

function pauseEnd(body: Body): string | null {
  return body.until === 'wake' ? t('audit.untilWake') : duration(body.duration_minutes);
}

/**
 * The app sends "HH:MM", or a full date of the engine's clock. A refused
 * request stands in the log too, so an hour can be any text: it stays as it is.
 */
function clock(value: string): string {
  const hm = /^\d{4}-\d\d-\d\dT/.test(value) ? value.slice(11, 16) : value;
  return /^([01]\d|2[0-3]):[0-5]\d$/.test(hm) ? formatWallClock(hm) : value;
}

function grant(body: Body): string | null {
  const until = text(body.until);
  return until === null ? duration(body.minutes) : t('hold.until', { time: clock(until) });
}

function hours(body: Body): (string | null)[] {
  const layer = SCHEDULE_LAYERS.find((id) => id === body.layer);
  const curfew = text(body.curfew);
  const wake = text(body.wake);
  return [
    layer ? t(`schedule.layer.${layer}`) : null,
    curfew && wake ? t('schedule.times', { curfew: clock(curfew), wake: clock(wake) }) : null,
  ];
}

interface Action {
  what: MessageKey;
  details?: (body: Body) => (string | null)[];
}

const ACTIONS: Record<string, Action> = {
  'POST /screen/pause': { what: 'audit.what.pause', details: (b) => [pauseEnd(b)] },
  'POST /screen/resume': { what: 'audit.what.resume' },
  'POST /screen/block': { what: 'audit.what.block', details: (b) => [duration(b.minutes)] },
  'POST /screen/unblock': { what: 'audit.what.unblock' },
  'POST /screen/override': { what: 'audit.what.override', details: (b) => [grant(b)] },
  'POST /screen/homework': { what: 'audit.what.homework', details: (b) => [duration(b.minutes)] },
  'POST /screen/schedule/': { what: 'audit.what.schedule', details: hours },
  'POST /screen/slowlane': {
    what: 'audit.what.slowlane',
    details: (b) => [
      typeof b.mbit === 'number' ? t('slowlane.mbit', { mbit: b.mbit }) : null,
      duration(b.duration_minutes),
    ],
  },
  'DELETE /screen/slowlane/': { what: 'audit.what.slowlaneEnd' },
  'POST /screen/mirror/': {
    what: 'audit.what.mirror',
    details: (b) => [typeof b.platform === 'string' ? platformName(b.platform) : null],
  },
  'POST /screen/holidays': { what: 'audit.what.holidayAdd', details: (b) => [text(b.name)] },
  'DELETE /screen/holidays/': { what: 'audit.what.holidayRemove' },
  'POST /screen/reload': { what: 'audit.what.reload' },
};

function actionOf(entry: AuditEntry, body: Body): Action | undefined {
  if (entry.path === '/screen/homework' && body.action === 'stop') {
    return { what: 'audit.what.homeworkStop' };
  }
  // The last part of some paths is the target: /screen/schedule/<child>.
  const [, first, second, rest] = entry.path.split('/');
  const route = `${entry.method} /${first}/${second}`;
  return ACTIONS[rest === undefined ? route : `${route}/`];
}

/** `kids`, a key, or a JSON list of names → the home's own names. */
function targetText(target: string | null, names: Names): string | null {
  if (target === null) return null;
  const list = target.startsWith('[') ? parse(target) : null;
  const keys = Array.isArray(list) ? list.map(String) : [target];
  return keys.map((key) => names.get(key) ?? key).join(', ');
}

/** «Pause · Tous les enfants · 1 h». A route that is new here shows itself. */
export function auditWhat(entry: AuditEntry, names: Names): string {
  const body = bodyOf(entry);
  const action = actionOf(entry, body);
  const parts = action
    ? [t(action.what), targetText(entry.target, names), ...(action.details?.(body) ?? [])]
    : [`${entry.method} ${entry.path}`];
  return parts.filter((part) => part !== null).join(' · ');
}

function actorText(actor: string): string {
  const [kind, who = ''] = actor.split(/:(.*)/s);
  switch (kind) {
    case 'parent':
      return t('audit.actor.parent');
    case 'loopback':
      return t('audit.actor.server');
    case 'unknown':
      return t('audit.actor.unknown');
    case 'forwarded':
      return t('audit.actor.unknownAt', { from: who });
    default:
      return who || actor; // `kid:<name>` and `agent:<device>` carry a name
  }
}

function resultText(status: number): string | null {
  if (status >= 500) return t('audit.result.failed');
  if (status >= 400) return t('audit.result.refused');
  return status === 207 ? t('audit.result.partly') : null;
}

/** «hier 18 h 02 · un parent · refusé» */
export function auditWhen(entry: AuditEntry, now: Date): string {
  return [formatDayTime(entry.ts, now), actorText(entry.actor), resultText(entry.status)]
    .filter((part) => part !== null)
    .join(' · ');
}
