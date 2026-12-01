/** Display labels for priority-v1 (Sprint 4E) and stored-priority freshness. */
import type { BadgeTone } from '../components/ui/Badge'
import type { PriorityFreshness, PriorityTier } from '../types/api'

export const TIER_LABELS: Record<PriorityTier, { label: string; tone: BadgeTone; description: string }> = {
  P1: { label: 'P1', tone: 'danger', description: 'Highest priority: act now' },
  P2: { label: 'P2', tone: 'warning', description: 'High priority' },
  P3: { label: 'P3', tone: 'info', description: 'Normal priority' },
  none: { label: 'No priority', tone: 'neutral', description: 'Nothing calls for action right now' },
}

/**
 * The six freshness states of a stored priority. Only `current` is up to date;
 * the wording never presents an older or missing result as current.
 */
export const FRESHNESS_LABELS: Record<
  PriorityFreshness,
  { label: string; tone: BadgeTone; description: string; showsMetrics: boolean }
> = {
  current: {
    label: 'Up to date',
    tone: 'success',
    description: 'Computed from the latest data.',
    showsMetrics: true,
  },
  dirty: {
    label: 'Updating',
    tone: 'warning',
    description: 'Data changed since this was computed; showing the last computed values.',
    showsMetrics: true,
  },
  expired: {
    label: 'Out of date',
    tone: 'warning',
    description: 'This result is past its validity; showing the last computed values.',
    showsMetrics: true,
  },
  pending: {
    label: 'Not computed yet',
    tone: 'neutral',
    description: 'Waiting for the first priority calculation.',
    showsMetrics: false,
  },
  missing: {
    label: 'Not computed yet',
    tone: 'neutral',
    description: 'No priority has been calculated for this record yet.',
    showsMetrics: false,
  },
  outdated_model: {
    label: 'Recalculating',
    tone: 'neutral',
    description: 'Computed by an older model version; waiting for a recalculation.',
    showsMetrics: false,
  },
}

export const REFRESH_FAILING_LABEL = {
  label: 'Refresh failing',
  description: 'Recent recalculation attempts failed; REVNEX keeps retrying.',
}
