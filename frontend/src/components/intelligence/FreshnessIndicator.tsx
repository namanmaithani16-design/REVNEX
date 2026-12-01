import { AlertTriangle, CheckCircle2, Clock, RefreshCw } from 'lucide-react'

import { Badge } from '../ui/Badge'
import { FRESHNESS_LABELS, REFRESH_FAILING_LABEL } from '../../lib/priorityLabels'
import type { PriorityFreshness, StoredPriority } from '../../types/api'

const ICONS: Record<PriorityFreshness, typeof Clock> = {
  current: CheckCircle2,
  dirty: RefreshCw,
  expired: Clock,
  pending: Clock,
  missing: Clock,
  outdated_model: RefreshCw,
}

/**
 * How trustworthy a stored priority is. `refresh_failing` is shown SEPARATELY
 * from the freshness state (the two are independent). Renders nothing for a
 * null priority: the page decides how "closed" or "no access" looks.
 */
export function FreshnessIndicator({
  priority,
  compact = false,
}: {
  priority: Pick<StoredPriority, 'freshness' | 'refresh_failing'> | null
  compact?: boolean
}) {
  if (priority === null) return null
  const { label, tone, description } = FRESHNESS_LABELS[priority.freshness]
  const Icon = ICONS[priority.freshness]
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <span title={description} aria-label={`Priority status: ${label}. ${description}`}>
        <Badge tone={tone}>
          <Icon aria-hidden="true" className="size-3" />
          {compact ? null : label}
        </Badge>
      </span>
      {priority.refresh_failing && (
        <span
          title={REFRESH_FAILING_LABEL.description}
          aria-label={`${REFRESH_FAILING_LABEL.label}. ${REFRESH_FAILING_LABEL.description}`}
        >
          <Badge tone="danger">
            <AlertTriangle aria-hidden="true" className="size-3" />
            {compact ? null : REFRESH_FAILING_LABEL.label}
          </Badge>
        </span>
      )}
    </span>
  )
}
