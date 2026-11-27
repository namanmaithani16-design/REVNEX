import { CircleAlert, CircleCheck, Info } from 'lucide-react'
import type { ReactNode } from 'react'

type AlertTone = 'error' | 'success' | 'info'

const TONES: Record<AlertTone, { box: string; icon: typeof Info }> = {
  error: { box: 'border-rose-500/30 bg-rose-500/10 text-rose-200', icon: CircleAlert },
  success: { box: 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200', icon: CircleCheck },
  info: { box: 'border-blue-500/25 bg-blue-500/5 text-slate-300', icon: Info },
}

export function Alert({ tone, children }: { tone: AlertTone; children: ReactNode }) {
  const { box, icon: Icon } = TONES[tone]
  return (
    <div
      role={tone === 'error' ? 'alert' : 'status'}
      className={`flex items-start gap-3 rounded-lg border p-3 text-sm ${box}`}
    >
      <Icon aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
      <div className="min-w-0">{children}</div>
    </div>
  )
}
