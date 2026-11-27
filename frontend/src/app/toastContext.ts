import { createContext, useContext } from 'react'

export interface Toast {
  id: number
  message: string
  tone: 'success' | 'error'
}

export interface ToastContextValue {
  notify: (message: string, tone?: Toast['tone']) => void
}

export const ToastContext = createContext<ToastContextValue | null>(null)

const NOOP: ToastContextValue = { notify: () => undefined }

/** Show a short success/error message. Outside a provider (e.g. in tests) it does nothing. */
export function useToast(): ToastContextValue {
  return useContext(ToastContext) ?? NOOP
}
