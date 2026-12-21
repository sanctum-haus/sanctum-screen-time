import { useEffect, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import { useQuery } from '@tanstack/react-query'
import { screenScheduleQuery } from './screen-time.queries'
import {
  setSchedule,
  type ScheduleLayer,
  type ScheduleTimes,
  type SetScheduleResult,
} from './screen-time.api'
import { Button, Field, SnapshotCaption, TimeInput } from './_ui/controls'
import { useToast } from './_ui/toast'

const LAYERS: { key: ScheduleLayer; label: string; hint: string }[] = [
  { key: 'weekday', label: 'Weekday', hint: 'Mon – Thu nights' },
  { key: 'weekend', label: 'Weekend', hint: 'Fri & Sat nights' },
  { key: 'holiday', label: 'Holiday', hint: 'Pedagogical days, school breaks' },
  { key: 'study_mode', label: 'Study Mode', hint: 'Highest-precedence override' },
]

interface ScheduleEditorProps {
  // Either a child name ("jordan") or a screen id ("vrvana_pc"). Backend
  // routes both through the same /screen/schedule/{target} endpoint.
  target: string
  open: boolean
  onClose: () => void
}

export function ScheduleEditor({ target, open, onClose }: ScheduleEditorProps) {
  if (!open) return null
  return <ScheduleEditorDrawer target={target} onClose={onClose} />
}

function ScheduleEditorDrawer({ target, onClose }: { target: string; onClose: () => void }) {
  const { data: schedule, isLoading } = useQuery(screenScheduleQuery)

  // Close on Escape; trap focus loosely via initial autofocus on first input.
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onClose()
    }
    document.addEventListener('keydown', onKey)
    // Lock body scroll while drawer is open — restore on close.
    const prev = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    return () => {
      document.removeEventListener('keydown', onKey)
      document.body.style.overflow = prev
    }
  }, [onClose])

  const layers: Record<ScheduleLayer, ScheduleTimes> = {
    weekday: schedule?.weekday ?? { curfew: '21:30', wake: '07:00' },
    weekend: schedule?.weekend ?? { curfew: '23:00', wake: '09:00' },
    holiday: schedule?.holiday ?? { curfew: '23:00', wake: '09:00' },
    // The status query doesn't surface study_mode times for the schedule
    // overlay; the StudyModeCard above is the source of truth there. We
    // expose it here as a convenience for per-screen editing.
    study_mode: { curfew: '20:00', wake: '07:00' },
  }

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="schedule-editor-title"
      data-testid={`schedule-editor-${target}`}
      className="fixed inset-0 z-40 flex items-stretch justify-end bg-black/60 backdrop-blur-sm"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose()
      }}
    >
      <div className="flex h-full w-full max-w-md flex-col overflow-y-auto border-l border-gray-800 bg-gray-950 shadow-2xl">
        <header className="sticky top-0 z-10 flex items-center justify-between border-b border-gray-800 bg-gray-950/95 px-4 py-3 backdrop-blur">
          <div>
            <h2 id="schedule-editor-title" className="text-sm font-semibold text-gray-100">
              Edit schedule
            </h2>
            <p className="text-xs text-gray-500 capitalize">{target.replace(/_/g, ' ')}</p>
          </div>
          <Button tone="ghost" onClick={onClose} aria-label="Close editor">
            Done
          </Button>
        </header>

        <div className="flex-1 space-y-3 p-4">
          {isLoading && (
            <div className="space-y-2">
              {Array.from({ length: 4 }).map((_, i) => (
                <div key={i} className="h-24 animate-pulse rounded-lg border border-gray-800 bg-gray-900/50" />
              ))}
            </div>
          )}
          {!isLoading &&
            LAYERS.map((l) => (
              <LayerPanel key={l.key} target={target} layer={l.key} label={l.label} hint={l.hint} initial={layers[l.key]} />
            ))}
        </div>
      </div>
    </div>
  )
}

function LayerPanel({
  target,
  layer,
  label,
  hint,
  initial,
}: {
  target: string
  layer: ScheduleLayer
  label: string
  hint: string
  initial: ScheduleTimes
}) {
  const qc = useQueryClient()
  const toast = useToast()
  const [times, setTimes] = useState<ScheduleTimes>(initial)
  const dirty = times.curfew !== initial.curfew || times.wake !== initial.wake
  const invalid = !times.curfew || !times.wake

  // Sync on initial change only if the user hasn't edited this layer yet.
  useEffect(() => {
    if (!dirty) setTimes(initial)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initial.curfew, initial.wake])

  const mutation = useMutation<SetScheduleResult, Error, ScheduleTimes>({
    mutationFn: async (body) =>
      setSchedule({ data: { target, body: { layer, ...body } } }),
    onSuccess: (res) => {
      toast.success(`${label} schedule saved`, { caption: res.snapshot_path })
      qc.invalidateQueries({ queryKey: ['screen-time'] })
    },
    onError: (err) => {
      toast.error(`Could not save ${label} schedule`, { caption: err.message })
    },
  })

  const panelId = `${target}-${layer}`

  return (
    <section
      aria-labelledby={`${panelId}-h`}
      className={`rounded-lg border bg-gray-900/40 p-3 transition ${
        dirty ? 'border-brand-500/40 ring-1 ring-brand-500/20' : 'border-gray-800'
      }`}
    >
      <header className="flex items-baseline justify-between gap-2">
        <h3 id={`${panelId}-h`} className="text-sm font-medium text-gray-200">
          {label}
        </h3>
        <span className="text-[10px] uppercase tracking-wide text-gray-500">{hint}</span>
      </header>

      <div className="mt-3 grid grid-cols-2 gap-2">
        <Field label="Curfew" htmlFor={`${panelId}-curfew`}>
          <TimeInput
            id={`${panelId}-curfew`}
            value={times.curfew}
            onChange={(e) => setTimes((t) => ({ ...t, curfew: e.target.value }))}
            invalid={!times.curfew}
            disabled={mutation.isPending}
          />
        </Field>
        <Field label="Wake" htmlFor={`${panelId}-wake`}>
          <TimeInput
            id={`${panelId}-wake`}
            value={times.wake}
            onChange={(e) => setTimes((t) => ({ ...t, wake: e.target.value }))}
            invalid={!times.wake}
            disabled={mutation.isPending}
          />
        </Field>
      </div>

      <div className="mt-3 flex items-center justify-end gap-2">
        {dirty && (
          <Button
            tone="ghost"
            onClick={() => setTimes(initial)}
            disabled={mutation.isPending}
          >
            Reset
          </Button>
        )}
        <Button
          tone="primary"
          disabled={!dirty || invalid}
          pending={mutation.isPending}
          onClick={() => mutation.mutate(times)}
          data-testid={`schedule-apply-${target}-${layer}`}
        >
          Apply {label}
        </Button>
      </div>

      {mutation.data?.snapshot_path && !mutation.isPending && (
        <SnapshotCaption path={mutation.data.snapshot_path} />
      )}
    </section>
  )
}
