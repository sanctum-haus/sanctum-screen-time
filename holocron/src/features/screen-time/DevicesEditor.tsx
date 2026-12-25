import { useEffect, useMemo, useRef, useState, type FormEvent } from 'react'
import { useMutation, useQueryClient, useQuery } from '@tanstack/react-query'
import { screenStatusQuery } from './screen-time.queries'
import {
  updateScreenMacs,
  type ScreenDevice,
  type ScreenStatus,
  type UpdateScreenMacsBody,
  type UpdateScreenMacsResult,
} from './screen-time.api'
import { Button, Field, MAC_REGEX, normalizeMac, SnapshotCaption, TextInput } from './_ui/controls'
import { useToast } from './_ui/toast'

// We can't read the actual MAC list from the public /screen/status endpoint
// (it returns counts, not the addresses themselves). The DevicesEditor takes
// an optional `macsByScreen` map that the page can populate from the same
// devices.yaml that drives the rest of the dashboard. When the prop is
// missing we degrade gracefully: the chip list collapses, the "+ Add" form
// still works, and the screen card shows the device_count as truth.

export interface DevicesEditorProps {
  macsByScreen?: Record<string, string[]>
}

export function DevicesEditor({ macsByScreen }: DevicesEditorProps) {
  const { data: status, isLoading } = useQuery(screenStatusQuery)

  if (isLoading) {
    return (
      <div className="h-32 animate-pulse rounded-xl border border-gray-800 bg-gray-900/50" />
    )
  }
  if (!status) {
    return (
      <div className="rounded-xl border border-gray-800 bg-gray-900/50 p-4 text-sm text-gray-500">
        Unable to load screens.
      </div>
    )
  }

  return (
    <section
      aria-labelledby="devices-editor-title"
      data-testid="devices-editor"
      className="rounded-xl border border-gray-800 bg-gray-900/50 p-4"
    >
      <header className="flex items-center justify-between">
        <div>
          <h3 id="devices-editor-title" className="text-sm font-semibold text-gray-300">
            Devices per screen
          </h3>
          <p className="mt-0.5 text-xs text-gray-500">
            Add a MAC address to attach a device to a screen. Removing the last MAC disables the screen.
          </p>
        </div>
      </header>

      <div className="mt-3 space-y-2">
        {status.screens.map((screen) => (
          <ScreenRow
            key={screen.key}
            screen={screen}
            status={status}
            macs={macsByScreen?.[screen.key]}
          />
        ))}
      </div>
    </section>
  )
}

function ScreenRow({
  screen,
  status: _status,
  macs,
}: {
  screen: ScreenDevice
  status: ScreenStatus
  macs?: string[]
}) {
  const isEmpty = screen.device_count === 0
  // Empty-MAC screens open by default to nudge the operator straight to the
  // "+ Add MAC" affordance — the smoothest path for nintendo_switch_2 + steam_deck.
  const [open, setOpen] = useState<boolean>(isEmpty)
  const [confirmingMac, setConfirmingMac] = useState<string | null>(null)

  const qc = useQueryClient()
  const toast = useToast()
  const knownMacs = useMemo(() => macs ?? [], [macs])

  const mutation = useMutation<UpdateScreenMacsResult, Error, UpdateScreenMacsBody>({
    mutationFn: async (body) => updateScreenMacs({ data: { screen: screen.key, body } }),
    onSuccess: (res, variables) => {
      const verb =
        'add' in variables ? 'Added' : 'remove' in variables ? 'Removed' : 'Replaced'
      toast.success(`${verb} MAC on ${screen.name}`, { caption: res.snapshot_path })
      qc.invalidateQueries({ queryKey: ['screen-time'] })
    },
    onError: (err) => {
      toast.error(`Could not update ${screen.name}`, { caption: err.message })
    },
  })

  const addMac = (mac: string) => {
    mutation.mutate({ add: [mac] })
  }

  const requestRemove = (mac: string) => {
    const willEmpty = knownMacs.length <= 1
    if (willEmpty) {
      setConfirmingMac(mac)
      return
    }
    mutation.mutate({ remove: [mac] })
  }

  const confirmRemove = () => {
    if (!confirmingMac) return
    mutation.mutate({ remove: [confirmingMac] })
    setConfirmingMac(null)
  }

  const cancelRemove = () => setConfirmingMac(null)

  const rowId = `screen-row-${screen.key}`

  return (
    <div
      className={`rounded-lg border bg-gray-950/30 transition ${
        isEmpty && open ? 'border-amber-500/30 ring-1 ring-amber-500/20' : 'border-gray-800'
      }`}
    >
      <button
        type="button"
        aria-expanded={open}
        aria-controls={`${rowId}-panel`}
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center justify-between gap-3 rounded-lg px-3 py-2.5 text-left transition hover:bg-gray-900/60 focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/40"
        data-testid={`devices-toggle-${screen.key}`}
      >
        <div className="flex items-center gap-2.5">
          <Caret open={open} />
          <div>
            <p className="text-sm font-medium text-gray-200">{screen.name}</p>
            <p className="text-[10px] text-gray-500">
              {screen.device_count} device{screen.device_count !== 1 ? 's' : ''}
              {isEmpty && <span className="ml-2 text-amber-400">· needs a MAC</span>}
            </p>
          </div>
        </div>
        <span className="font-mono text-[10px] text-gray-600">{screen.key}</span>
      </button>

      {open && (
        <div id={`${rowId}-panel`} className="border-t border-gray-800 px-3 py-3">
          {knownMacs.length > 0 && (
            <div className="mb-3 flex flex-wrap gap-1.5" data-testid={`mac-chips-${screen.key}`}>
              {knownMacs.map((mac) => (
                <MacChip
                  key={mac}
                  mac={mac}
                  pending={mutation.isPending}
                  onRemove={() => requestRemove(mac)}
                />
              ))}
            </div>
          )}

          {knownMacs.length === 0 && macs === undefined && screen.device_count > 0 && (
            <p className="mb-3 rounded-md border border-gray-800 bg-gray-900/60 px-2.5 py-2 text-[11px] text-gray-500">
              {screen.device_count} MAC{screen.device_count === 1 ? '' : 's'} attached. The
              individual addresses aren't exposed by the status feed — switch to{' '}
              <code className="font-mono">devices.yaml</code> to view them, or use the form
              below to add another.
            </p>
          )}

          {isEmpty && (
            <p className="mb-3 rounded-md border border-amber-500/30 bg-amber-900/15 px-3 py-2 text-xs text-amber-200">
              <span className="font-medium">First MAC?</span> Find it via Firewalla MSP, or
              from a shell on this LAN: <code className="font-mono text-amber-100">arp -a</code>.
              Power-cycle the device first so it shows up.
            </p>
          )}

          <AddMacForm onAdd={addMac} pending={mutation.isPending} screenKey={screen.key} />

          {mutation.data?.snapshot_path && !mutation.isPending && (
            <SnapshotCaption path={mutation.data.snapshot_path} />
          )}
        </div>
      )}

      {confirmingMac && (
        <ConfirmDialog
          screenName={screen.name}
          mac={confirmingMac}
          onCancel={cancelRemove}
          onConfirm={confirmRemove}
          pending={mutation.isPending}
        />
      )}
    </div>
  )
}

function Caret({ open }: { open: boolean }) {
  return (
    <span
      aria-hidden="true"
      className={`inline-block h-3 w-3 text-gray-500 transition-transform ${open ? 'rotate-90' : ''}`}
    >
      ▸
    </span>
  )
}

function MacChip({
  mac,
  pending,
  onRemove,
}: {
  mac: string
  pending: boolean
  onRemove: () => void
}) {
  return (
    <span
      className="inline-flex items-center gap-1.5 rounded-full border border-gray-700 bg-gray-800/60 py-1 pl-2.5 pr-1 text-[11px] font-mono text-gray-300"
      data-testid={`mac-chip-${mac}`}
    >
      <span>{mac}</span>
      <button
        type="button"
        onClick={onRemove}
        disabled={pending}
        aria-label={`Remove MAC ${mac}`}
        className="-mr-0.5 inline-flex h-5 w-5 items-center justify-center rounded-full text-gray-500 transition hover:bg-gray-700 hover:text-gray-100 focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-500/40 disabled:cursor-not-allowed disabled:opacity-50"
      >
        <span aria-hidden="true">×</span>
      </button>
    </span>
  )
}

function AddMacForm({
  onAdd,
  pending,
  screenKey,
}: {
  onAdd: (mac: string) => void
  pending: boolean
  screenKey: string
}) {
  const [value, setValue] = useState('')
  const [error, setError] = useState<string | null>(null)
  const inputRef = useRef<HTMLInputElement | null>(null)

  const validate = (raw: string): string | null => {
    const trimmed = raw.trim()
    if (!trimmed) return 'Enter a MAC address.'
    const normalized = normalizeMac(trimmed)
    if (!normalized) return 'Use 12 hex characters, e.g. AA:BB:CC:DD:EE:FF.'
    if (!MAC_REGEX.test(normalized)) return 'Invalid MAC format.'
    return null
  }

  const handleSubmit = (e: FormEvent) => {
    e.preventDefault()
    const err = validate(value)
    if (err) {
      setError(err)
      inputRef.current?.focus()
      return
    }
    const normalized = normalizeMac(value)
    onAdd(normalized)
    setValue('')
    setError(null)
  }

  const inputId = `add-mac-${screenKey}`

  return (
    <form onSubmit={handleSubmit} className="flex flex-wrap items-end gap-2" data-testid={`add-mac-form-${screenKey}`}>
      <Field
        label="Add MAC"
        htmlFor={inputId}
        hint="Pasted with dashes or no separators? We'll normalize."
        error={error ?? undefined}
        className="min-w-[16rem] flex-1"
      >
        <TextInput
          id={inputId}
          ref={inputRef}
          value={value}
          onChange={(e) => {
            setValue(e.target.value)
            if (error) setError(null)
          }}
          onBlur={() => {
            if (value && !error) {
              const err = validate(value)
              if (err) setError(err)
            }
          }}
          placeholder="AA:BB:CC:DD:EE:FF"
          spellCheck={false}
          autoCapitalize="characters"
          autoComplete="off"
          inputMode="text"
          invalid={!!error}
          disabled={pending}
        />
      </Field>
      <Button
        type="submit"
        tone="primary"
        pending={pending}
        disabled={!value.trim()}
        data-testid={`add-mac-submit-${screenKey}`}
      >
        Add
      </Button>
    </form>
  )
}

function ConfirmDialog({
  screenName,
  mac,
  onCancel,
  onConfirm,
  pending,
}: {
  screenName: string
  mac: string
  onCancel: () => void
  onConfirm: () => void
  pending: boolean
}) {
  // Trap Escape; auto-focus the safer "Cancel" button on mount so a stray
  // Enter doesn't fire the destructive action.
  const cancelRef = useRef<HTMLButtonElement | null>(null)
  useEffect(() => {
    cancelRef.current?.focus()
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') onCancel()
    }
    document.addEventListener('keydown', onKey)
    return () => document.removeEventListener('keydown', onKey)
  }, [onCancel])

  return (
    <div
      role="dialog"
      aria-modal="true"
      aria-labelledby="confirm-remove-title"
      data-testid="confirm-remove-last-mac"
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 px-4 backdrop-blur-sm"
      onClick={(e) => {
        if (e.target === e.currentTarget) onCancel()
      }}
    >
      <div className="w-full max-w-md rounded-xl border border-red-500/30 bg-gray-950 p-5 shadow-2xl">
        <h3 id="confirm-remove-title" className="text-base font-semibold text-gray-100">
          Disable {screenName}?
        </h3>
        <p className="mt-2 text-sm text-gray-300">
          This is the last MAC on this screen. Removing it disables the screen
          entirely, and Sanctum no longer enforces its hours.
        </p>
        <p className="mt-1 font-mono text-xs text-gray-500">{mac}</p>
        <div className="mt-4 flex justify-end gap-2">
          <Button ref={cancelRef} tone="secondary" onClick={onCancel} disabled={pending}>
            Cancel
          </Button>
          <Button tone="danger" onClick={onConfirm} pending={pending} pendingLabel="Removing…">
            Remove anyway
          </Button>
        </div>
      </div>
    </div>
  )
}
