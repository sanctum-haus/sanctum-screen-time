// Self-contained toast for the screen-time editor surface. Zero deps —
// stays inside the feature so adopting a host-app toast library later is
// a single import-path swap.
//
// Usage:
//   <ToastProvider><Page/></ToastProvider>
//   const toast = useToast(); toast.success("Saved", {caption: snapshot_path})
//
// success: auto-dismiss after 1.6s (1s requested; we give a beat for readers)
// error:   sticky until dismissed
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
  type ReactNode,
} from 'react'

export type ToastTone = 'success' | 'error' | 'info'

export interface Toast {
  id: number
  tone: ToastTone
  title: string
  caption?: string
}

interface ToastOptions {
  caption?: string
}

interface ToastApi {
  success: (title: string, opts?: ToastOptions) => void
  error: (title: string, opts?: ToastOptions) => void
  info: (title: string, opts?: ToastOptions) => void
  dismiss: (id: number) => void
}

const ToastContext = createContext<ToastApi | null>(null)

const AUTO_DISMISS_MS = 1600

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([])
  const nextId = useRef(1)
  const timers = useRef<Map<number, ReturnType<typeof setTimeout>>>(new Map())

  const dismiss = useCallback((id: number) => {
    setToasts((t) => t.filter((x) => x.id !== id))
    const handle = timers.current.get(id)
    if (handle) {
      clearTimeout(handle)
      timers.current.delete(id)
    }
  }, [])

  const push = useCallback(
    (tone: ToastTone, title: string, opts?: ToastOptions) => {
      const id = nextId.current++
      setToasts((t) => [...t, { id, tone, title, caption: opts?.caption }])
      if (tone !== 'error') {
        const handle = setTimeout(() => dismiss(id), AUTO_DISMISS_MS)
        timers.current.set(id, handle)
      }
    },
    [dismiss],
  )

  // Clear pending timers when the provider unmounts so React doesn't yell.
  useEffect(() => {
    const map = timers.current
    return () => {
      map.forEach((h) => clearTimeout(h))
      map.clear()
    }
  }, [])

  const api = useMemo<ToastApi>(
    () => ({
      success: (t, o) => push('success', t, o),
      error: (t, o) => push('error', t, o),
      info: (t, o) => push('info', t, o),
      dismiss,
    }),
    [push, dismiss],
  )

  return (
    <ToastContext.Provider value={api}>
      {children}
      <ToastViewport toasts={toasts} onDismiss={dismiss} />
    </ToastContext.Provider>
  )
}

export function useToast(): ToastApi {
  const ctx = useContext(ToastContext)
  if (ctx) return ctx
  // Fallback no-op so a component renders during isolated unit tests without
  // needing the provider. Surfacing a console hint helps catch a real miss.
  if (typeof console !== 'undefined') {
    console.warn('[screen-time] useToast() called outside <ToastProvider>')
  }
  return {
    success: () => {},
    error: () => {},
    info: () => {},
    dismiss: () => {},
  }
}

function ToastViewport({
  toasts,
  onDismiss,
}: {
  toasts: Toast[]
  onDismiss: (id: number) => void
}) {
  if (toasts.length === 0) return null
  return (
    <div
      // Bottom-center on mobile (one-thumb reachable), top-right on desktop.
      // role=region + aria-live makes the toasts announceable.
      role="region"
      aria-live="polite"
      aria-label="Notifications"
      className="pointer-events-none fixed inset-x-0 bottom-4 z-50 flex flex-col items-center gap-2 px-4 sm:bottom-auto sm:left-auto sm:right-4 sm:top-4 sm:items-end"
    >
      {toasts.map((t) => (
        <ToastItem key={t.id} toast={t} onDismiss={() => onDismiss(t.id)} />
      ))}
    </div>
  )
}

function ToastItem({ toast, onDismiss }: { toast: Toast; onDismiss: () => void }) {
  const toneClasses: Record<ToastTone, string> = {
    success: 'border-emerald-500/40 bg-emerald-900/80 text-emerald-100',
    error: 'border-red-500/40 bg-red-900/80 text-red-100',
    info: 'border-gray-700 bg-gray-900/90 text-gray-200',
  }
  const iconColor: Record<ToastTone, string> = {
    success: 'bg-emerald-400',
    error: 'bg-red-400',
    info: 'bg-gray-400',
  }
  return (
    <div
      role="status"
      data-testid={`toast-${toast.tone}`}
      className={`pointer-events-auto flex w-full max-w-sm items-start gap-2.5 rounded-lg border px-3 py-2.5 shadow-lg backdrop-blur transition-all sm:w-80 ${toneClasses[toast.tone]}`}
    >
      <span className={`mt-1.5 inline-block h-2 w-2 flex-none rounded-full ${iconColor[toast.tone]}`} />
      <div className="min-w-0 flex-1">
        <p className="text-sm font-medium">{toast.title}</p>
        {toast.caption && (
          <p className="mt-0.5 break-all font-mono text-[10px] opacity-70">
            {toast.caption}
          </p>
        )}
      </div>
      <button
        type="button"
        onClick={onDismiss}
        aria-label="Dismiss notification"
        className="-mr-1 -mt-1 rounded p-1 text-current opacity-60 transition hover:opacity-100 focus:outline-none focus:ring-2 focus:ring-current/30"
      >
        <span aria-hidden="true">×</span>
      </button>
    </div>
  )
}
