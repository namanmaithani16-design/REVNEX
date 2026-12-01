/**
 * Evidence of a priority reason or a suggested action, as display text. Only
 * what the API returned is shown: "field: value" when both are present,
 * otherwise the record type (e.g. "signal record"). Nothing is invented.
 */
import type { PriorityEvidence } from '../types/api'

export function evidenceItemText(item: PriorityEvidence): string {
  if (item.field !== null && item.value !== null) return `${item.field.replace(/_/g, ' ')}: ${item.value}`
  return `${item.type.replace(/_/g, ' ')} record`
}

/** "field: value" pairs joined (the compact form used under live reasons); null when none has both. */
export function evidenceSummary(evidence: readonly PriorityEvidence[]): string | null {
  const parts = evidence
    .filter((item) => item.field !== null && item.value !== null)
    .map((item) => evidenceItemText(item))
  return parts.length > 0 ? parts.join(' · ') : null
}
