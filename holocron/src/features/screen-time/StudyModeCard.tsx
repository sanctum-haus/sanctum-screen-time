import { useMemo, useState } from 'react'
import { useMutation, useQueryClient } from '@tanstack/react-query'
import {
  setStudyMode,
  STUDY_MODE_DEFAULT_SCREENS,
  type ScreenChild,
  type ScreenDevice,
  type ScreenStatus,
  type SetStudyModeBody,
  type SetStudyModeResult,
} from './screen-time.api'
import { Button, DateInput, Field, SnapshotCaption, Switch, TimeInput } from './_ui/controls'
import { useToast } from './_ui/toast'

interface StudyModeCardProps {
  child: ScreenChild
  status: ScreenStatus
  // Snapshot of the per-child study_mode state read from devices.yaml.
  // Provided by the page-level loader; falls back to sensible defaults.
  initial?: Partial<SetStudyModeBody>
  // Pre-known list of screens this child's study mode targets. If undefined,
  // we fall back to STUDY_MODE_DEFAULT_SCREENS intersected with the screens
  // that exist in `status`.
  targetedScreens?: string[]
}

interface FormState {
  enabled: boolean
  curfew: string
  wake: string
  until: string // empty string = "no expiry"
}

const DEFAULT_FORM: FormState = {
  enabled: false,
  curfew: '20:00',
  wake: '07:00',
  until: '',
}

function todayISO(): string {
  const d = new Date()
  const y = d.getFullYear()
  const m = String(d.getMonth() + 1).padStart(2, '0')
  const day = String(d.getDate()).padStart(2, '0')
  return `${y}-${m}-${day}`
}

function formatUntil(until?: string | null): string {
  if (!until) return 'no expiry'
  // YYYY-MM-DD → "Jun 25, 2026"
  try {
    const d = new Date(`${until}T00:00:00`)
    if (Number.isNaN(d.getTime())) return until
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' })
  } catch {
    return until
  }
}

export function StudyModeCard({ child, status, initial, targetedScreens }: StudyModeCardProps) {
  const qc = useQueryClient()
  const toast = useToast()

  const computedTargets = useMemo(() => {
    const known = new Set(status.screens.map((s) => s.key))
    const candidates = targetedScreens ?? [...STUDY_MODE_DEFAULT_SCREENS]
    return candidates.filter((k) => known.has(k))
  }, [status.screens, targetedScreens])

  const [form, setForm] = useState<FormState>(() => ({
    ...DEFAULT_FORM,
    enabled: initial?.enabled ?? false,
    curfew: initial?.curfew ?? DEFAULT_FORM.curfew,
    wake: initial?.wake ?? DEFAULT_FORM.wake,
    until: initial?.until ?? '',
  }))
  // Note: we deliberately do NOT sync `initial` on later changes. The query
  // refetches every 10s; clobbering the operator's in-flight edit would be
  // worse than briefly showing stale defaults. Mutation success → invalidate
  // → next read sees the canonical state.

  interface MutationCtx {
    prevForm: FormState
  }
  const mutation = useMutation<SetStudyModeResult, Error, SetStudyModeBody, MutationCtx>({
    mutationFn: async (body) => setStudyMode({ data: { child: child.name, body } }),
    // Optimistic toggle so the switch feels instant; snap back on error.
    onMutate: async (body) => {
      const prevForm = form
      if (body.enabled !== undefined) {
        setForm((f) => ({ ...f, enabled: body.enabled! }))
      }
      return { prevForm }
    },
    onError: (err, _body, ctx) => {
      if (ctx) setForm(ctx.prevForm)
      toast.error(`Could not apply Study Mode for ${child.name}`, { caption: err.message })
    },
    onSuccess: (res, body) => {
      // Use the request body's enabled flag so the message matches the action
      // we just confirmed, regardless of in-flight React state updates.
      const verb = body.enabled === true ? 'enabled' : body.enabled === false ? 'disabled' : 'updated'
      toast.success(`Study Mode ${verb} for ${child.name}`, { caption: res.snapshot_path })
      qc.invalidateQueries({ queryKey: ['screen-time'] })
    },
  })

  const isFutureOrEmpty = !form.until || form.until >= todayISO()
  const formInvalid = !form.curfew || !form.wake || !isFutureOrEmpty

  const handleApply = () => {
    if (formInvalid || mutation.isPending) return
    mutation.mutate({
      enabled: form.enabled,
      curfew: form.curfew,
      wake: form.wake,
      until: form.until || null,
      screens: computedTargets,
    })
  }

  const handleToggle = (next: boolean) => {
    if (mutation.isPending) return
    setForm((f) => ({ ...f, enabled: next }))
    // Toggling alone hits the API immediately so the parent never has to
    // remember to press Apply for an emergency on/off.
    mutation.mutate({
      enabled: next,
      curfew: form.curfew,
      wake: form.wake,
      until: form.until || null,
      screens: computedTargets,
    })
  }

  const cardId = `study-mode-${child.name}`

  // Screens currently *blocked* among targets — useful at-a-glance signal.
  const blockedTargets = status.screens
    .filter((s) => computedTargets.includes(s.key) && s.blocked)
    .map((s) => s.key)

  const emptyScreens: ScreenDevice[] = status.screens.filter(
    (s) => computedTargets.includes(s.key) && s.device_count === 0,
  )

  return (
    <section
      aria-labelledby={`${cardId}-title`}
      data-testid={`study-mode-card-${child.name}`}
      className="rounded-xl border border-gray-800 bg-gray-900/50 p-4"
    >
      <header className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-3">
          <Switch
            checked={form.enabled}
            onCheckedChange={handleToggle}
            label={`Study Mode for ${child.name}`}
            disabled={mutation.isPending}
          />
          <div>
            <h3
              id={`${cardId}-title`}
              className="text-sm font-semibold uppercase tracking-wide text-gray-200"
            >
              Study Mode
              <span className="ml-2 text-gray-400 capitalize">— {child.name}</span>
            </h3>
            <p className="mt-0.5 text-xs text-gray-500">
              {form.enabled
                ? `Active until ${formatUntil(form.until || null)} · ${computedTargets.length} screen${computedTargets.length === 1 ? '' : 's'} affected`
                : 'Stricter hours for an exam period. They win over every other schedule.'}
            </p>
          </div>
        </div>
        {form.enabled && (
          <span className="rounded-full bg-brand-500/15 px-2 py-0.5 text-[10px] font-medium uppercase tracking-wide text-brand-400">
            Active
          </span>
        )}
      </header>

      <div className="mt-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
        <Field label="Curfew" htmlFor={`${cardId}-curfew`} hint="Cuts distractions at this time.">
          <TimeInput
            id={`${cardId}-curfew`}
            value={form.curfew}
            onChange={(e) => setForm((f) => ({ ...f, curfew: e.target.value }))}
            required
            invalid={!form.curfew}
            disabled={mutation.isPending}
          />
        </Field>
        <Field label="Wake" htmlFor={`${cardId}-wake`} hint="Lifts the override.">
          <TimeInput
            id={`${cardId}-wake`}
            value={form.wake}
            onChange={(e) => setForm((f) => ({ ...f, wake: e.target.value }))}
            required
            invalid={!form.wake}
            disabled={mutation.isPending}
          />
        </Field>
        <Field
          label="Until"
          htmlFor={`${cardId}-until`}
          hint={form.until ? 'Auto-reverts after this date.' : 'Leave blank for no expiry.'}
          error={form.until && !isFutureOrEmpty ? 'Date must be today or later.' : undefined}
        >
          <DateInput
            id={`${cardId}-until`}
            value={form.until}
            min={todayISO()}
            onChange={(e) => setForm((f) => ({ ...f, until: e.target.value }))}
            invalid={!!form.until && !isFutureOrEmpty}
            disabled={mutation.isPending}
          />
        </Field>
      </div>

      <div className="mt-4 flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0 flex-1">
          <p className="text-[11px] font-medium uppercase tracking-wide text-gray-500">
            Screens affected
          </p>
          <div className="mt-1 flex flex-wrap gap-1">
            {computedTargets.length === 0 ? (
              <span className="text-xs text-gray-500">No matching screens configured.</span>
            ) : (
              status.screens
                .filter((s) => computedTargets.includes(s.key))
                .map((s) => (
                  <span
                    key={s.key}
                    title={s.name}
                    className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 text-[10px] ${
                      blockedTargets.includes(s.key)
                        ? 'border-red-500/30 bg-red-900/30 text-red-300'
                        : 'border-gray-700 bg-gray-800/60 text-gray-300'
                    }`}
                  >
                    <span
                      aria-hidden="true"
                      className={`inline-block h-1.5 w-1.5 rounded-full ${
                        blockedTargets.includes(s.key) ? 'bg-red-400' : 'bg-gray-500'
                      }`}
                    />
                    {s.name}
                    {s.device_count === 0 && (
                      <span className="ml-1 text-amber-400/80">· no MACs</span>
                    )}
                  </span>
                ))
            )}
          </div>
        </div>
        <Button
          tone="primary"
          pending={mutation.isPending}
          onClick={handleApply}
          disabled={formInvalid}
          data-testid={`study-mode-apply-${child.name}`}
        >
          Apply changes
        </Button>
      </div>

      {emptyScreens.length > 0 && (
        <p className="mt-3 rounded-md border border-amber-500/30 bg-amber-900/20 px-3 py-2 text-xs text-amber-200">
          <span className="font-medium">Heads up:</span>{' '}
          {emptyScreens.map((s) => s.name).join(', ')} ha
          {emptyScreens.length === 1 ? 's' : 've'} no MAC assigned yet — Study Mode will
          arm but block nothing until you add one in the Devices section below.
        </p>
      )}

      {mutation.data?.snapshot_path && !mutation.isPending && (
        <SnapshotCaption path={mutation.data.snapshot_path} />
      )}
    </section>
  )
}
