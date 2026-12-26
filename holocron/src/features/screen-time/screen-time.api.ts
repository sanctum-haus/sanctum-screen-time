import { createServerFn } from '@tanstack/react-start'

const FORCE_FLOW_BASE = 'http://127.0.0.1:4077'

async function fetchForceFlow<T>(path: string): Promise<T> {
  const res = await fetch(`${FORCE_FLOW_BASE}${path}`)
  if (!res.ok) throw new Error(`Force Flow ${path}: ${res.status}`)
  return res.json() as Promise<T>
}

async function postForceFlow<T>(path: string, body: unknown): Promise<T> {
  const res = await fetch(`${FORCE_FLOW_BASE}${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  })
  if (!res.ok) {
    let detail = ''
    try {
      const j = await res.json()
      detail = j && typeof j === 'object' ? ` — ${JSON.stringify(j)}` : ''
    } catch {
      try {
        detail = ` — ${await res.text()}`
      } catch {
        /* ignore */
      }
    }
    throw new Error(`Force Flow ${path}: ${res.status}${detail}`)
  }
  return res.json() as Promise<T>
}

// --- Types ---

export interface ScreenChild {
  name: string
  curfew: string | null   // null: no curfew comes before noon of tomorrow
  wake: string | null
  schedule_type: string
  curfew_active: boolean
  phone_on_wifi: boolean
  considered_awake: boolean
  minutes_until_curfew: number
}

export interface ScreenDevice {
  key: string
  name: string
  curfew: string | null
  blocked: boolean
  device_count: number
}

export interface ScreenStatus {
  children: ScreenChild[]
  shared_devices: string[]
  shared_blocked: boolean
  screens: ScreenDevice[]
}

export interface EnforcementDay {
  date: string
  blocks: number
  overrides: number
}

export interface ScreenDigest {
  nights_enforced: number
  total_blocks: number
  overrides_used: number
  credits_earned: number
}

export interface CreditEntry {
  date: string
  reason: string
  amount: number
}

export interface ScreenCredits {
  balance: number
  history: CreditEntry[]
}

export interface ScheduleTimes {
  curfew: string
  wake: string
}

export interface ScreenSchedule {
  child: string
  weekday: ScheduleTimes
  weekend: ScheduleTimes
  holiday: ScheduleTimes
  effective: ScheduleTimes & { schedule_type: string }
}

export interface HomeworkStatus {
  active: boolean
  child: string | null
  started_at: string | null
  duration_minutes: number | null
}

export interface GuestDevice {
  mac: string
  name: string
  added_at: string
}

// --- Server Functions ---

export const getScreenStatus = createServerFn({ method: 'GET' }).handler(
  async () => {
    return fetchForceFlow<ScreenStatus>('/screen/status')
  },
)

export const getScreenReport = createServerFn({ method: 'GET' }).handler(
  async () => {
    return fetchForceFlow<EnforcementDay[]>('/screen/report?days=30')
  },
)

export const getScreenDigest = createServerFn({ method: 'GET' }).handler(
  async () => {
    return fetchForceFlow<ScreenDigest>('/screen/digest?days=7')
  },
)

export const getScreenSchedule = createServerFn({ method: 'GET' }).handler(
  async () => {
    return fetchForceFlow<ScreenSchedule>('/screen/schedule?child=jordan')
  },
)

export const getHomeworkStatus = createServerFn({ method: 'GET' }).handler(
  async () => {
    return fetchForceFlow<HomeworkStatus>('/screen/homework/status')
  },
)

export const getScreenGuests = createServerFn({ method: 'GET' }).handler(
  async () => {
    return fetchForceFlow<GuestDevice[]>('/screen/guests')
  },
)

export const getScreenCredits = createServerFn({ method: 'GET' }).handler(
  async () => {
    return fetchForceFlow<ScreenCredits>('/screen/credits?target=jordan')
  },
)

// --- Write Endpoints (editor surface) ---

// Backend contract notes:
//   POST /screen/study-mode/{child}      -> setStudyMode
//   POST /screen/schedule/{target}       -> setSchedule (target = child name OR screen id)
//   POST /screen/screens/{screen}/macs   -> updateScreenMacs (add | remove | set)
// All three return { ok: true, ..., snapshot_path: string } on success so the
// operator can roll back a misclick from the on-disk YAML snapshot.

export const STUDY_MODE_DEFAULT_SCREENS = [
  'gaming_pc',
  'nintendo_switch_1',
  'nintendo_switch_2',
  'steam_deck',
  'basement_appletv',
  'first_floor_appletv',
] as const

export interface SetStudyModeBody {
  enabled?: boolean
  curfew?: string // HH:MM
  wake?: string // HH:MM
  until?: string | null // YYYY-MM-DD, null = no expiry
  screens?: string[]
}

export interface SetStudyModeResult {
  ok: true
  applied_to: string[]
  snapshot_path: string
}

// Note on the createServerFn chain: TanStack Start types require an
// `.inputValidator()` step for POST functions that accept a `data` payload.
// We use a pass-through validator (no schema validation) — the operator
// surface is small and the runtime payload is already shape-checked by the
// Force Flow backend.
export const setStudyMode = createServerFn({ method: 'POST' })
  .inputValidator((d: { child: string; body: SetStudyModeBody }) => d)
  .handler(async ({ data }) => {
    return postForceFlow<SetStudyModeResult>(
      `/screen/study-mode/${encodeURIComponent(data.child)}`,
      data.body,
    )
  })

export type ScheduleLayer = 'weekday' | 'weekend' | 'holiday' | 'study_mode'

export interface SetScheduleBody {
  layer: ScheduleLayer
  curfew: string // HH:MM
  wake: string // HH:MM
}

export interface SetScheduleResult {
  ok: true
  target: string
  layer: ScheduleLayer
  before: ScheduleTimes
  after: ScheduleTimes
  snapshot_path: string
}

export const setSchedule = createServerFn({ method: 'POST' })
  .inputValidator((d: { target: string; body: SetScheduleBody }) => d)
  .handler(async ({ data }) => {
    return postForceFlow<SetScheduleResult>(
      `/screen/schedule/${encodeURIComponent(data.target)}`,
      data.body,
    )
  })

export type UpdateScreenMacsBody =
  | { add: string[] }
  | { remove: string[] }
  | { set: string[] }

export interface UpdateScreenMacsResult {
  ok: true
  screen: string
  before: string[]
  after: string[]
  snapshot_path: string
}

export const updateScreenMacs = createServerFn({ method: 'POST' })
  .inputValidator((d: { screen: string; body: UpdateScreenMacsBody }) => d)
  .handler(async ({ data }) => {
    return postForceFlow<UpdateScreenMacsResult>(
      `/screen/screens/${encodeURIComponent(data.screen)}/macs`,
      data.body,
    )
  })
