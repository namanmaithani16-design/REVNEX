import { FRESHNESS_LABELS } from '../../lib/priorityLabels'
import type { StoredCompanyPriority, StoredPriority } from '../../types/api'
import { FreshnessIndicator } from '../intelligence/FreshnessIndicator'
import { PriorityBadge } from '../intelligence/PriorityBadge'

function isCompanyPriority(priority: StoredPriority): priority is StoredCompanyPriority {
  return 'engagement_level' in priority
}

/**
 * A stored priority (Sprint 5.3b). Metrics appear ONLY for current / dirty /
 * expired results, always next to their freshness; pending, missing and
 * outdated-model results show their state and no tier. Nothing is derived or
 * re-computed here.
 */
export function PriorityMetrics({ priority }: { priority: StoredPriority | null }) {
  if (priority === null) {
    return <span className="text-xs text-slate-400">Priority not available</span>
  }
  if (!FRESHNESS_LABELS[priority.freshness].showsMetrics || priority.tier === null) {
    return <FreshnessIndicator priority={priority} />
  }
  const details = [
    priority.urgency ? `Urgency ${priority.urgency}` : null,
    priority.importance ? `importance ${priority.importance}` : null,
    priority.confidence ? `confidence ${priority.confidence}` : null,
  ].filter(Boolean)
  const engagement =
    isCompanyPriority(priority) && priority.engagement_level
      ? `Engagement ${priority.engagement_level}${priority.engagement_score === null ? '' : ` (${String(priority.engagement_score)})`}`
      : null
  return (
    <span className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-400">
      <PriorityBadge tier={priority.tier} />
      <span>{details.join(' · ')}</span>
      {engagement && <span>{engagement}</span>}
      <FreshnessIndicator priority={priority} />
    </span>
  )
}
