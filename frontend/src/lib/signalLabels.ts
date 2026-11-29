/** Labels and rules for buying signals (Sprint 4D-2). */
import type { BadgeTone } from '../components/ui/Badge'
import type { BuyingSignalEvent, SignalAction, SignalEffectiveStatus, SignalLevel, SignalType } from '../types/api'

export const SIGNAL_TYPES: { value: SignalType; label: string }[] = [
  { value: 'budget_confirmed', label: 'Budget confirmed' },
  { value: 'champion_identified', label: 'Champion identified' },
  { value: 'expansion_interest', label: 'Expansion interest' },
  { value: 'competitor_evaluation', label: 'Competitor evaluation' },
  { value: 'executive_engagement', label: 'Executive engagement' },
  { value: 'hiring', label: 'Hiring' },
  { value: 'funding', label: 'Funding' },
  { value: 'other', label: 'Other' },
]

export const LEVELS: { value: SignalLevel; label: string }[] = [
  { value: 'low', label: 'Low' },
  { value: 'medium', label: 'Medium' },
  { value: 'high', label: 'High' },
]

export const STATUS_FILTERS = [
  { value: 'active', label: 'Active' },
  { value: 'expired', label: 'Expired' },
  { value: 'dismissed', label: 'Dismissed' },
  { value: 'resolved', label: 'Resolved' },
  { value: 'all', label: 'All' },
]

export function signalTypeLabel(value: string): string {
  return SIGNAL_TYPES.find((option) => option.value === value)?.label ?? value.replace(/_/g, ' ')
}

export const SEVERITY_TONE: Record<SignalLevel, BadgeTone> = { low: 'neutral', medium: 'warning', high: 'danger' }

export const STATUS_LABEL: Record<SignalEffectiveStatus, string> = {
  active: 'Active',
  expired: 'Expired',
  dismissed: 'Dismissed',
  resolved: 'Resolved',
}

export const STATUS_TONE: Record<SignalEffectiveStatus, BadgeTone> = {
  active: 'success',
  expired: 'neutral',
  dismissed: 'neutral',
  resolved: 'info',
}

export const EVENT_LABEL: Record<BuyingSignalEvent['event_type'], string> = {
  created: 'Created',
  dismissed: 'Dismissed',
  resolved: 'Resolved',
  reactivated: 'Reactivated',
  opportunity_unlinked: 'Opportunity deleted (link removed)',
}

export const ACTION_LABEL: Record<SignalAction, string> = {
  dismiss: 'Dismiss',
  resolve: 'Resolve',
  reactivate: 'Reactivate',
}

/** The same rule as the API: which actions each effective status allows. */
export const ACTIONS_FROM: Record<SignalEffectiveStatus, SignalAction[]> = {
  active: ['dismiss', 'resolve'],
  expired: ['dismiss', 'resolve', 'reactivate'],
  dismissed: ['reactivate'],
  resolved: ['reactivate'],
}

/** Only http(s) links are ever rendered (the API enforces the same). */
export function safeHttpUrl(value: string | null): string | null {
  if (!value) return null
  try {
    const url = new URL(value)
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.toString() : null
  } catch {
    return null
  }
}
