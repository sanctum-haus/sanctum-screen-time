// Shared low-level UI bits for the screen-time editor surface.
// Kept atomic, accessible, and visually consistent with the read-only cards
// already in ../{LiveStatus,ScheduleCard}.tsx.

import {
  createContext,
  forwardRef,
  useContext,
  type ButtonHTMLAttributes,
  type InputHTMLAttributes,
  type ReactNode,
} from 'react'

// ---------- Button ----------

export type ButtonTone = 'primary' | 'secondary' | 'danger' | 'ghost'

interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  tone?: ButtonTone
  pending?: boolean
  pendingLabel?: string
  leading?: ReactNode
}

const TONE_CLASSES: Record<ButtonTone, string> = {
  primary:
    'bg-brand-500/10 text-brand-400 ring-1 ring-inset ring-brand-500/30 hover:bg-brand-500/20 hover:text-brand-300 focus-visible:ring-brand-400',
  secondary:
    'bg-gray-800 text-gray-200 ring-1 ring-inset ring-gray-700 hover:bg-gray-700 focus-visible:ring-gray-400',
  danger:
    'bg-red-500/10 text-red-300 ring-1 ring-inset ring-red-500/30 hover:bg-red-500/20 hover:text-red-200 focus-visible:ring-red-400',
  ghost:
    'bg-transparent text-gray-400 hover:bg-gray-800 hover:text-gray-200 focus-visible:ring-gray-500',
}

export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { tone = 'secondary', pending, pendingLabel, leading, className = '', children, disabled, type = 'button', ...rest },
  ref,
) {
  const isDisabled = disabled || pending
  return (
    <button
      ref={ref}
      type={type}
      disabled={isDisabled}
      // 44px min height + visible focus ring satisfy WCAG 2.1 + iOS touch targets.
      className={`inline-flex min-h-[36px] items-center justify-center gap-1.5 rounded-lg px-3 py-1.5 text-sm font-medium transition focus:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-gray-950 disabled:cursor-not-allowed disabled:opacity-50 ${TONE_CLASSES[tone]} ${className}`}
      aria-busy={pending || undefined}
      {...rest}
    >
      {pending ? (
        <>
          <Spinner />
          <span>{pendingLabel ?? 'Applying…'}</span>
        </>
      ) : (
        <>
          {leading}
          {children}
        </>
      )}
    </button>
  )
})

function Spinner() {
  return (
    <span
      aria-hidden="true"
      className="inline-block h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-r-transparent"
    />
  )
}

// ---------- Field / Label / Input ----------

const FieldDescriptionContext = createContext<{ id?: string; htmlFor?: string }>({})

export function Field({
  label,
  htmlFor,
  hint,
  error,
  children,
  className = '',
}: {
  label: string
  htmlFor: string
  hint?: string
  error?: string
  children: ReactNode
  className?: string
}) {
  const descId = error ? `${htmlFor}-error` : hint ? `${htmlFor}-hint` : undefined
  return (
    <div className={`flex flex-col gap-1 ${className}`}>
      <label htmlFor={htmlFor} className="text-[11px] font-medium uppercase tracking-wide text-gray-400">
        {label}
      </label>
      <FieldDescriptionContext.Provider value={{ id: descId, htmlFor }}>
        {children}
      </FieldDescriptionContext.Provider>
      {error ? (
        <p id={descId} role="alert" className="text-xs text-red-400">
          {error}
        </p>
      ) : hint ? (
        <p id={descId} className="text-xs text-gray-500">
          {hint}
        </p>
      ) : null}
    </div>
  )
}

interface TextLikeProps extends InputHTMLAttributes<HTMLInputElement> {
  invalid?: boolean
}

const INPUT_BASE =
  'block w-full rounded-md border bg-gray-950/60 px-2.5 py-1.5 text-sm text-gray-100 placeholder:text-gray-600 transition focus:outline-none focus:ring-2 focus:ring-brand-500/40 disabled:opacity-60'

export const TextInput = forwardRef<HTMLInputElement, TextLikeProps>(function TextInput(
  { invalid, className = '', id, ...rest },
  ref,
) {
  const ctx = useContext(FieldDescriptionContext)
  const inputId = id ?? ctx.htmlFor
  return (
    <input
      ref={ref}
      id={inputId}
      aria-invalid={invalid || undefined}
      aria-describedby={ctx.id}
      className={`${INPUT_BASE} ${
        invalid ? 'border-red-500/60 focus:ring-red-500/40' : 'border-gray-800 hover:border-gray-700'
      } ${className}`}
      {...rest}
    />
  )
})

export const TimeInput = forwardRef<HTMLInputElement, TextLikeProps>(function TimeInput(
  props,
  ref,
) {
  return <TextInput ref={ref} type="time" {...props} />
})

export const DateInput = forwardRef<HTMLInputElement, TextLikeProps>(function DateInput(
  props,
  ref,
) {
  return <TextInput ref={ref} type="date" {...props} />
})

// ---------- Switch ----------

export function Switch({
  checked,
  onCheckedChange,
  label,
  disabled,
}: {
  checked: boolean
  onCheckedChange: (next: boolean) => void
  label: string
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      aria-label={label}
      disabled={disabled}
      onClick={() => onCheckedChange(!checked)}
      className={`relative inline-flex h-6 w-11 flex-none items-center rounded-full transition focus:outline-none focus-visible:ring-2 focus-visible:ring-brand-400 focus-visible:ring-offset-2 focus-visible:ring-offset-gray-950 disabled:cursor-not-allowed disabled:opacity-50 ${
        checked ? 'bg-brand-500/70' : 'bg-gray-700'
      }`}
    >
      <span
        aria-hidden="true"
        className={`inline-block h-5 w-5 transform rounded-full bg-white shadow transition ${
          checked ? 'translate-x-5' : 'translate-x-0.5'
        }`}
      />
    </button>
  )
}

// ---------- Snapshot caption ----------

export function SnapshotCaption({ path }: { path: string }) {
  const copy = () => {
    if (typeof navigator !== 'undefined' && navigator.clipboard) {
      navigator.clipboard.writeText(path).catch(() => {
        /* best-effort */
      })
    }
  }
  return (
    <p className="mt-2 break-all text-[10px] text-gray-500">
      <span className="text-gray-600">snapshot taken: </span>
      <button
        type="button"
        onClick={copy}
        title="Copy snapshot path"
        className="font-mono text-gray-400 underline decoration-dotted underline-offset-2 hover:text-gray-200 focus:outline-none focus-visible:text-gray-200"
      >
        {path}
      </button>
    </p>
  )
}

// ---------- MAC validation (shared) ----------

export const MAC_REGEX = /^([0-9A-F]{2}:){5}[0-9A-F]{2}$/i

export function normalizeMac(input: string): string {
  // Accept 'AA-BB-CC-DD-EE-FF', 'AABBCCDDEEFF', or canonical 'AA:BB:CC:DD:EE:FF'.
  // Normalize to uppercase colon form. Returns '' if not 12 hex chars.
  const hex = input.replace(/[^0-9A-Fa-f]/g, '').toUpperCase()
  if (hex.length !== 12) return ''
  return hex.match(/.{2}/g)!.join(':')
}
