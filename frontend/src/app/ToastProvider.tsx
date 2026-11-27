import { CircleAlert, CircleCheck, X } from 'lucide-react'
import { useCallback, useMemo, useState, type ReactNode } from 'react'

import { ToastContext, type Toast, type ToastContextValue } from './toastContext'

const DISMISS_AFTER_MS = 5000

export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([])

  const dismiss = useCallback((id: number) => {
    setToasts((current) => current.filter((toast) => toast.id !== id))
  }, [])

  const notify = useCallback(
    (message: string, tone: Toast['tone'] = 'success') => {
      const id = Date.now() + Math.random()
      setToasts((current) => [...current.slice(-3), { id, message, tone }])
      window.setTimeout(() => {
        dismiss(id)
      }, DISMISS_AFTER_MS)
    },
    [dismiss],
  )

  const value = useMemo<ToastContextValue>(() => ({ notify }), [notify])

  return (
    <ToastContext value={value}>
      {children}
      <div
        aria-live="polite"
        className="pointer-events-none fixed right-4 bottom-4 z-[60] flex w-full max-w-sm flex-col gap-2"
      >
        {toasts.map((toast) => (
          <div
            key={toast.id}
            role="status"
            className={`pointer-events-auto flex items-start gap-3 rounded-lg border p-3 text-sm shadow-lg shadow-black/40 ${
              toast.tone === 'error'
                ? 'border-rose-500/30 bg-navy-900 text-rose-200'
                : 'border-emerald-500/30 bg-navy-900 text-emerald-200'
            }`}
          >
            {toast.tone === 'error' ? (
              <CircleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
            ) : (
              <CircleCheck aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
            )}
            <p className="flex-1">{toast.message}</p>
            <button
              type="button"
              onClick={() => {
                dismiss(toast.id)
              }}
              className="text-slate-400 hover:text-white"
              aria-label="Dismiss notification"
            >
              <X className="size-4" aria-hidden="true" />
            </button>
          </div>
        ))}
      </div>
    </ToastContext>
  )
}
