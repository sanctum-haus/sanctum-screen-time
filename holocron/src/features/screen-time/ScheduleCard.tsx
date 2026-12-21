import { useQuery } from '@tanstack/react-query'
import { screenScheduleQuery } from './screen-time.queries'
import type { ScheduleTimes } from './screen-time.api'

function TimeBlock({ label, times, isActive }: { label: string; times: ScheduleTimes; isActive: boolean }) {
  return (
    <div
      className={`rounded-lg border px-3 py-2.5 ${
        isActive
          ? 'border-brand-500/50 bg-brand-500/10'
          : 'border-gray-800 bg-gray-900/60'
      }`}
    >
      <p className={`text-[10px] uppercase tracking-wide ${isActive ? 'text-brand-400' : 'text-gray-500'}`}>
        {label}
        {isActive && (
          <span className="ml-1.5 rounded-full bg-brand-500/20 px-1.5 py-0.5 text-[9px] font-medium text-brand-400">
            Active
          </span>
        )}
      </p>
      <div className="mt-1.5 flex items-baseline gap-2">
        <div>
          <p className="text-[10px] text-gray-500">Curfew</p>
          <p className={`text-sm font-medium ${isActive ? 'text-gray-100' : 'text-gray-300'}`}>
            {times.curfew}
          </p>
        </div>
        <span className="text-gray-600">&ndash;</span>
        <div>
          <p className="text-[10px] text-gray-500">Wake</p>
          <p className={`text-sm font-medium ${isActive ? 'text-gray-100' : 'text-gray-300'}`}>
            {times.wake}
          </p>
        </div>
      </div>
    </div>
  )
}

export function ScheduleCard() {
  const { data: schedule, isLoading } = useQuery(screenScheduleQuery)

  if (isLoading) {
    return (
      <div className="h-48 animate-pulse rounded-xl border border-gray-800 bg-gray-900/50" />
    )
  }

  if (!schedule) {
    return (
      <div className="rounded-xl border border-gray-800 bg-gray-900/50 p-4">
        <h3 className="text-sm font-semibold text-gray-300">Schedule</h3>
        <div className="flex h-20 items-center justify-center">
          <p className="text-sm text-gray-500">No schedule data available</p>
        </div>
      </div>
    )
  }

  const activeType = schedule.effective.schedule_type

  return (
    <div className="rounded-xl border border-gray-800 bg-gray-900/50 p-4">
      <div className="flex items-center justify-between">
        <h3 className="text-sm font-semibold text-gray-300">
          Schedule
          <span className="ml-2 text-xs font-normal text-gray-500 capitalize">
            {schedule.child}
          </span>
        </h3>
        <span className="rounded-full bg-gray-800 px-2 py-0.5 text-[10px] font-medium text-gray-400 capitalize">
          {activeType}
        </span>
      </div>

      <div className="mt-3 grid grid-cols-1 gap-2 sm:grid-cols-3">
        <TimeBlock label="Weekday" times={schedule.weekday} isActive={activeType === 'weekday'} />
        <TimeBlock label="Weekend" times={schedule.weekend} isActive={activeType === 'weekend'} />
        <TimeBlock label="Holiday" times={schedule.holiday} isActive={activeType === 'holiday'} />
      </div>
    </div>
  )
}
