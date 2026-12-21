/*
 * Engine payload shapes — SINGLE SOURCE OF TRUTH for the app AND demo/server.mjs
 * (plan: "types.ts single source", no drift by construction).
 *
 * Mirrors screen_time.py v4 responses: /screen/status, /screen/coverage,
 * /screen/limits, /screen/audit, and the mutation endpoints
 * (/screen/pause|resume|block|unblock|override).
 */

/** A hold on a target — v4 doctrine: every hold visible with owner + expiry. */
export interface Hold {
  target: string;
  /** Who placed it — token identity, e.g. "papa", "maman", "engine:curfew". */
  created_by: string;
  /** ISO 8601. */
  created_at: string;
  /** ISO 8601 — null means "jusqu'au réveil" (until the wake schedule fires). */
  expires_at: string | null;
  reason: string | null;
}

/** Budget view for one child (devices.yaml family.<kid>.budget — absent = off). */
export interface Budget {
  daily_minutes: number;
  used_minutes: number;
  remaining_minutes: number;
  warn_at_pct: number | null;
  /** SHADOW by default; true only when budget_enforce is armed. */
  enforced: boolean;
}

/**
 * Active slow-lane throttle on a target (spec §P5 / engine v4 Task 11).
 * Exposed in /screen/status while active; the box-side TTL is authoritative.
 */
export interface Slowlane {
  mbit: number;
  /** ISO 8601 — throttle auto-lifts at this time. */
  expires_at: string;
}

/** One child in /screen/status.children — field names match the engine handler. */
export interface ChildStatus {
  name: string;
  curfew: string | null;
  wake: string | null;
  schedule_type: string;
  curfew_active: boolean;
  phone_on_wifi: boolean;
  phone_idle_seconds: number | null;
  considered_awake: boolean;
  personal_blocked: boolean;
  minutes_until_curfew: number;
  override_until: string | null;
  wind_down_minutes: number | null;
  wind_down_mbit: number | null;
  /** v4: present when a manual hold is active on this child. */
  hold: Hold | null;
  /** v4: present when devices.yaml configures a budget for this child. */
  budget: Budget | null;
  /** v4: present while a slow-lane throttle is active on this child. */
  slowlane: Slowlane | null;
}

/** One shared device in /screen/status.shared_devices. */
export interface SharedDeviceStatus {
  key: string;
  name: string;
  mac: string;
  online: boolean;
  blocked: boolean;
}

/**
 * Console-native playtime on a screen row. Present for a PS5 (`psn`), a
 * Switch (`nintendo`), or an Xbox (`xbox`). `blocked` is that maker's lock, separate from the
 * network `blocked` flag. The engine never writes these settings.
 */
export interface ConsolePlaytime {
  blocked: boolean | null;
  reason: string;
  configured?: boolean;
  remaining_seconds?: number | null;
  today_limit_seconds?: number | null;
  used_today_seconds?: number | null;
  error?: string | null;
}

/** One screen (grouped device set) in /screen/status.screens. */
export interface ScreenStatus {
  key: string;
  name: string;
  curfew: string | null;
  wake: string | null;
  schedule_type: string;
  curfew_active: boolean;
  blocked: boolean;
  minutes_until_curfew: number;
  override_until: string | null;
  device_count: number;
  /** v4: present when a manual hold is active on this screen. */
  hold: Hold | null;
  /** v4: present while a slow-lane throttle is active on this screen. */
  slowlane: Slowlane | null;
  /** Sony playtime. Present on a PS5 screen. */
  psn?: ConsolePlaytime;
  /** Nintendo playtime. Present on a Switch screen. */
  nintendo?: ConsolePlaytime;
  /** Microsoft Family Safety playtime. Present on an Xbox screen. */
  xbox?: ConsolePlaytime;
}

export interface DiscoveredDevice {
  mac: string;
  name?: string;
  category?: string;
  last_seen?: string;
}

/** GET /screen/status */
export interface StatusResponse {
  timestamp: string;
  children: ChildStatus[];
  shared_devices: SharedDeviceStatus[];
  shared_blocked: boolean;
  shared_override_until: string | null;
  screens: ScreenStatus[];
  recently_discovered: DiscoveredDevice[];
}

/** Enforcement-rung state for the coverage badges (réseau / miroir / agent). */
export type RungState = 'ok' | 'stale' | 'missing' | 'unknown';

/** Per-device rung coverage in GET /screen/coverage. */
export interface DeviceCoverage {
  target: string;
  name: string;
  network: RungState;
  mirror: RungState;
  agent: RungState;
  /** ISO 8601 of the last agent heartbeat, when an agent exists. */
  agent_last_beat: string | null;
  /** True when the schedule changed after the mirror was configured. */
  mirror_stale: boolean;
  /** Kid this personal device belongs to (engine emits it for personal rows). */
  owner?: string;
  /** Shared-device key this row belongs to (engine emits it for shared rows). */
  shared_key?: string;
  /** Screen key this row belongs to (engine emits it for screen rows). */
  screen_key?: string;
}

/** GET /screen/coverage */
export interface CoverageResponse {
  timestamp: string;
  devices: DeviceCoverage[];
}

/** Per-group usage row inside GET /screen/limits. */
export interface LimitGroup {
  used_minutes: number;
  cap_minutes: number | null;
  remaining_minutes: number | null;
  session_minutes: number;
}

/** GET /screen/limits?member=<kid> — field names match the engine handler. */
export interface LimitsResponse {
  member: string;
  date: string;
  groups: Record<string, LimitGroup>;
  credit_balance_minutes: number;
  earned_today: { educational: number; steps: number };
  enforced: boolean;
}

/** One row of GET /screen/audit?days=7 (v4 mutation audit trail). */
export interface AuditEntry {
  ts: string;
  actor: string;
  action: string;
  target: string;
  minutes: number | null;
  detail: string | null;
}

/** GET /screen/audit */
export interface AuditResponse {
  days: number;
  entries: AuditEntry[];
}

/**
 * One failed leg of a fan-out mutation. The engine emits
 * {mac, ok, error} outcome rows and {mac, stage, error} cleanup rows;
 * this covers both.
 */
export interface Failure {
  mac?: string;
  target?: string;
  stage?: string;
  ok?: boolean;
  error: string | null;
}

/**
 * Response body of mutation endpoints (pause/resume/block/unblock/override).
 * Engine contract: any partial failure → HTTP 502 with a non-empty
 * `failures` array and status suffixed `_partial`.
 */
export interface MutationResponse {
  status: string;
  target?: string;
  results?: { mac: string; ok: boolean; error: string | null }[];
  failures?: Failure[];
  override_until?: string;
  minutes?: number;
}

/**
 * POST /screen/homework — {"target","action":"start"|"stop","minutes"}.
 * Engine handle_homework replies {"status":"started","target","until",
 * "blocked_categories"} on start, {"status":"stopped","target"} on stop.
 */
export interface HomeworkResponse {
  status: string;
  target: string;
  /** ISO 8601 — present on start. */
  until?: string;
  blocked_categories?: string[];
}

// ── Schedules (GET /screen/schedule + POST /screen/schedule/{target}) ──

/**
 * Standing week, parent order. Precedence is the engine's, highest first:
 * study_mode, holiday, friday/saturday/sunday, weekend (only when that
 * named day is absent), weekday (Monday–Thursday).
 */
export const SCHEDULE_LAYERS = [
  'weekday',
  'friday',
  'saturday',
  'sunday',
  'weekend',
  'holiday',
  'study_mode',
] as const;
export type ScheduleLayerId = (typeof SCHEDULE_LAYERS)[number];

/**
 * One layer of a member's week. The engine emits `{}` for an unset layer;
 * `curfew`/`wake` are "HH:MM" wall-clock strings.
 */
export interface ScheduleLayer {
  curfew?: string;
  wake?: string;
  /** study_mode extras — preserved by the engine's layer write. */
  enabled?: boolean;
  until?: string;
}

/** One member inside GET /screen/schedule.schedules. */
export interface MemberSchedule {
  effective_curfew: string | null;
  effective_wake: string | null;
  /** Which layer is in effect right now (matches a ScheduleLayerId). */
  /**
   * Layer in effect right now. The engine says `study` for an active
   * study_mode; every other value matches a ScheduleLayerId.
   */
  schedule_type: string;
  weekday: ScheduleLayer;
  friday: ScheduleLayer;
  saturday: ScheduleLayer;
  sunday: ScheduleLayer;
  weekend: ScheduleLayer;
  holiday: ScheduleLayer;
  study_mode: ScheduleLayer;
}

/** GET /screen/schedule — one card per child, every standing layer. */
export interface ScheduleResponse {
  today: string;
  date: string;
  is_weekend_night: boolean;
  is_holiday: boolean;
  holiday_name: string | null;
  schedules: Record<string, MemberSchedule>;
}

/**
 * POST /screen/schedule/{target} — body {layer, curfew, wake}; reply from
 * the engine's handle_screen_schedule_write.
 */
export interface ScheduleWriteResponse {
  ok: boolean;
  target: string;
  layer: string;
  before: Record<string, string>;
  after: Record<string, string>;
  snapshot_path?: string;
}

// ── Slow lane (POST /screen/slowlane + DELETE /screen/slowlane/{target}) ──

/**
 * POST /screen/slowlane {target, mbit: 1-50, duration_minutes: 1-480}
 * (duration REQUIRED — nothing indefinite exists in v4) and
 * DELETE /screen/slowlane/{target} to lift. Fan-out contract mirrors the
 * other mutations: partial failure → 502 + failures[].
 */
export interface SlowlaneResponse {
  status: string;
  target: string;
  /** Present on POST success. */
  mbit?: number;
  /** ISO 8601 — present on POST success. */
  expires_at?: string;
  results?: { mac: string; ok: boolean; error: string | null }[];
  failures?: Failure[];
}
