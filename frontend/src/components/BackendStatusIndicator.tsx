import type { BackendStatus } from '../types/health'
import { Badge, type BadgeTone } from './ui/Badge'

const STATUS_META: Record<BackendStatus, { label: string; tone: BadgeTone; dot: string }> = {
  checking: { label: 'Checking API…', tone: 'neutral', dot: 'bg-slate-400 animate-pulse' },
  online: { label: 'API online', tone: 'success', dot: 'bg-emerald-400' },
  degraded: { label: 'API degraded', tone: 'warning', dot: 'bg-amber-400' },
  offline: { label: 'API offline', tone: 'danger', dot: 'bg-rose-400' },
}

/** Compact pill showing whether the backend is reachable and ready. */
export function BackendStatusIndicator({ status }: { status: BackendStatus }) {
  const meta = STATUS_META[status]
  return (
    <span role="status" aria-live="polite">
      <Badge tone={meta.tone}>
        <span aria-hidden="true" className={`size-1.5 rounded-full ${meta.dot}`} />
        {meta.label}
      </Badge>
    </span>
  )
}
