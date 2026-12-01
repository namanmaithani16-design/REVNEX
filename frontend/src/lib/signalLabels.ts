/** Labels and rules for buying signals (Sprint 4D-2). */
import type { BadgeTone } from '../components/ui/Badge'
import { formatExactMoney } from './labels'
import type {
  BuyingSignalEvent,
  SignalAction,
  SignalEffectiveStatus,
  SignalLevel,
  SignalSource,
  SignalType,
} from '../types/api'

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

/** Automatic (derived) signal rules, model signals-v1 (Sprint 4D-3). */
export const RULE_LABEL: Record<string, string> = {
  inbound_interest: 'Inbound interest',
  meeting_momentum: 'Meeting momentum',
  engagement_rising: 'Engagement rising',
  new_opportunity: 'New opportunity',
  opportunity_probability_increased: 'Probability increased',
  opportunity_value_increased: 'Deal value increased',
}

/**
 * Every value the API accepts for `signal_type` (Sprint 5.3d filter): the
 * manual types, then the automatic rule names. `signalLabels.test.ts` checks
 * both lists against the backend (`signals/models.py`).
 */
export const SIGNAL_TYPE_OPTIONS: { value: string; label: string }[] = [
  ...SIGNAL_TYPES,
  ...Object.entries(RULE_LABEL).map(([value, label]) => ({ value, label: `${label} (automatic)` })),
]

export const SOURCE_LABEL: Record<SignalSource, string> = { manual: 'Manual', derived: 'Automatic' }

export function signalTypeLabel(value: string): string {
  return (
    SIGNAL_TYPES.find((option) => option.value === value)?.label ?? RULE_LABEL[value] ?? value.replace(/_/g, ' ')
  )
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
  detected: 'Detected automatically',
  refreshed: 'Updated with new evidence',
  auto_resolved: 'Resolved automatically',
}

export const AUTO_RESOLVE_REASON: Record<string, string> = {
  evidence_removed: 'the evidence was removed',
  no_longer_rising: 'engagement is no longer higher than 30 days ago',
  superseded_after_expiry: 'replaced by a newer detection after it expired',
  superseded: 'replaced by a newer detection',
  opportunity_closed: 'the opportunity was won or lost',
}

const dayFormat = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', timeZone: 'UTC' })

function text(value: unknown): string | null {
  return typeof value === 'string' && value.length > 0 ? value : null
}

function decimalText(value: unknown): string | null {
  const raw = text(value)
  if (!raw || !/^-?\d+(\.\d+)?$/.test(raw)) return null
  return raw.replace(/\.00$/, '')
}

function shortDay(value: unknown): string | null {
  const raw = text(value)
  if (!raw) return null
  const parsed = new Date(raw.length === 10 ? `${raw}T00:00:00Z` : raw)
  return Number.isNaN(parsed.getTime()) ? null : dayFormat.format(parsed)
}

function plural(count: number, noun: string): string {
  return `${String(count)} ${noun}${count === 1 ? '' : 's'}`
}

const VIA_LABEL: Record<string, string> = { manual: 'edited in REVNEX', hubspot: 'HubSpot', salesforce: 'Salesforce' }

/**
 * A human summary of an automatic signal's evidence. Reads ONLY known keys
 * (never renders raw JSON); anything unexpected is skipped.
 */
export function evidenceSummary(signalType: string, evidence: Record<string, unknown>): string[] {
  const lines: string[] = []
  if (signalType === 'inbound_interest' || signalType === 'meeting_momentum') {
    const days = Array.isArray(evidence.days) ? evidence.days.map(shortDay).filter((d): d is string => d !== null) : []
    if (days.length > 0) lines.push(`On ${days.join(', ')} (UTC)`)
    const counts = evidence.counts
    if (counts && typeof counts === 'object') {
      const parts = Object.entries(counts as Record<string, unknown>)
        .filter((entry): entry is [string, number] => typeof entry[1] === 'number')
        .map(([kind, count]) => plural(count, kind))
      if (parts.length > 0) lines.push(parts.join(', '))
    }
  } else if (signalType === 'engagement_rising') {
    const previous = evidence.previous as Record<string, unknown> | undefined
    const current = evidence.current as Record<string, unknown> | undefined
    const describe = (snapshot: Record<string, unknown> | undefined) => {
      const category = text(snapshot?.category)
      const score = typeof snapshot?.score === 'number' ? ` (${String(snapshot.score)})` : ''
      return category ? `${category.charAt(0).toUpperCase()}${category.slice(1)}${score}` : null
    }
    const from = describe(previous)
    const to = describe(current)
    const since = shortDay(previous?.computed_at)
    if (from && to) lines.push(`Engagement ${from} → ${to}${since ? ` since ${since}` : ''}`)
  } else if (signalType === 'new_opportunity') {
    const created = shortDay(evidence.created_at)
    const source = text(evidence.source)
    const where = evidence.created_at_basis === 'crm' && source ? ` in ${VIA_LABEL[source] ?? source}` : ''
    if (created) lines.push(`Created ${created}${where}`)
  } else if (signalType === 'opportunity_probability_increased') {
    const from = decimalText(evidence.from)
    const to = decimalText(evidence.to)
    const via = text(evidence.changed_via)
    if (from && to) lines.push(`Probability ${from}% → ${to}%${via ? ` (${VIA_LABEL[via] ?? via})` : ''}`)
  } else if (signalType === 'opportunity_value_increased') {
    const from = text(evidence.from)
    const to = text(evidence.to)
    const currency = text(evidence.currency)
    const via = text(evidence.changed_via)
    if (from && to && currency && decimalText(from) && decimalText(to)) {
      lines.push(
        `Amount ${formatExactMoney(from, currency)} → ${formatExactMoney(to, currency)}${via ? ` (${VIA_LABEL[via] ?? via})` : ''}`,
      )
    }
  }
  return lines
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
