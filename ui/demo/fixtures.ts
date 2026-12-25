/*
 * Demo fixture family + mutation logic for demo/server.mjs.
 *
 * SINGLE SOURCE OF TRUTH: every payload here is typed against ../src/types.ts
 * (the engine contract). If the app types move, this file stops compiling —
 * no drift by construction (plan Task 2).
 *
 * Placeholder family per docs no-leak rules (spec §P6): parent `neo`,
 * kids `Alex` (13) and `Sam` (10), MACs FA:CE:DE:CA:CA:01.. — zero real
 * family data can ever appear in docs screenshots.
 *
 * Runtime: Node 26 type-stripping — erasable TS syntax only (no enums,
 * no namespaces, no parameter properties). server.mjs imports this file
 * directly via `./fixtures.ts`.
 */

import type {
  AuditEntry,
  AuditResponse,
  ChildStatus,
  CoverageResponse,
  DeviceCoverage,
  DiscoveredDevice,
  Hold,
  HomeworkResponse,
  LimitsResponse,
  MemberSchedule,
  MutationResponse,
  ScheduleLayer,
  ScheduleLayerId,
  ScheduleResponse,
  ScheduleWriteResponse,
  ScreenStatus,
  SharedDeviceStatus,
  SlowlaneResponse,
  StatusResponse,
} from '../src/types';

// ── Time helpers (local-time ISO, engine parity) ────────────────
//
// The engine emits `datetime.now().isoformat()` — LOCAL time, no offset.
// We format from local components so a pinned DEMO_NOW yields the exact
// same bytes on any machine in any timezone (screenshot determinism).

export function isoLocal(d: Date): string {
  const p = (n: number) => String(n).padStart(2, '0');
  return (
    `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}` +
    `T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`
  );
}

export function addMinutes(d: Date, minutes: number): Date {
  return new Date(d.getTime() + minutes * 60_000);
}

/** Today (relative to `now`) at local HH:MM. */
function todayAt(now: Date, hm: string): Date {
  const [h = 0, m = 0] = hm.split(':').map(Number);
  const d = new Date(now);
  d.setHours(h, m, 0, 0);
  return d;
}

/** Engine parity: minutes until HH:MM today, 0 when already past, 1 decimal. */
function minutesUntil(now: Date, hm: string | null): number {
  if (!hm) return 0;
  const delta = (todayAt(now, hm).getTime() - now.getTime()) / 60_000;
  return delta > 0 ? Math.round(delta * 10) / 10 : 0;
}

// ── The fixture family ──────────────────────────────────────────

export const DEMO_MACS = {
  alexPhone: 'FA:CE:DE:CA:CA:01',
  samTablet: 'FA:CE:DE:CA:CA:02',
  salonTv: 'FA:CE:DE:CA:CA:03',
  consoleSwitch: 'FA:CE:DE:CA:CA:04',
  consolePc: 'FA:CE:DE:CA:CA:05',
  familyPc: 'FA:CE:DE:CA:CA:06',
} as const;

export interface DemoState {
  children: ChildStatus[];
  screens: ScreenStatus[];
  sharedDevices: SharedDeviceStatus[];
  sharedBlocked: boolean;
  sharedOverrideUntil: string | null;
  recentlyDiscovered: DiscoveredDevice[];
  coverage: DeviceCoverage[];
  limits: Record<string, LimitsResponse>;
  audit: AuditEntry[];
  /** kid → homework window end (local ISO) — engine's _homework_mode. */
  homework: Record<string, string>;
  /** target → MAC legs, for fan-out results/failures in mutation replies. */
  macs: Record<string, string[]>;
  /** member → 4-layer schedule (GET /screen/schedule). */
  schedules: Record<string, MemberSchedule>;
}

export function makeDemoState(now: Date): DemoState {
  const today = isoLocal(now).slice(0, 10);
  const tomorrowAt10 = todayAt(addMinutes(now, 24 * 60), '10:00');

  // Console du sous-sol: papa put a manual hold on it earlier tonight —
  // the «Bloqué manuellement par papa · expire à 10 h 00» fixture
  // (docs shot `device-held-until`).
  const consoleHold: Hold = {
    target: 'console',
    created_by: 'papa',
    created_at: isoLocal(addMinutes(now, -75)),
    expires_at: isoLocal(tomorrowAt10),
    reason: 'manual',
  };

  const children: ChildStatus[] = [
    {
      // Alex, 13 — weekend curfew 22:00, budget configured (120 min/day).
      name: 'Alex',
      curfew: '22:00',
      wake: '07:30',
      schedule_type: 'weekend',
      curfew_active: false,
      phone_on_wifi: true,
      phone_idle_seconds: 120,
      considered_awake: true,
      personal_blocked: false,
      minutes_until_curfew: minutesUntil(now, '22:00'),
      override_until: null,
      wind_down_minutes: 30,
      wind_down_mbit: 5,
      hold: null,
      budget: {
        daily_minutes: 120,
        used_minutes: 84,
        remaining_minutes: 36,
        warn_at_pct: 80,
        enforced: false,
      },
      slowlane: null,
    },
    {
      // Sam, 10 — weekend curfew 21:00 (15 min out at the pinned 20:45 →
      // inside the 30-min wind-down window, the `warn` state on Home),
      // no budget configured (feature off — both UI states covered).
      name: 'Sam',
      curfew: '21:00',
      wake: '07:00',
      schedule_type: 'weekend',
      curfew_active: false,
      phone_on_wifi: true,
      phone_idle_seconds: 300,
      considered_awake: true,
      personal_blocked: false,
      minutes_until_curfew: minutesUntil(now, '21:00'),
      override_until: null,
      wind_down_minutes: 30,
      wind_down_mbit: 3,
      hold: null,
      budget: null,
      slowlane: null,
    },
  ];

  const screens: ScreenStatus[] = [
    {
      key: 'salon_tv',
      name: 'Télé du salon',
      curfew: '21:00',
      wake: '07:00',
      schedule_type: 'weekend',
      curfew_active: false,
      blocked: false,
      minutes_until_curfew: minutesUntil(now, '21:00'),
      override_until: null,
      device_count: 1,
      hold: null,
      slowlane: null,
    },
    {
      key: 'console',
      name: 'Console du sous-sol',
      curfew: '21:30',
      wake: '09:00',
      schedule_type: 'weekend',
      curfew_active: false,
      blocked: true,
      minutes_until_curfew: minutesUntil(now, '21:30'),
      override_until: null,
      device_count: 2,
      hold: consoleHold,
      slowlane: null,
    },
  ];

  const sharedDevices: SharedDeviceStatus[] = [
    {
      key: 'ordi_famille',
      name: 'Ordi de la famille',
      mac: DEMO_MACS.familyPc,
      online: true,
      blocked: false,
    },
  ];

  const recentlyDiscovered: DiscoveredDevice[] = [
    {
      mac: 'FA:CE:DE:CA:CA:07',
      name: 'appareil-inconnu',
      category: 'unknown',
      last_seen: isoLocal(addMinutes(now, -12)),
    },
  ];

  // Rung coverage — one device per interesting badge combination
  // (réseau ✓ / miroir ✓|⚠ périmé|— / agent ✓|périmé|—).
  const coverage: DeviceCoverage[] = [
    {
      target: DEMO_MACS.alexPhone,
      name: "Téléphone d'Alex",
      network: 'ok',
      mirror: 'ok',
      agent: 'missing',
      agent_last_beat: null,
      mirror_stale: false,
      owner: 'Alex',
    },
    {
      target: DEMO_MACS.samTablet,
      name: 'Tablette de Sam',
      network: 'ok',
      mirror: 'stale',
      agent: 'missing',
      agent_last_beat: null,
      mirror_stale: true,
      owner: 'Sam',
    },
    {
      target: DEMO_MACS.salonTv,
      name: 'Télé du salon',
      network: 'ok',
      mirror: 'missing',
      agent: 'missing',
      agent_last_beat: null,
      mirror_stale: false,
      screen_key: 'salon_tv',
    },
    {
      target: DEMO_MACS.consoleSwitch,
      name: 'Console du sous-sol',
      network: 'ok',
      mirror: 'ok',
      agent: 'missing',
      agent_last_beat: null,
      mirror_stale: false,
      screen_key: 'console',
    },
    {
      target: DEMO_MACS.consolePc,
      name: 'PC de jeu',
      network: 'ok',
      mirror: 'missing',
      agent: 'ok',
      agent_last_beat: isoLocal(addMinutes(now, -1)),
      mirror_stale: false,
      screen_key: 'console',
    },
    {
      target: DEMO_MACS.familyPc,
      name: 'Ordi de la famille',
      network: 'ok',
      mirror: 'missing',
      agent: 'stale',
      agent_last_beat: isoLocal(addMinutes(now, -25)),
      mirror_stale: false,
      shared_key: 'ordi_famille',
    },
  ];

  const limits: Record<string, LimitsResponse> = {
    Alex: {
      member: 'Alex',
      date: today,
      groups: {
        entertainment: { used_minutes: 84, cap_minutes: 120, remaining_minutes: 36, session_minutes: 42 },
        games: { used_minutes: 35, cap_minutes: 60, remaining_minutes: 25, session_minutes: 0 },
        educational: { used_minutes: 22, cap_minutes: null, remaining_minutes: null, session_minutes: 0 },
      },
      credit_balance_minutes: 15,
      earned_today: { educational: 10, steps: 5 },
      enforced: false,
    },
    Sam: {
      member: 'Sam',
      date: today,
      groups: {
        entertainment: { used_minutes: 40, cap_minutes: 90, remaining_minutes: 50, session_minutes: 18 },
        games: { used_minutes: 55, cap_minutes: 60, remaining_minutes: 5, session_minutes: 55 },
        educational: { used_minutes: 15, cap_minutes: null, remaining_minutes: null, session_minutes: 0 },
      },
      credit_balance_minutes: 5,
      earned_today: { educational: 5, steps: 0 },
      enforced: false,
    },
  };

  // Seed audit trail — raw engine rows; the UI turns them into human
  // sentences («Maman a mis en pause “Tous les enfants” — 1 h — hier 18 h 02»).
  const yesterday = addMinutes(now, -24 * 60);
  const audit: AuditEntry[] = [
    { ts: isoLocal(addMinutes(now, -75)), actor: 'papa', action: 'block', target: 'console', minutes: null, detail: 'manuel — expire à 10:00' },
    { ts: isoLocal(todayAt(yesterday, '19:02')), actor: 'engine', action: 'resume', target: 'all', minutes: null, detail: 'pause expirée' },
    { ts: isoLocal(todayAt(yesterday, '18:02')), actor: 'maman', action: 'pause', target: 'all', minutes: 60, detail: 'souper' },
    { ts: isoLocal(todayAt(addMinutes(now, -2 * 24 * 60), '16:30')), actor: 'maman', action: 'override', target: 'Sam', minutes: 30, detail: 'devoirs finis' },
    { ts: isoLocal(todayAt(addMinutes(now, -3 * 24 * 60), '20:00')), actor: 'papa', action: 'homework', target: 'Alex', minutes: 45, detail: null },
    { ts: isoLocal(todayAt(addMinutes(now, -5 * 24 * 60), '21:30')), actor: 'engine', action: 'block', target: 'salon_tv', minutes: null, detail: 'couvre-feu' },
  ];

  const macs: Record<string, string[]> = {
    Alex: [DEMO_MACS.alexPhone],
    Sam: [DEMO_MACS.samTablet],
    salon_tv: [DEMO_MACS.salonTv],
    console: [DEMO_MACS.consoleSwitch, DEMO_MACS.consolePc],
    shared: [DEMO_MACS.familyPc],
  };

  // Standing week (GET /screen/schedule). 2026-07-17 is a Friday.
  // Alex has named days, so Friday is in effect and the weekend row is
  // only the fallback. Sam has no named days, so weekend still applies.
  // Sam's study_mode is deliberately unset.
  const schedules: Record<string, MemberSchedule> = {
    Alex: {
      effective_curfew: '22:00',
      effective_wake: '15:00',
      schedule_type: 'friday',
      weekday: { curfew: '20:30', wake: '07:00' },
      friday: { curfew: '22:00', wake: '15:00' },
      saturday: { curfew: '22:00', wake: '08:30' },
      sunday: { curfew: '20:30', wake: '08:30' },
      weekend: { curfew: '22:00', wake: '07:30' },
      holiday: { curfew: '22:15', wake: '08:30' },
      study_mode: { curfew: '20:00', wake: '07:00', enabled: false },
    },
    Sam: {
      effective_curfew: '21:00',
      effective_wake: '07:00',
      schedule_type: 'weekend',
      weekday: { curfew: '20:00', wake: '07:00' },
      friday: {},
      saturday: {},
      sunday: {},
      weekend: { curfew: '21:00', wake: '07:00' },
      holiday: { curfew: '21:15', wake: '08:00' },
      study_mode: {},
    },
  };

  return {
    children,
    screens,
    sharedDevices,
    sharedBlocked: false,
    sharedOverrideUntil: null,
    recentlyDiscovered,
    coverage,
    limits,
    audit,
    homework: {},
    macs,
    schedules,
  };
}

// ── Read endpoints (typed builders) ─────────────────────────────

export interface Reply {
  http: number;
  body: unknown;
}

export function buildStatus(state: DemoState, now: Date): StatusResponse {
  return {
    timestamp: isoLocal(now),
    children: state.children,
    shared_devices: state.sharedDevices,
    shared_blocked: state.sharedBlocked,
    shared_override_until: state.sharedOverrideUntil,
    screens: state.screens,
    recently_discovered: state.recentlyDiscovered,
  };
}

export function buildCoverage(state: DemoState, now: Date): CoverageResponse {
  return { timestamp: isoLocal(now), devices: state.coverage };
}

export function getLimits(state: DemoState, member: string | null): Reply {
  if (!member) return { http: 400, body: { error: 'member required' } };
  const limits = state.limits[member];
  if (!limits) return { http: 404, body: { error: `unknown child: ${member}` } };
  return { http: 200, body: limits };
}

export function buildAudit(state: DemoState, days: number, now: Date): AuditResponse {
  const cutoff = isoLocal(addMinutes(now, -days * 24 * 60));
  // isoLocal is lexicographically ordered — plain string compare is exact.
  const entries = state.audit.filter((e) => e.ts >= cutoff);
  return { days, entries };
}

const WEEKDAY_NAMES = [
  'Sunday',
  'Monday',
  'Tuesday',
  'Wednesday',
  'Thursday',
  'Friday',
  'Saturday',
] as const;

/** GET /screen/schedule — engine parity (strftime %A under the C locale). */
export function buildSchedule(state: DemoState, now: Date): ScheduleResponse {
  const dow = now.getDay();
  return {
    today: WEEKDAY_NAMES[dow] ?? 'Unknown',
    date: isoLocal(now).slice(0, 10),
    is_weekend_night: dow === 5 || dow === 6,
    is_holiday: false,
    holiday_name: null,
    schedules: state.schedules,
  };
}

// ── Mutation endpoints ──────────────────────────────────────────

function findChild(state: DemoState, name: string): ChildStatus | undefined {
  return state.children.find((c) => c.name === name);
}

function findScreen(state: DemoState, key: string): ScreenStatus | undefined {
  return state.screens.find((s) => s.key === key);
}

function validTargets(state: DemoState): string[] {
  return [
    'all',
    ...state.children.map((c) => c.name),
    ...state.screens.map((s) => s.key),
    'shared',
  ];
}

function macsFor(state: DemoState, target: string): string[] {
  if (target === 'all') return Object.values(state.macs).flat();
  return state.macs[target] ?? [];
}

function okResults(macs: string[]): { mac: string; ok: boolean; error: string | null }[] {
  return macs.map((mac) => ({ mac, ok: true, error: null }));
}

function logAudit(
  state: DemoState,
  now: Date,
  actor: string,
  action: string,
  target: string,
  minutes: number | null,
  detail: string | null,
): void {
  state.audit.unshift({ ts: isoLocal(now), actor, action, target, minutes, detail });
}

function parseMinutes(raw: unknown): number | null {
  const n = typeof raw === 'string' ? Number(raw) : raw;
  if (typeof n !== 'number' || !Number.isInteger(n) || n < 1) return null;
  return n;
}

interface PausePayload {
  target?: unknown;
  minutes?: unknown;
  until?: unknown;
  until_wake?: unknown;
}

/**
 * POST /screen/pause — {"target":"all"|<kid>|<screen>|"shared",
 *                       "minutes":60 | "until_wake":true}
 * Duration is REQUIRED (spec Task 3): minutes ≥ 1, or until_wake for
 * «Jusqu'au réveil» (hold expires_at = null).
 */
export function applyPause(state: DemoState, actor: string, now: Date, payload: PausePayload): Reply {
  const target = typeof payload.target === 'string' ? payload.target : '';
  if (!validTargets(state).includes(target)) {
    return { http: 400, body: { error: `unknown target: ${target}`, valid: validTargets(state) } };
  }
  const untilWake = payload.until_wake === true;
  let minutes: number | null = null;
  if (!untilWake) {
    if (payload.minutes === undefined) {
      return { http: 400, body: { error: 'duration required: pass minutes or until_wake:true' } };
    }
    minutes = parseMinutes(payload.minutes);
    if (minutes === null) {
      return { http: 400, body: { error: 'minutes must be a positive integer' } };
    }
  }
  const expiresAt = untilWake ? null : isoLocal(addMinutes(now, minutes ?? 0));
  const hold = (t: string): Hold => ({
    target: t,
    created_by: actor,
    created_at: isoLocal(now),
    expires_at: expiresAt,
    reason: 'pause',
  });

  const pauseChild = (c: ChildStatus) => {
    c.personal_blocked = true;
    c.hold = hold(c.name);
  };
  const pauseScreen = (s: ScreenStatus) => {
    s.blocked = true;
    s.hold = hold(s.key);
  };
  const pauseShared = () => {
    state.sharedBlocked = true;
    for (const d of state.sharedDevices) d.blocked = true;
  };

  if (target === 'all') {
    state.children.forEach(pauseChild);
    state.screens.forEach(pauseScreen);
    pauseShared();
  } else if (target === 'shared') {
    pauseShared();
  } else {
    const child = findChild(state, target);
    if (child) pauseChild(child);
    const screen = findScreen(state, target);
    if (screen) pauseScreen(screen);
  }

  logAudit(state, now, actor, 'pause', target, minutes, untilWake ? "jusqu'au réveil" : null);
  const body: MutationResponse = {
    status: 'paused',
    target,
    results: okResults(macsFor(state, target)),
    failures: [],
    ...(minutes !== null ? { minutes } : {}),
  };
  return { http: 200, body };
}

/** POST /screen/resume — {"target":"all"|<kid>|<screen>|"shared"} */
export function applyResume(state: DemoState, actor: string, now: Date, payload: PausePayload): Reply {
  const target = typeof payload.target === 'string' ? payload.target : '';
  if (!validTargets(state).includes(target)) {
    return { http: 400, body: { error: `unknown target: ${target}`, valid: validTargets(state) } };
  }
  const resumeChild = (c: ChildStatus) => {
    c.personal_blocked = false;
    c.hold = null;
  };
  const resumeScreen = (s: ScreenStatus) => {
    s.blocked = false;
    s.hold = null;
  };
  const resumeShared = () => {
    state.sharedBlocked = false;
    for (const d of state.sharedDevices) d.blocked = false;
  };

  if (target === 'all') {
    state.children.forEach(resumeChild);
    state.screens.forEach(resumeScreen);
    resumeShared();
  } else if (target === 'shared') {
    resumeShared();
  } else {
    const child = findChild(state, target);
    if (child) resumeChild(child);
    const screen = findScreen(state, target);
    if (screen) resumeScreen(screen);
  }

  logAudit(state, now, actor, 'resume', target, null, null);
  const body: MutationResponse = {
    status: 'resumed',
    target,
    results: okResults(macsFor(state, target)),
    failures: [],
  };
  return { http: 200, body };
}

/**
 * POST /screen/block — {"target":<screen>|"shared"} (engine parity:
 * kids are paused, not blocked). Places an until-wake manual hold.
 */
export function applyBlock(state: DemoState, actor: string, now: Date, payload: PausePayload): Reply {
  const target = typeof payload.target === 'string' ? payload.target : '';
  const screen = findScreen(state, target);
  if (target !== 'shared' && !screen) {
    return { http: 400, body: { error: `unknown target: ${target}` } };
  }
  const hold: Hold = {
    target,
    created_by: actor,
    created_at: isoLocal(now),
    expires_at: null,
    reason: 'manual',
  };
  if (screen) {
    screen.blocked = true;
    screen.hold = hold;
    screen.override_until = null;
  } else {
    state.sharedBlocked = true;
    state.sharedOverrideUntil = null;
    for (const d of state.sharedDevices) d.blocked = true;
  }
  logAudit(state, now, actor, 'block', target, null, 'manuel');
  const body: MutationResponse = {
    status: 'blocked',
    target,
    results: okResults(macsFor(state, target)),
    failures: [],
  };
  return { http: 200, body };
}

/**
 * POST /screen/unblock — {"target":<screen>|"shared"}. Engine parity:
 * full success arms a 12 h override so the reconciler won't re-block.
 */
export function applyUnblock(state: DemoState, actor: string, now: Date, payload: PausePayload): Reply {
  const target = typeof payload.target === 'string' ? payload.target : '';
  const screen = findScreen(state, target);
  if (target !== 'shared' && !screen) {
    return { http: 400, body: { error: `unknown target: ${target}` } };
  }
  const overrideUntil = isoLocal(addMinutes(now, 12 * 60));
  if (screen) {
    screen.blocked = false;
    screen.hold = null;
    screen.override_until = overrideUntil;
  } else {
    state.sharedBlocked = false;
    state.sharedOverrideUntil = overrideUntil;
    for (const d of state.sharedDevices) d.blocked = false;
  }
  logAudit(state, now, actor, 'unblock', target, null, null);
  const body: MutationResponse = {
    status: 'unblocked',
    target,
    results: okResults(macsFor(state, target)),
    failures: [],
  };
  return { http: 200, body };
}

const OVERRIDE_MAX_MINUTES = 120;
const OVERRIDE_UNTIL_MAX_HOURS = 10;

/** Clock time a parent means. Mirrors screen_time._parse_parent_until. */
export function parentUntil(now: Date, raw: string): Date | null {
  const text = raw.trim();
  if (/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}/.test(text)) {
    const parsed = new Date(text);
    if (Number.isNaN(parsed.getTime()) || parsed.getTime() <= now.getTime()) return null;
    parsed.setSeconds(0, 0);
    return parsed;
  }
  const ampm = text.match(/^(\d{1,2})(?::(\d{2}))?\s*(am|pm)$/i);
  let hour: number;
  let minute: number;
  if (ampm) {
    hour = Number(ampm[1]);
    minute = Number(ampm[2] ?? 0);
    const ap = (ampm[3] ?? '').toLowerCase();
    if (hour < 1 || hour > 12 || minute > 59 || (ap !== 'am' && ap !== 'pm')) return null;
    if (ap === 'am') hour = hour === 12 ? 0 : hour;
    else hour = hour === 12 ? 12 : hour + 12;
  } else {
    const hm = text.match(/^(\d{1,2}):(\d{2})$/);
    if (!hm) return null;
    hour = Number(hm[1]);
    minute = Number(hm[2]);
    if (hour > 23 || minute > 59) return null;
  }
  const candidate = new Date(now);
  candidate.setHours(hour, minute, 0, 0);
  if (candidate.getTime() <= now.getTime()) candidate.setDate(candidate.getDate() + 1);
  return candidate;
}

/**
 * POST /screen/override — {"target":<kid>|<screen>|"shared","minutes":30}
 * or {"target":"ps5","until":"01:00"}.
 * Minute grants cap at 120. Clock grants cap at 10 hours.
 */
export function applyOverride(state: DemoState, actor: string, now: Date, payload: PausePayload): Reply {
  const target = typeof payload.target === 'string' ? payload.target : '';
  const child = findChild(state, target);
  const screen = findScreen(state, target);
  if (!child && !screen && target !== 'shared') {
    const valid = validTargets(state).filter((t) => t !== 'all');
    return { http: 400, body: { error: 'Unknown target', valid } };
  }
  const hasUntil = typeof payload.until === 'string' && payload.until.trim() !== '';
  if (hasUntil && payload.minutes !== undefined) {
    return { http: 400, body: { error: 'pass minutes or until, not both' } };
  }
  let minutes: number;
  let overrideUntil: string;
  if (hasUntil) {
    const until = parentUntil(now, String(payload.until));
    if (!until) return { http: 400, body: { error: 'until must be HH:MM, 1am, or YYYY-MM-DDTHH:MM' } };
    if (until.getTime() > now.getTime() + OVERRIDE_UNTIL_MAX_HOURS * 3600 * 1000) {
      return { http: 400, body: { error: `until must be within ${OVERRIDE_UNTIL_MAX_HOURS} hours` } };
    }
    minutes = Math.max(1, Math.floor((until.getTime() - now.getTime()) / 60000));
    overrideUntil = isoLocal(until);
  } else {
    const parsed = parseMinutes(payload.minutes ?? 30);
    if (parsed === null) {
      return { http: 400, body: { error: 'minutes must be a positive integer' } };
    }
    if (parsed > OVERRIDE_MAX_MINUTES) {
      return { http: 400, body: { error: `Max override: ${OVERRIDE_MAX_MINUTES} min` } };
    }
    minutes = parsed;
    overrideUntil = isoLocal(addMinutes(now, minutes));
  }
  if (child) {
    child.override_until = overrideUntil;
    child.personal_blocked = false;
    child.hold = null;
  }
  if (screen) {
    screen.override_until = overrideUntil;
    screen.blocked = false;
    screen.hold = null;
  }
  if (target === 'shared') {
    state.sharedBlocked = false;
    state.sharedOverrideUntil = overrideUntil;
    for (const d of state.sharedDevices) d.blocked = false;
  }
  logAudit(state, now, actor, 'override', target, minutes, null);
  const body: MutationResponse = {
    status: 'ok',
    target,
    override_until: overrideUntil,
    minutes,
  };
  return { http: 200, body };
}

const HOMEWORK_DEFAULT_MINUTES = 120;
const HOMEWORK_BLOCKED_CATEGORIES = ['gaming', 'social', 'streaming'];

interface HomeworkPayload {
  target?: unknown;
  action?: unknown;
  minutes?: unknown;
}

/**
 * POST /screen/homework — {"target":<kid>,"action":"start"|"stop","minutes":120}.
 * Engine parity (handle_homework): start → {"status":"started","target",
 * "until","blocked_categories"}; stop → {"status":"stopped","target"};
 * minutes defaults to 120, must be a positive integer; kid targets only.
 */
export function applyHomework(
  state: DemoState,
  actor: string,
  now: Date,
  payload: HomeworkPayload,
): Reply {
  const target = typeof payload.target === 'string' ? payload.target : '';
  if (!findChild(state, target)) {
    return { http: 400, body: { error: `Unknown family member: ${target}` } };
  }
  const action = payload.action === undefined ? 'start' : payload.action;

  if (action === 'start') {
    const minutes = parseMinutes(payload.minutes ?? HOMEWORK_DEFAULT_MINUTES);
    if (minutes === null) {
      return { http: 400, body: { error: 'minutes must be a positive integer' } };
    }
    const until = isoLocal(addMinutes(now, minutes));
    state.homework[target] = until;
    logAudit(state, now, actor, 'homework', target, minutes, null);
    const body: HomeworkResponse = {
      status: 'started',
      target,
      until,
      blocked_categories: HOMEWORK_BLOCKED_CATEGORIES,
    };
    return { http: 200, body };
  }

  if (action === 'stop') {
    delete state.homework[target];
    logAudit(state, now, actor, 'homework_stop', target, null, null);
    const body: HomeworkResponse = { status: 'stopped', target };
    return { http: 200, body };
  }

  return { http: 400, body: { error: 'action must be start or stop' } };
}

// ── Schedule layer write (POST /screen/schedule/{target}) ───────

const VALID_SCHEDULE_LAYERS: readonly ScheduleLayerId[] = [
  'weekday',
  'friday',
  'saturday',
  'sunday',
  'weekend',
  'holiday',
  'study_mode',
];

/** Engine parity with _validate_hhmm: strict "HH:MM", 00:00-23:59. */
function validHhmm(raw: unknown): raw is string {
  return typeof raw === 'string' && /^([01]\d|2[0-3]):[0-5]\d$/.test(raw);
}

interface ScheduleWritePayload {
  layer?: unknown;
  curfew?: unknown;
  wake?: unknown;
}

/**
 * POST /screen/schedule/{target} — {"layer","curfew","wake"}. Updates
 * exactly one layer on one member; when that layer is the one currently in
 * effect, the member's effective curfew/wake (and status view) follow.
 */
export function applyScheduleWrite(
  state: DemoState,
  actor: string,
  now: Date,
  target: string,
  payload: ScheduleWritePayload,
): Reply {
  const layer = payload.layer as ScheduleLayerId;
  if (typeof payload.layer !== 'string' || !VALID_SCHEDULE_LAYERS.includes(layer)) {
    return {
      http: 400,
      body: { error: `layer must be one of ${JSON.stringify(VALID_SCHEDULE_LAYERS)}` },
    };
  }
  if (!validHhmm(payload.curfew)) {
    return { http: 400, body: { error: 'curfew must be HH:MM' } };
  }
  if (!validHhmm(payload.wake)) {
    return { http: 400, body: { error: 'wake must be HH:MM' } };
  }
  const sched = state.schedules[target];
  if (!sched) {
    return {
      http: 400,
      body: {
        error: `unknown target: ${target}`,
        valid_family: Object.keys(state.schedules).sort(),
        valid_screens: state.screens.map((s) => s.key).sort(),
      },
    };
  }

  const before: Record<string, string> = Object.fromEntries(
    Object.entries(sched[layer]).map(([k, v]) => [k, String(v)]),
  );
  // study_mode preserves extra keys (enabled/until) — engine parity.
  const next: ScheduleLayer =
    layer === 'study_mode'
      ? { ...sched.study_mode, curfew: payload.curfew, wake: payload.wake }
      : { curfew: payload.curfew, wake: payload.wake };
  sched[layer] = next;
  const after: Record<string, string> = Object.fromEntries(
    Object.entries(next).map(([k, v]) => [k, String(v)]),
  );

  // Keep the effective view honest when the edited layer is live now.
  if (sched.schedule_type === layer) {
    sched.effective_curfew = payload.curfew;
    sched.effective_wake = payload.wake;
    const child = findChild(state, target);
    if (child) {
      child.curfew = payload.curfew;
      child.wake = payload.wake;
      child.minutes_until_curfew = minutesUntil(now, payload.curfew);
    }
  }

  logAudit(state, now, actor, 'schedule', target, null, `${layer} ${payload.curfew}→${payload.wake}`);
  const body: ScheduleWriteResponse = {
    ok: true,
    target,
    layer,
    before,
    after,
    snapshot_path: 'demo://devices.yaml.snapshot',
  };
  return { http: 200, body };
}

// ── Slow lane (POST /screen/slowlane · DELETE /screen/slowlane/{target}) ──

const SLOWLANE_MBIT_MAX = 50;
const SLOWLANE_MINUTES_MAX = 480;

interface SlowlanePayload {
  target?: unknown;
  mbit?: unknown;
  duration_minutes?: unknown;
}

/** Slow-lane targets are members or screens (engine v4 Task 11) — never 'all'/'shared'. */
function slowlaneTarget(
  state: DemoState,
  target: string,
): ChildStatus | ScreenStatus | undefined {
  return findChild(state, target) ?? findScreen(state, target);
}

/**
 * POST /screen/slowlane — {"target":<kid>|<screen>,"mbit":1-50,
 * "duration_minutes":1-480}. Duration is REQUIRED (nothing indefinite in
 * v4). Throttle is not a block: no hold, audit row only, and status
 * exposes `slowlane: {mbit, expires_at}` while active.
 */
export function applySlowlane(
  state: DemoState,
  actor: string,
  now: Date,
  payload: SlowlanePayload,
): Reply {
  const target = typeof payload.target === 'string' ? payload.target : '';
  const entry = slowlaneTarget(state, target);
  if (!entry) {
    return {
      http: 400,
      body: {
        error: `unknown target: ${target}`,
        valid: [...state.children.map((c) => c.name), ...state.screens.map((s) => s.key)],
      },
    };
  }
  const mbit = parseMinutes(payload.mbit); // same "positive integer" rule
  if (mbit === null || mbit > SLOWLANE_MBIT_MAX) {
    return { http: 400, body: { error: `mbit must be an integer 1-${SLOWLANE_MBIT_MAX}` } };
  }
  if (payload.duration_minutes === undefined) {
    return { http: 400, body: { error: 'duration required: pass duration_minutes' } };
  }
  const minutes = parseMinutes(payload.duration_minutes);
  if (minutes === null || minutes > SLOWLANE_MINUTES_MAX) {
    return {
      http: 400,
      body: { error: `duration_minutes must be an integer 1-${SLOWLANE_MINUTES_MAX}` },
    };
  }

  const expiresAt = isoLocal(addMinutes(now, minutes));
  entry.slowlane = { mbit, expires_at: expiresAt };
  logAudit(state, now, actor, 'slowlane', target, minutes, `${mbit} Mbit/s`);
  const body: SlowlaneResponse = {
    status: 'slowlane',
    target,
    mbit,
    expires_at: expiresAt,
    results: okResults(macsFor(state, target)),
    failures: [],
  };
  return { http: 200, body };
}

/** DELETE /screen/slowlane/{target} — lift the throttle (idempotent). */
export function applySlowlaneLift(
  state: DemoState,
  actor: string,
  now: Date,
  target: string,
): Reply {
  const entry = slowlaneTarget(state, target);
  if (!entry) {
    return { http: 400, body: { error: `unknown target: ${target}` } };
  }
  entry.slowlane = null;
  logAudit(state, now, actor, 'slowlane_lift', target, null, null);
  const body: SlowlaneResponse = {
    status: 'slowlane_lifted',
    target,
    results: okResults(macsFor(state, target)),
    failures: [],
  };
  return { http: 200, body };
}

// ── Error injection (?inject=502|partial|slow) ──────────────────

/**
 * Injected partial failure: HTTP 502 + non-empty failures[] + status
 * suffixed `_partial` (the engine's fan-out drift contract). Injection
 * NEVER mutates state — an honest failure changes nothing.
 */
export function injectedPartial(action: string, target: string | null): Reply {
  const failedLeg = {
    mac: DEMO_MACS.consoleSwitch,
    ok: false,
    error: 'bridge timeout (injected)',
  };
  const body: MutationResponse = {
    status: `${action}_partial`,
    results: [{ mac: DEMO_MACS.salonTv, ok: true, error: null }, failedLeg],
    failures: [failedLeg],
    ...(target !== null ? { target } : {}),
  };
  return { http: 502, body };
}

export function injected502(): Reply {
  return { http: 502, body: { error: 'injected server error (demo)' } };
}
