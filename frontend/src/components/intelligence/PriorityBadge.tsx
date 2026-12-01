import { Badge } from '../ui/Badge'
import { TIER_LABELS } from '../../lib/priorityLabels'
import type { PriorityTier } from '../../types/api'

/** A priority tier (P1 / P2 / P3 / none) as a coloured badge with an accessible description. */
export function PriorityBadge({ tier }: { tier: PriorityTier }) {
  const { label, tone, description } = TIER_LABELS[tier]
  return (
    <span title={description} aria-label={`Priority ${label}: ${description}`}>
      <Badge tone={tone}>{label}</Badge>
    </span>
  )
}
