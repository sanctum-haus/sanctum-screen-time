import { createFileRoute } from '@tanstack/react-router'
import { useQuery } from '@tanstack/react-query'
import { LiveStatus } from '@/features/screen-time/LiveStatus'
import { EnforcementChart } from '@/features/screen-time/EnforcementChart'
import { ScheduleCardWithEdit } from '@/features/screen-time/ScheduleCardWithEdit'
import { StudyModeCard } from '@/features/screen-time/StudyModeCard'
import { DevicesEditor } from '@/features/screen-time/DevicesEditor'
import { screenStatusQuery } from '@/features/screen-time/screen-time.queries'
import { ToastProvider } from '@/features/screen-time/_ui/toast'

export const Route = createFileRoute('/_dashboard/screen-time')({
  component: ScreenTimePage,
})

function ScreenTimePage() {
  return (
    <ToastProvider>
      <ScreenTimePageBody />
    </ToastProvider>
  )
}

function ScreenTimePageBody() {
  // Use the same status query the LiveStatus consumes so we get
  // request deduplication for free.
  const { data: status } = useQuery(screenStatusQuery)

  return (
    <div>
      <div>
        <h1 className="text-2xl font-bold text-gray-100">Screen Time</h1>
        <p className="mt-1 text-sm text-gray-400">
          Force Flow parental controls and enforcement
        </p>
      </div>

      {/* 1. Live status — unchanged */}
      <div className="mt-6">
        <LiveStatus />
      </div>

      {/* 2. Study Mode per child — new */}
      {status && status.children.length > 0 && (
        <div className="mt-4 space-y-4">
          {status.children.map((child) => (
            <StudyModeCard key={child.name} child={child} status={status} />
          ))}
        </div>
      )}

      {/* 3. Schedule (read) + Edit affordance — wrapped, original card untouched */}
      <div className="mt-4">
        <ScheduleCardWithEdit target="jordan" />
      </div>

      {/* 4. Devices per screen — new, collapsed by default */}
      {status && (
        <div className="mt-4">
          <DevicesEditor />
        </div>
      )}

      {/* 5. Enforcement history — unchanged */}
      <div className="mt-4">
        <EnforcementChart />
      </div>
    </div>
  )
}
