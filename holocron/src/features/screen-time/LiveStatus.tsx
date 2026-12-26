import { useQuery } from '@tanstack/react-query'
import { screenStatusQuery, screenDigestQuery, screenCreditsQuery } from './screen-time.queries'
import type { ScreenChild, ScreenDevice } from './screen-time.api'

function StatusDot({ active }: { active: boolean }) {
  return (
    <span
      className={`inline-block h-2 w-2 rounded-full ${
        active ? 'bg-red-400 shadow-[0_0_6px_rgba(248,113,113,0.6)]' : 'bg-emerald-400 shadow-[0_0_6px_rgba(52,211,153,0.6)]'
      }`}
    />
  )
}

function ChildRow({ child }: { child: ScreenChild }) {
  const curfewLabel = child.curfew_active
    ? 'Curfew active'
    : child.minutes_until_curfew > 0
      ? `${child.minutes_until_curfew}m until curfew`
      : 'No curfew'

  return (
    <div className="flex items-center justify-between rounded-lg border border-gray-800 bg-gray-900/60 px-3 py-2.5">
      <div className="flex items-center gap-2.5">
        <StatusDot active={child.curfew_active} />
        <div>
          <p className="text-sm font-medium text-gray-200 capitalize">{child.name}</p>
          <p className="text-xs text-gray-500">
            {child.schedule_type}
            {child.curfew && <> &middot; {child.curfew}&ndash;{child.wake}</>}
          </p>
        </div>
      </div>
      <div className="text-right">
        <p className={`text-xs font-medium ${child.curfew_active ? 'text-red-400' : 'text-emerald-400'}`}>
          {curfewLabel}
        </p>
        <p className="text-[10px] text-gray-500">
          {child.phone_on_wifi ? 'On WiFi' : 'Off WiFi'}
          {child.considered_awake ? ' \u00b7 Awake' : ''}
        </p>
      </div>
    </div>
  )
}

function ScreenRow({ screen }: { screen: ScreenDevice }) {
  return (
    <div className="flex items-center justify-between rounded-lg border border-gray-800 bg-gray-900/60 px-3 py-2">
      <div className="flex items-center gap-2.5">
        <StatusDot active={screen.blocked} />
        <div>
          <p className="text-sm text-gray-300">{screen.name}</p>
          <p className="text-[10px] text-gray-500">{screen.device_count} device{screen.device_count !== 1 ? 's' : ''}</p>
        </div>
      </div>
      <span className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
        screen.blocked
          ? 'bg-red-900/40 text-red-400'
          : 'bg-emerald-900/40 text-emerald-400'
      }`}>
        {screen.blocked ? 'Blocked' : 'Open'}
      </span>
    </div>
  )
}

export function LiveStatus() {
  const { data: status, isLoading: statusLoading } = useQuery(screenStatusQuery)
  const { data: digest } = useQuery(screenDigestQuery)
  const { data: credits } = useQuery(screenCreditsQuery)

  if (statusLoading) {
    return (
      <div className="space-y-4">
        {Array.from({ length: 3 }).map((_, i) => (
          <div key={i} className="h-20 animate-pulse rounded-xl border border-gray-800 bg-gray-900/50" />
        ))}
      </div>
    )
  }

  if (!status) {
    return (
      <div className="rounded-xl border border-gray-800 bg-gray-900/50 p-4">
        <p className="text-sm text-gray-500">Unable to reach Force Flow API</p>
      </div>
    )
  }

  return (
    <div className="space-y-4">
      {/* Digest stats row */}
      {digest && (
        <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
          <DigestStat label="Nights Enforced" value={String(digest.nights_enforced)} accent="text-blue-400" />
          <DigestStat label="Total Blocks" value={String(digest.total_blocks)} accent="text-red-400" />
          <DigestStat label="Overrides Used" value={String(digest.overrides_used)} accent="text-amber-400" />
          <DigestStat label="Credits Balance" value={credits ? String(credits.balance) : String(digest.credits_earned)} accent="text-emerald-400" />
        </div>
      )}

      {/* Children */}
      <div className="rounded-xl border border-gray-800 bg-gray-900/50 p-4">
        <h3 className="text-sm font-semibold text-gray-300">Children</h3>
        <div className="mt-3 space-y-2">
          {status.children.map((child) => (
            <ChildRow key={child.name} child={child} />
          ))}
          {status.children.length === 0 && (
            <p className="text-sm text-gray-500">No children configured</p>
          )}
        </div>
      </div>

      {/* Screens */}
      <div className="rounded-xl border border-gray-800 bg-gray-900/50 p-4">
        <div className="flex items-center justify-between">
          <h3 className="text-sm font-semibold text-gray-300">Screens</h3>
          {status.shared_blocked && (
            <span className="rounded-full bg-red-900/40 px-2 py-0.5 text-[10px] font-medium text-red-400">
              Shared blocked
            </span>
          )}
        </div>
        <div className="mt-3 space-y-2">
          {status.screens.map((screen) => (
            <ScreenRow key={screen.key} screen={screen} />
          ))}
          {status.screens.length === 0 && (
            <p className="text-sm text-gray-500">No screens configured</p>
          )}
        </div>
        {status.shared_devices.length > 0 && (
          <div className="mt-3 border-t border-gray-800 pt-3">
            <p className="text-xs text-gray-500">
              Shared devices: {status.shared_devices.join(', ')}
            </p>
          </div>
        )}
      </div>
    </div>
  )
}

function DigestStat({ label, value, accent }: { label: string; value: string; accent: string }) {
  return (
    <div className="rounded-xl border border-gray-800 bg-gray-900/50 p-4">
      <p className="text-[10px] uppercase tracking-wide text-gray-500">{label}</p>
      <p className={`mt-2 text-xl font-bold ${accent}`}>{value}</p>
    </div>
  )
}
