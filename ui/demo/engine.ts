/*
 * The demo engine: one recorded evening of an invented family, and the real
 * engine's rules for the taps of a parent.
 *
 * All values at rest come from ../contract/engine.json, which the real engine
 * wrote. engine.test.ts plays the recorded evening on this file and wants the
 * same answers back, so the demo cannot speak a language of its own.
 *
 * The clock stands still at Friday, July 17, 20:45. No pause ends by itself,
 * and no curfew starts. Two runs give the same bytes, in every time zone.
 *
 * Node runs this file directly (type stripping), so it holds erasable
 * TypeScript only: no enums, no namespaces, no parameter properties.
 */

import recorded from '../contract/engine.json' with { type: 'json' };
import type {
  AuditEntry,
  AuditResponse,
  CoverageResponse,
  Failure,
  HoldFields,
  HomeworkResponse,
  HomeworkStatusResponse,
  LimitsResponse,
  MemberSchedule,
  Mirror,
  MirrorResponse,
  MutationResponse,
  PauseResponse,
  ResumeResponse,
  ScheduleLayer,
  ScheduleLayerId,
  ScheduleResponse,
  ScheduleWriteResponse,
  Slowlane,
  SlowlaneResponse,
  StatusResponse,
} from '../src/types';

// ── The recorded evening ────────────────────────────────────────

type Schedule = Partial<Record<ScheduleLayerId, ScheduleLayer>>;

interface Device {
  mac: string;
  name: string;
}

interface Home {
  family: Record<string, { role: string; schedule?: Schedule; personal_devices: Device[] }>;
  shared_devices: Record<string, Device>;
  screens: Record<string, { schedule: Schedule; macs: string[] }>;
}

const HOME = recorded.home as unknown as Home;
const AT_REST = recorded.exchanges;
const LIMITS: Record<string, LimitsResponse> = {
  Alex: AT_REST.limits_alex.reply,
  Sam: AT_REST.limits_sam.reply,
};

/** The settings name the devices of a child and the shared ones. Those of a screen have no name of their own. */
const DEVICES = [
  ...Object.values(HOME.family).flatMap((member) => member.personal_devices),
  ...Object.values(HOME.shared_devices),
];

const SCREENS = Object.keys(HOME.screens);
/** Homework time closes services on these, not on the child's own devices. */
const HOMEWORK_TARGETS = ['shared', ...SCREENS];
const CHILDREN = Object.keys(HOME.family).filter((name) => HOME.family[name]?.role === 'child');

// ── The clock ───────────────────────────────────────────────────

/** `2026-07-17T20:45:00.250000`: local time, as Python writes it. */
export const CLOCK: string = recorded.clock;
const NOW = new Date(CLOCK);
const TODAY = CLOCK.slice(0, 10);
const TIME = CLOCK.slice(11, 16);

function iso(d: Date): string {
  const p = (n: number, width = 2) => String(n).padStart(width, '0');
  const ms = d.getMilliseconds();
  return (
    `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}` +
    `T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}` +
    (ms === 0 ? '' : `.${p(ms, 3)}000`)
  );
}

function later(minutes: number): string {
  return iso(new Date(NOW.getTime() + minutes * 60_000));
}

/** The next moment at which a clock shows this time. */
function next(time: string): string {
  const [hour = 0, minute = 0] = time.split(':').map(Number);
  const d = new Date(NOW);
  d.setHours(hour, minute, 0, 0);
  if (d.getTime() <= NOW.getTime()) d.setDate(d.getDate() + 1);
  return iso(d);
}

function minutesUntil(moment: string): number {
  return (new Date(moment).getTime() - NOW.getTime()) / 60_000;
}

// ── State ───────────────────────────────────────────────────────

type HoldKind = 'manual' | 'pause';

interface Held {
  since: string;
  until: string;
  reason: string | null;
}

export interface DemoState {
  holds: Record<string, Partial<Record<HoldKind, Held>>>;
  /** Targets whose devices the firewall keeps closed. */
  closed: Set<string>;
  overrides: Record<string, string>;
  slow: Record<string, Slowlane>;
  homework: Record<string, string>;
  schedules: Record<string, Schedule>;
  /** `hours` is the schedule that a parent copied, as text. */
  mirrors: Record<string, { platform: string; configured_at: string | null; hours: string | null }>;
  audit: AuditEntry[];
  /** Devices that do not obey. */
  refuses: Set<string>;
  /** False: a firewall that cannot throttle. */
  slowLane: boolean;
}

export function makeDemoState(): DemoState {
  const status: StatusResponse = AT_REST.status_at_rest.reply;
  const state: DemoState = {
    holds: {},
    closed: new Set(),
    overrides: {},
    slow: {},
    homework: {},
    schedules: {},
    mirrors: {},
    audit: structuredClone(AT_REST.audit_at_rest.reply.entries),
    refuses: new Set(),
    slowLane: true,
  };
  for (const name of CHILDREN) state.schedules[name] = structuredClone(HOME.family[name]?.schedule ?? {});
  for (const key of SCREENS) state.schedules[key] = structuredClone(HOME.screens[key]?.schedule ?? {});
  for (const row of [...status.children, ...status.screens]) {
    const target = 'key' in row ? row.key : row.name;
    if (row.mirror) {
      state.mirrors[target] = {
        platform: row.mirror.platform,
        configured_at: row.mirror.configured_at,
        hours: row.mirror.stale ? null : JSON.stringify(state.schedules[target]),
      };
    }
    if ('blocked' in row && row.blocked) {
      state.closed.add(target);
      state.holds[target] = {
        manual: {
          since: row.held_since ?? CLOCK,
          until: row.hold_expires_at ?? CLOCK,
          reason: row.hold_reason,
        },
      };
    }
  }
  return state;
}

// ── Schedules of this Friday evening ────────────────────────────

interface Hours {
  curfew: string;
  wake: string;
  type: string;
}

function hoursOf(layer: ScheduleLayer, type: string): Hours {
  return { curfew: layer.curfew ?? '21:30', wake: layer.wake ?? '07:00', type };
}

function isSet(layer: ScheduleLayer | undefined): layer is ScheduleLayer {
  return Boolean(layer?.curfew && layer.wake);
}

/** `sunday` is its morning: the night of Saturday ends then. */
function hoursOn(schedule: Schedule, day: 'friday' | 'saturday' | 'sunday'): Hours {
  const study = schedule.study_mode;
  if (study?.enabled && (!study.until || study.until >= TODAY)) return hoursOf(study, 'study');
  const named = schedule[day];
  if (isSet(named)) return hoursOf(named, day);
  if (schedule.weekend) return hoursOf(schedule.weekend, 'weekend');
  return hoursOf(schedule.weekday ?? {}, 'weekday');
}

/** The days that a pause of this evening can reach: it has 24 hours at most. */
const DAYS: Record<number, 'friday' | 'saturday' | 'sunday'> = { 5: 'friday', 6: 'saturday', 0: 'sunday' };

function curfewRuns(schedule: Schedule, at: Date): boolean {
  const { curfew, wake } = hoursOn(schedule, DAYS[at.getDay()] ?? 'sunday');
  const time = iso(at).slice(11, 16);
  return curfew > wake ? time >= curfew || time < wake : time >= curfew && time < wake;
}

/**
 * A hold that ends in a curfew: the moment when the devices open. The shared ones wait for the last child.
 * Null when more time runs past the end of the hold.
 */
function thenCurfewUntil(state: DemoState, target: string, end: string): string | null {
  if (new Date(state.overrides[target] ?? end) > new Date(end)) return null;
  const closing = (target === 'shared' ? CHILDREN : [target]).map((name) => state.schedules[name] ?? {});
  const at = new Date(end);
  at.setSeconds(0, 0);
  const closed = () => closing.some((schedule) => curfewRuns(schedule, at));
  if (!closed()) return null;
  while (closed()) at.setMinutes(at.getMinutes() + 1);
  return iso(at);
}

function nextWake(state: DemoState, target: string): string {
  if (target === 'shared') return CHILDREN.map((name) => nextWake(state, name)).sort().at(-1) ?? CLOCK;
  const schedule = state.schedules[target] ?? {};
  const today = hoursOn(schedule, 'friday').wake;
  return next(today > TIME ? today : hoursOn(schedule, 'saturday').wake);
}

function hoursFields(state: DemoState, target: string) {
  const schedule = state.schedules[target] ?? {};
  const { curfew, type } = hoursOn(schedule, 'friday');
  const opens = nextWake(state, target);
  return {
    curfew,
    // The curfew of this evening ends in the morning, so at the hour of Saturday.
    wake: opens.slice(11, 16),
    next_wake: opens,
    schedule_type: type,
    curfew_active: curfewRuns(schedule, NOW),
    minutes_until_curfew: curfew > TIME ? Math.round(minutesUntil(next(curfew)) * 10) / 10 : 0,
  };
}

// ── What the app reads ──────────────────────────────────────────

function holdFields(state: DemoState, target: string): HoldFields {
  const holds = state.holds[target] ?? {};
  const kind = holds.manual ? 'manual' : holds.pause ? 'pause' : null;
  const held = kind === null ? undefined : holds[kind];
  return {
    hold_kind: kind,
    held_by: held ? 'parent' : null,
    held_since: held?.since ?? null,
    hold_expires_at: held?.until ?? null,
    hold_reason: held?.reason ?? null,
    then_curfew_until: held ? thenCurfewUntil(state, target, held.until) : null,
  };
}

function mirrorOf(state: DemoState, target: string): { mirror?: Mirror } {
  const copy = state.mirrors[target];
  if (!copy) return {};
  return {
    mirror: {
      platform: copy.platform,
      configured_at: copy.configured_at,
      stale: copy.hours !== JSON.stringify(state.schedules[target]),
    },
  };
}

function slowlaneOf(state: DemoState, target: string): { slowlane?: Slowlane } {
  const slowlane = state.slow[target];
  return slowlane ? { slowlane } : {};
}

function status(state: DemoState): StatusResponse {
  const rest: StatusResponse = AT_REST.status_at_rest.reply;
  return {
    ...rest,
    children: rest.children.map((child) => ({
      ...child,
      ...hoursFields(state, child.name),
      personal_blocked: state.closed.has(child.name),
      override_until: state.overrides[child.name] ?? null,
      ...holdFields(state, child.name),
      ...mirrorOf(state, child.name),
      ...slowlaneOf(state, child.name),
    })),
    shared_devices: rest.shared_devices.map((device) => ({
      ...device,
      blocked: state.closed.has('shared'),
      next_wake: nextWake(state, 'shared'),
      ...holdFields(state, 'shared'),
      ...slowlaneOf(state, 'shared'),
    })),
    shared_blocked: state.closed.has('shared'),
    shared_override_until: state.overrides.shared ?? null,
    screens: rest.screens.map((screen) => ({
      ...screen,
      ...hoursFields(state, screen.key),
      blocked: state.closed.has(screen.key),
      override_until: state.overrides[screen.key] ?? null,
      ...holdFields(state, screen.key),
      ...mirrorOf(state, screen.key),
      ...slowlaneOf(state, screen.key),
    })),
  };
}

function schedule(state: DemoState): ScheduleResponse {
  const member = (name: string): MemberSchedule => {
    const layers = state.schedules[name] ?? {};
    const { curfew, wake, type } = hoursOn(layers, 'friday');
    return {
      effective_curfew: curfew,
      effective_wake: wake,
      schedule_type: type,
      weekday: layers.weekday ?? {},
      friday: layers.friday ?? {},
      saturday: layers.saturday ?? {},
      sunday: layers.sunday ?? {},
      weekend: layers.weekend ?? {},
      holiday: layers.holiday ?? {},
      study_mode: layers.study_mode ?? {},
    };
  };
  return {
    ...AT_REST.schedule_at_rest.reply,
    schedules: Object.fromEntries(CHILDREN.map((name) => [name, member(name)])),
  };
}

function homework(state: DemoState): HomeworkStatusResponse {
  return Object.fromEntries(
    Object.entries(state.homework).map(([name, until]) => [
      name,
      { active: true, until, remaining_minutes: Math.round(minutesUntil(until)) },
    ]),
  );
}

function audit(state: DemoState, days: number): AuditResponse {
  const since = later(-days * 24 * 60);
  const entries = state.audit.filter((entry) => entry.ts > since);
  return { period_days: days, since, entries, count: entries.length };
}

// ── What a parent changes ───────────────────────────────────────

export interface Reply {
  http: number;
  body: unknown;
}

type Body = Record<string, unknown>;

const ok = (body: unknown): Reply => ({ http: 200, body });
const refuse = (error: string, more: Body = {}): Reply => ({ http: 400, body: { error, ...more } });

/** The devices of a target, or null when no target has this name. */
export function devicesOf(target: string): string[] | null {
  if (target === 'shared') return Object.values(HOME.shared_devices).map((device) => device.mac);
  const screen = HOME.screens[target];
  if (screen) return screen.macs;
  if (!CHILDREN.includes(target)) return null;
  return (HOME.family[target]?.personal_devices ?? []).map((device) => device.mac);
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : '';
}

function wholeNumber(value: unknown): number | null {
  const n = typeof value === 'string' ? Number(value) : value;
  return typeof n === 'number' && Number.isInteger(n) ? n : null;
}

/** The children that a pause names, or the engine's words for a refusal. */
function membersOf(who: unknown): string[] | string {
  if (who === 'kids') return CHILDREN;
  if (!Array.isArray(who) || who.length === 0 || !who.every((name) => typeof name === 'string')) {
    return 'who must be "kids" or a non-empty list of child member names';
  }
  const strangers = who.filter((name) => !CHILDREN.includes(name));
  if (strangers.length > 0) {
    return `not child members: ${strangers.join(', ')} (only role: child members can be paused)`;
  }
  return CHILDREN.filter((name) => who.includes(name));
}

/** A pause takes all screens and shared devices with it, for one child too. */
function groupOf(members: string[]): string[] {
  return [...SCREENS, 'shared', ...members];
}

function hold(state: DemoState, target: string, kind: HoldKind, minutes: number | null, body: Body): string {
  const until = minutes === null ? nextWake(state, target) : later(minutes);
  const held: Held = { since: CLOCK, until, reason: text(body.reason).trim() || null };
  state.holds[target] = { ...state.holds[target], [kind]: held };
  state.closed.add(target);
  delete state.overrides[target];
  return until;
}

function open(state: DemoState, target: string): void {
  delete state.holds[target];
  state.closed.delete(target);
}

/** The devices of a target that do not obey, in the engine's words. */
function refused(state: DemoState, target: string, error: string): Failure[] {
  const macs = (devicesOf(target) ?? []).filter((mac) => state.refuses.has(mac));
  return macs.map((mac) => {
    const named = DEVICES.find((device) => device.mac === mac);
    return { target, mac, ...(named ? { name: named.name } : {}), error };
  });
}

/** `failures` stands only in the reply of a wish that a device did not follow yet. */
function late(failures: Failure[]): { failures?: Failure[] } {
  return failures.length > 0 ? { failures } : {};
}

function pause(state: DemoState, body: Body): Reply {
  const members = membersOf(body.who);
  if (typeof members === 'string') return refuse(members);
  const { duration_minutes: duration = null, until = null } = body;
  if ((duration === null) === (until === null)) {
    return refuse('exactly one of duration_minutes or until:"wake" is required');
  }
  if (until !== null && until !== 'wake') return refuse('until must be "wake"');
  const minutes = duration === null ? null : wholeNumber(duration);
  if (duration !== null && minutes === null) return refuse('duration_minutes must be an integer');
  if (minutes !== null && (minutes < 1 || minutes > 1440)) return refuse('duration_minutes must be 1-1440');

  const reply: PauseResponse = { status: 'paused', paused: [], failures: [], expires_at: null };
  for (const target of groupOf(members)) {
    const failures = refused(state, target, 'block_failed');
    if (failures.length > 0) {
      reply.failures.push(...failures);
      continue;
    }
    const end = hold(state, target, 'pause', minutes, body);
    if (reply.expires_at === null || end > reply.expires_at) reply.expires_at = end;
    reply.paused.push(target);
  }
  if (reply.failures.length === 0) return ok(reply);
  if (reply.paused.length === 0) return { http: 502, body: { ...reply, status: 'pause_failed' } };
  return { http: 207, body: { ...reply, status: 'paused_partial' } };
}

function resume(state: DemoState, body: Body): Reply {
  const members = membersOf(body.who);
  if (typeof members === 'string') return refuse(members);
  const reply: ResumeResponse = { status: 'resumed', resumed: [], still_blocked: [], failures: [] };
  for (const target of groupOf(members)) {
    const holds = state.holds[target];
    if (!holds?.pause) continue;
    delete holds.pause;
    if (holds.manual) {
      reply.still_blocked.push({ target, reason: 'manual hold' });
      continue;
    }
    const failures = refused(state, target, 'unblock_failed');
    if (failures.length > 0) {
      reply.failures.push(...failures);
      continue;
    }
    open(state, target);
    reply.resumed.push(target);
  }
  if (reply.failures.length === 0) return ok(reply);
  if (reply.resumed.length === 0) return { http: 502, body: { ...reply, status: 'resume_failed' } };
  return { http: 207, body: { ...reply, status: 'resumed_partial' } };
}

function block(state: DemoState, body: Body): Reply {
  const target = text(body.target);
  const macs = devicesOf(target);
  if (macs === null) return refuse(`Unknown target: ${target}`);
  const minutes = body.minutes === undefined ? null : wholeNumber(body.minutes);
  if (body.minutes !== undefined && minutes === null) return refuse('minutes must be an integer');
  if (minutes !== null && minutes < 1) return refuse('minutes must be a positive integer');
  const failures = refused(state, target, 'block_failed');
  if (failures.length > 0) {
    delete state.holds[target]?.manual;
    return { http: 502, body: { status: 'blocked_partial', target, macs, failures } };
  }
  const reply: MutationResponse = {
    status: 'blocked',
    target,
    macs,
    failures,
    expires_at: hold(state, target, 'manual', minutes, body),
  };
  return ok(reply);
}

function unblock(state: DemoState, body: Body): Reply {
  const target = text(body.target);
  const macs = devicesOf(target);
  if (macs === null) return refuse(`Unknown target: ${target}`);
  const failures = refused(state, target, 'unblock_failed');
  if (failures.length > 0) {
    return { http: 502, body: { status: 'unblocked_partial', target, macs, failures } };
  }
  open(state, target);
  const reply: MutationResponse = { status: 'unblocked', target, macs, failures };
  return ok(reply);
}

function override(state: DemoState, body: Body): Reply {
  const target = text(body.target);
  const time = text(body.until).trim();
  if (time !== '' && 'minutes' in body) return refuse('pass minutes or until, not both');
  let end: string;
  let minutes: number;
  if (time !== '') {
    // A clock time, or a full local date. The engine cuts the seconds.
    const full = /^\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?$/.test(time);
    if (!full && !isTime(time)) return refuse('until must be HH:MM, 1am, or YYYY-MM-DDTHH:MM');
    end = full ? `${time.slice(0, 16)}:00` : next(time);
    if (minutesUntil(end) <= 0) return refuse('until is not in the future');
    if (minutesUntil(end) > 10 * 60) return refuse('until must be within 10 hours');
    minutes = Math.max(1, Math.floor(minutesUntil(end)));
  } else {
    const asked = wholeNumber(body.minutes ?? 30);
    if (asked === null) return refuse('minutes must be an integer');
    if (asked > 120) return refuse('Max override: 120 min');
    if (asked < 1) return refuse('minutes must be a positive integer');
    end = later(asked);
    minutes = asked;
  }
  if (devicesOf(target) === null) {
    return refuse('Unknown target', { valid: [...CHILDREN, ...SCREENS, 'shared'].sort() });
  }
  state.overrides[target] = end;
  // More time opens a screen. A child's own devices stay closed in a pause.
  const opens = !CHILDREN.includes(target) && state.closed.has(target);
  const failures = opens ? refused(state, target, 'unblock_failed') : [];
  if (opens) open(state, target);
  if (failures.length > 0) state.closed.add(target); // the engine asks it again
  const reply: MutationResponse = { status: 'ok', target, override_until: end, minutes, ...late(failures) };
  return ok(reply);
}

function setHomework(state: DemoState, body: Body): Reply {
  const target = text(body.target);
  const minutes = wholeNumber(body.minutes ?? 120);
  if (minutes === null) return refuse('minutes must be an integer');
  if (minutes < 1) return refuse('minutes must be a positive integer');
  if (!(target in HOME.family)) return refuse(`Unknown family member: ${target}`);
  const action = body.action ?? 'start';
  if (action !== 'start' && action !== 'stop') return refuse('action must be start or stop');
  const ran = target in state.homework;
  const asked = action === 'start' || ran ? HOMEWORK_TARGETS : [];
  const failures = asked.flatMap((name) =>
    refused(state, name, action === 'start' ? 'block_failed' : 'unblock_failed'),
  );
  if (action === 'stop') {
    delete state.homework[target];
    const reply: HomeworkResponse = { status: 'stopped', target, ...late(failures) };
    return ok(reply);
  }
  const until = later(minutes);
  state.homework[target] = until;
  const reply: HomeworkResponse = {
    status: 'started',
    target,
    until,
    blocked_categories: ['gaming', 'social', 'streaming'],
    ...late(failures),
  };
  return ok(reply);
}

function isTime(value: unknown): value is string {
  return typeof value === 'string' && /^([01]\d|2[0-3]):[0-5]\d$/.test(value);
}

const LAYERS: ScheduleLayerId[] = ['weekday', 'friday', 'saturday', 'sunday', 'weekend', 'holiday', 'study_mode'];

function writeSchedule(state: DemoState, target: string, body: Body): Reply {
  const layer = LAYERS.find((id) => id === body.layer);
  if (layer === undefined) return refuse(`layer must be one of ${JSON.stringify(LAYERS)}`);
  if (!isTime(body.curfew)) return refuse('curfew must be HH:MM');
  if (!isTime(body.wake)) return refuse('wake must be HH:MM');
  if (['friday', 'saturday', 'sunday'].includes(layer) && Number(body.curfew.split(':')[0]) < 12) {
    return refuse(`the ${layer} row counts for that day alone, so its curfew must be 12:00 or later`);
  }
  const layers = state.schedules[target];
  if (!layers) return refuse(`unknown target: ${target}`);
  const words = (hours: ScheduleLayer) =>
    Object.fromEntries(Object.entries(hours).map(([key, value]) => [key, String(value)]));
  const before = words(layers[layer] ?? {});
  layers[layer] = {
    ...(layer === 'study_mode' ? layers.study_mode : {}),
    curfew: body.curfew,
    wake: body.wake,
  };
  const reply: ScheduleWriteResponse = {
    ok: true,
    target,
    layer,
    before,
    after: words(layers[layer]),
    snapshot_path: `devices.yaml.bak-schedule-${layer}-20260717-204500`,
  };
  return ok(reply);
}

function stampMirror(state: DemoState, target: string, body: Body): Reply {
  const platform = text(body.platform).trim();
  if (platform === '') return refuse('platform required (non-empty string)');
  if (!(target in state.schedules)) return refuse(`unknown target: ${target}`);
  state.mirrors[target] = { platform, configured_at: CLOCK, hours: JSON.stringify(state.schedules[target]) };
  const reply: MirrorResponse = {
    ok: true,
    target,
    mirror: { platform, configured_at: CLOCK, schedule_hash: 'demo' },
    snapshot_path: 'devices.yaml.bak-mirror-stamp-20260717-204500',
  };
  return ok(reply);
}

function slowDown(state: DemoState, body: Body): Reply {
  const mbit = body.mbit;
  if (typeof mbit !== 'number' || mbit < 1 || mbit > 50) return refuse('mbit must be a number 1.0-50.0');
  const minutes = body.duration_minutes;
  if (typeof minutes !== 'number' || !Number.isInteger(minutes) || minutes < 1 || minutes > 480) {
    return refuse('duration_minutes is required: an integer 1-480 (nothing indefinite exists in v4)');
  }
  const target = text(body.target);
  const macs = devicesOf(target);
  if (macs === null) return refuse(`Unknown target: ${target}`);
  if (!state.slowLane) {
    const error = 'slow lane unavailable: the box has no QoS engine (unsupported model or Smart Queue off)';
    return { http: 501, body: { error } };
  }
  const failures = refused(state, target, 'no response');
  if (failures.length > 0) return { http: 502, body: { error: 'throttle incomplete', target, failures } };
  const slowlane: Slowlane = { mbit, expires_at: later(minutes) };
  state.slow[target] = slowlane;
  const reply: SlowlaneResponse = { status: 'slowlane', target, ...slowlane, throttled: macs };
  return ok(reply);
}

function fullSpeed(state: DemoState, target: string): Reply {
  if (devicesOf(target) === null) return refuse(`Unknown target: ${target}`);
  const failures = refused(state, target, 'no response');
  if (failures.length > 0) return { http: 502, body: { error: 'unthrottle incomplete', target, failures } };
  delete state.slow[target];
  const reply: SlowlaneResponse = { status: 'slowlane_cleared', target };
  return ok(reply);
}

// ── Routes ──────────────────────────────────────────────────────

function route(state: DemoState, method: string, url: URL, body: Body): Reply {
  const [, , name = '', rawTarget] = url.pathname.split('/');
  const target = rawTarget === undefined ? null : decodeURIComponent(rawTarget);
  switch (`${method} ${target === null ? name : `${name}/`}`) {
    case 'GET status':
      return ok(status(state));
    case 'GET coverage': {
      const coverage: CoverageResponse = AT_REST.coverage_at_rest.reply;
      return ok(coverage);
    }
    case 'GET schedule':
      return ok(schedule(state));
    case 'GET limits': {
      const member = url.searchParams.get('member') ?? '';
      const limits = LIMITS[member];
      return limits ? ok(limits) : { http: 404, body: { error: `unknown child: ${member}` } };
    }
    case 'GET audit':
      return ok(audit(state, Number(url.searchParams.get('days') ?? 7)));
    case 'GET homework/':
      if (target === 'status') return ok(homework(state));
      break;
    case 'POST pause':
      return pause(state, body);
    case 'POST resume':
      return resume(state, body);
    case 'POST block':
      return block(state, body);
    case 'POST unblock':
      return unblock(state, body);
    case 'POST override':
      return override(state, body);
    case 'POST homework':
      return setHomework(state, body);
    case 'POST slowlane':
      return slowDown(state, body);
    case 'DELETE slowlane/':
      return fullSpeed(state, target ?? '');
    case 'POST schedule/':
      return writeSchedule(state, target ?? '', body);
    case 'POST mirror/':
      return stampMirror(state, target ?? '', body);
  }
  return { http: 404, body: { error: `not found: ${method} ${url.pathname}` } };
}

/** Python's json.dumps(value, sort_keys=True). */
function pythonJson(value: unknown): string {
  if (Array.isArray(value)) return `[${value.map(pythonJson).join(', ')}]`;
  if (typeof value !== 'object' || value === null) return JSON.stringify(value);
  const pairs = Object.entries(value).sort(([a], [b]) => (a < b ? -1 : 1));
  return `{${pairs.map(([key, item]) => `${JSON.stringify(key)}: ${pythonJson(item)}`).join(', ')}}`;
}

/** One request, as the engine answers it. `path` can carry a query. */
export function answer(state: DemoState, method: string, path: string, body: unknown = null): Reply {
  const url = new URL(path, 'http://demo.local');
  const fields: Body = typeof body === 'object' && body !== null ? { ...body } : {};
  const reply = route(state, method, url, fields);
  if (method === 'GET') return reply;
  // The engine logs every request that wants to change something.
  const inPath = url.pathname.split('/')[3];
  const target = inPath === undefined ? (fields.target ?? fields.who ?? null) : decodeURIComponent(inPath);
  state.audit.unshift({
    id: (state.audit[0]?.id ?? 0) + 1,
    ts: CLOCK,
    actor: 'parent',
    method,
    path: url.pathname,
    target: target === null || typeof target === 'string' ? target : pythonJson(target),
    summary: body === null ? null : pythonJson(body),
    status: reply.http,
  });
  return reply;
}

/** The devices that a request wants to reach, in the engine's order. */
export function devicesFor(path: string, body: unknown): string[] {
  const fields: Body = typeof body === 'object' && body !== null ? { ...body } : {};
  const members = membersOf(fields.who);
  const target = path.split('/')[3] ?? text(fields.target);
  let targets = typeof members === 'string' ? [decodeURIComponent(target)] : groupOf(members);
  if (path === '/screen/homework') targets = HOMEWORK_TARGETS;
  return targets.flatMap((name) => devicesOf(name) ?? []);
}
