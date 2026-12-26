/*
 * The shapes of the engine's answers, for the app and for its demo server.
 *
 * ../contract/engine.json holds real answers of the engine. The Python test
 * tests/test_app_contract.py writes that file and compares the engine with it;
 * contract.test.tsx compares these types and the screens with it. A changed
 * answer turns a test red, before a parent taps a button that does nothing.
 *
 * Times are the engine's local clock, ISO 8601 without an offset.
 */

/**
 * What keeps a target closed. All five fields are null while nothing does.
 * With more than one hold, the engine names the strongest:
 * manual, then pause, then homework, then curfew.
 */
export interface HoldFields {
  hold_kind: string | null;
  /** `parent`, or `system` for the curfew. */
  held_by: string | null;
  held_since: string | null;
  /** Null for a curfew: the schedule ends it, at `next_wake`. */
  hold_expires_at: string | null;
  hold_reason: string | null;
  /** The hold ends in a curfew, and that one ends at this moment. Else null. */
  then_curfew_until: string | null;
}

/** Screen budget of one child. The key is absent when none is set. */
export interface Budget {
  daily_minutes: number;
  used_minutes: number;
  remaining_minutes: number;
  warn_at_pct: number;
  /** False: the minutes are counted, and a spent budget stops nothing. */
  armed: boolean;
}

/** A throttle that is active now. The firewall lifts it by itself. */
export interface Slowlane {
  mbit: number;
  expires_at: string;
}

/**
 * The copy of the schedule that a parent typed into a device's own parental
 * controls. `stale`: the schedule changed here after that.
 */
export interface Mirror {
  platform: string;
  configured_at: string | null;
  stale: boolean;
}

/** One child in GET /screen/status. */
export interface ChildStatus extends HoldFields {
  name: string;
  /** The curfew that runs, or the next one before noon of tomorrow. Null: none comes. */
  curfew: string | null;
  /** When that curfew ends. */
  wake: string | null;
  /** When a closed device opens again. Friday's curfew ends at Saturday's hour. */
  next_wake: string;
  schedule_type: string;
  curfew_active: boolean;
  phone_on_wifi: boolean;
  phone_idle_seconds: number | null;
  considered_awake: boolean;
  /** The child's own devices are closed on the firewall. */
  personal_blocked: boolean;
  /**
   * The groups that a spent limit or budget closes now, as `gaming`. Empty: none.
   * An engine that is older than the app does not send it.
   */
  limits_closed?: string[];
  minutes_until_curfew: number;
  override_until: string | null;
  /** 0 = no wind-down. */
  wind_down_minutes: number;
  wind_down_mbit: number;
  budget?: Budget;
  mirror?: Mirror;
  slowlane?: Slowlane;
}

/**
 * One shared device in GET /screen/status. The engine holds, opens and slows
 * all shared devices as one group, so these fields are equal on every row.
 */
export interface SharedDeviceStatus extends HoldFields {
  key: string;
  name: string;
  mac: string;
  online: boolean;
  blocked: boolean;
  next_wake: string;
  slowlane?: Slowlane;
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

/** One screen (a TV, a console, or a group of devices) in GET /screen/status. */
export interface ScreenStatus extends HoldFields {
  key: string;
  name: string;
  curfew: string | null;
  wake: string | null;
  next_wake: string;
  schedule_type: string;
  curfew_active: boolean;
  blocked: boolean;
  minutes_until_curfew: number;
  override_until: string | null;
  device_count: number;
  mirror?: Mirror;
  slowlane?: Slowlane;
  /** Sony playtime. Present on a PS5 screen. */
  psn?: ConsolePlaytime;
  /** Nintendo playtime. Present on a Switch screen. */
  nintendo?: ConsolePlaytime;
  /** Microsoft Family Safety playtime. Present on an Xbox screen. */
  xbox?: ConsolePlaytime;
}

/** A device that the firewall saw and no person claimed. */
export interface DiscoveredDevice {
  mac: string;
  name: string;
  ip: string;
  category: string;
  manufacturer: string;
  first_seen: string;
  last_seen: string;
  online: boolean;
  auto_assigned: boolean;
  fw_groups: string[];
  fw_exempt_group: string | null;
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

/** One device in GET /screen/coverage: how firmly the network can close it. */
export interface DeviceCoverage {
  mac: string;
  name: string;
  /** `hard-pause` (all traffic), `services-dns` (a filter) or `presence-only` (nothing). */
  enforcement_class: string;
  /** What the firewall confirmed last. Null: this device was never checked. */
  last_verified_block: boolean | null;
  known_bypasses: string[];
  /** Exactly one of the three says where the device belongs. */
  owner?: string;
  shared_key?: string;
  screen_key?: string;
}

/** GET /screen/coverage */
export interface CoverageResponse {
  timestamp: string;
  devices: DeviceCoverage[];
  /** Number of devices per enforcement class. */
  summary: Record<string, number>;
  global_caveats: string[];
}

/** One category in GET /screen/limits. */
export interface LimitGroup {
  used_minutes: number;
  /** Null: this category has no limit. */
  cap_minutes: number | null;
  remaining_minutes: number | null;
  session_minutes: number;
}

/** GET /screen/limits?member=<child> */
export interface LimitsResponse {
  member: string;
  date: string;
  groups: Record<string, LimitGroup>;
  credit_balance_minutes: number;
  earned_today: { educational: number; steps: number };
  /** False: the limits are counted, and a spent limit stops nothing. */
  enforced: boolean;
  budget?: Budget;
}

/** One request in the log of GET /screen/audit, refused ones included. */
export interface AuditEntry {
  id: number;
  ts: string;
  /** `parent`, `loopback`, `kid:<name>`, `agent:<device>`, `forwarded:<ip>` or `unknown`. */
  actor: string;
  method: string;
  path: string;
  /** A key, `kids`, or a JSON list of names. */
  target: string | null;
  /** The request's body as JSON text, cut after 300 characters. */
  summary: string | null;
  /** The HTTP status that the engine answered. */
  status: number;
}

/** GET /screen/audit?days=7, newest first, 500 rows at most. */
export interface AuditResponse {
  period_days: number;
  since: string;
  entries: AuditEntry[];
  count: number;
}

/** One device that did not obey. */
export interface Failure {
  mac?: string;
  target?: string;
  /** The device's own name, when the home's settings give it one. */
  name?: string;
  error: string | null;
}

/**
 * What the maker of a console did with a parent's wish: Sony, Microsoft and
 * Nintendo count the time too. `failed`, or a last read that failed: nothing.
 */
export interface ConsoleAnswer {
  service: string;
  status: string;
  reason?: string;
}

/** The body of POST /screen/pause. Every pause has an end, so one of the two is there. */
export type PauseRequest = { who: 'kids' | string[] } & (
  | { duration_minutes: number }
  | { until: 'wake' }
);

/**
 * POST /screen/pause {who, duration_minutes | until: "wake"}.
 * Some devices refused: HTTP 207, and the others are paused. All refused: 502.
 */
export interface PauseResponse {
  status: string;
  /** The targets that are paused now: names, screen keys, `shared`. */
  paused: string[];
  failures: Failure[];
  /** The last end among the paused targets. */
  expires_at: string | null;
  consoles?: ConsoleAnswer[];
}

/** POST /screen/resume {who}. Ends a pause, not a curfew and not a block. */
export interface ResumeResponse {
  status: string;
  resumed: string[];
  /** Their pause is over, and something else still holds them. */
  still_blocked: { target: string; reason: string }[];
  failures: Failure[];
  consoles?: ConsoleAnswer[];
}

/**
 * POST /screen/block, /screen/unblock {target} and /screen/override {target, minutes | until}.
 * A block or an unblock that a device refused: HTTP 502. More time counts at
 * once: HTTP 200, and the engine asks the device in `failures` again.
 */
export interface MutationResponse {
  status: string;
  target: string;
  macs?: string[];
  failures?: Failure[];
  expires_at?: string;
  override_until?: string;
  minutes?: number;
  consoles?: ConsoleAnswer[];
}

/**
 * POST /screen/homework {target, action: "start" | "stop", minutes?}
 * It counts at once: HTTP 200, and the engine asks the device in `failures` again.
 */
export interface HomeworkResponse {
  status: string;
  target: string;
  until?: string;
  blocked_categories?: string[];
  failures?: Failure[];
}

/** GET /screen/homework/status: the children whose homework time was started. */
export type HomeworkStatusResponse = Record<
  string,
  { active: boolean; until: string; remaining_minutes: number }
>;

/** POST /screen/mirror/<target> {platform}: the hours were copied to the device. */
export interface MirrorResponse {
  ok: boolean;
  target: string;
  mirror: { platform: string; configured_at: string; schedule_hash: string };
  snapshot_path: string;
}

// ── Schedules (GET /screen/schedule + POST /screen/schedule/{target}) ──

/**
 * Standing week, parent order. Precedence is the engine's, highest first:
 * study_mode, holiday, friday/saturday/sunday, weekend (Friday and Saturday
 * evening, when that named day is absent), weekday (every other evening).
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
  /** study_mode extras, kept when the layer is written. */
  enabled?: boolean;
  until?: string;
}

/** One member inside GET /screen/schedule.schedules. */
export interface MemberSchedule {
  effective_curfew: string | null;
  effective_wake: string | null;
  /**
   * Layer in effect right now. The engine says `study` for an active
   * study_mode and `legacy` for a child without layers; every other value
   * matches a ScheduleLayerId.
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

/** GET /screen/schedule: one card per child, every standing layer. */
export interface ScheduleResponse {
  today: string;
  date: string;
  is_weekend_night: boolean;
  is_holiday: boolean;
  holiday_name: string | null;
  schedules: Record<string, MemberSchedule>;
}

/** POST /screen/schedule/{target} {layer, curfew, wake} */
export interface ScheduleWriteResponse {
  ok: boolean;
  target: string;
  layer: string;
  before: Record<string, string>;
  after: Record<string, string>;
  snapshot_path: string;
}

// ── Slow lane ──

/**
 * POST /screen/slowlane {target, mbit: 1-50, duration_minutes: 1-480}, and
 * DELETE /screen/slowlane/{target} to lift it. A device that refuses: 502
 * with `failures`. A firewall that cannot throttle: 501.
 */
export interface SlowlaneResponse {
  status: string;
  target: string;
  mbit?: number;
  expires_at?: string;
  throttled?: string[];
}
