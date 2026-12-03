import { useCallback, useState } from 'react'

import { useApiQuery } from '../../hooks/useApiQuery'
import { formatDateTime } from '../../lib/labels'
import { evidenceSummary } from '../../lib/priorityEvidence'
import { TOUCH_TEXT_CONTROL } from '../../lib/touchTargets'
import { getErrorStatus } from '../../services/apiClient'
import { getCompanyPriority, getOpportunityPriority } from '../../services/intelligenceService'
import type { CompanyPriority, OpportunityPriority, PriorityReason } from '../../types/api'
import { ErrorState } from '../crm/ListStates'
import { PanelSkeleton } from './PanelSkeleton'

type Kind = 'company' | 'opportunity'

function evidenceText(reason: PriorityReason): string | null {
  return evidenceSummary(reason.evidence)
}

function WhyContent({ kind, id }: { kind: Kind; id: string }) {
  const { data, error, reload } = useApiQuery(
    useCallback(
      (signal: AbortSignal): Promise<CompanyPriority | OpportunityPriority> =>
        kind === 'company' ? getCompanyPriority(id, signal) : getOpportunityPriority(id, signal),
      [kind, id],
    ),
  )
  if (error !== null) {
    if (getErrorStatus(error) === 409) {
      return <p className="text-xs text-slate-400">This deal is no longer open, so it has no priority.</p>
    }
    return <ErrorState error={error} onRetry={reload} />
  }
  if (!data) return <PanelSkeleton label="Evaluating now…" rows={2} />
  const reasons = [...data.urgency.reasons, ...data.importance.reasons].filter((reason) => reason.contributes)
  return (
    <div className="space-y-2 text-xs">
      <p className="text-slate-400">
        <span className="font-medium text-blue-300">Live evaluation</span> · {formatDateTime(data.evaluated_at)} ·{' '}
        {data.tier} · urgency {data.urgency.level} · importance {data.importance.level} · confidence{' '}
        {data.confidence.level}
      </p>
      {reasons.length === 0 ? (
        <p className="text-slate-400">No deciding reasons right now.</p>
      ) : (
        <ul className="space-y-1">
          {reasons.map((reason, index) => {
            const evidence = evidenceText(reason)
            return (
              <li key={`${reason.code}-${String(index)}`} className="text-slate-300">
                {reason.text}
                {evidence && <span className="block text-slate-400">{evidence}</span>}
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}

/**
 * "Why?" for one priority row (Sprint 5.3b): evaluates the entity LIVE
 * (GET /intelligence/companies|opportunities/{id}) only when opened, and
 * says so, since the stored tier next to it may be older. Closing it aborts
 * the request.
 */
export function PriorityWhy({
  kind,
  id,
  name,
  label = 'Why?',
}: {
  kind: Kind
  id: string
  name: string
  /** Visible summary text (Next Actions says "Why? (live)" next to stored suggestions). */
  label?: string
}) {
  const [open, setOpen] = useState(false)
  return (
    <details
      className="mt-1"
      onToggle={(event) => {
        setOpen(event.currentTarget.open)
      }}
    >
      <summary
        className={`cursor-pointer text-xs text-blue-300 hover:text-blue-200 ${TOUCH_TEXT_CONTROL}`}
        aria-label={`Why: ${name}`}
      >
        {label}
      </summary>
      <div className="mt-2 rounded-lg bg-navy-950/40 p-3 ring-1 ring-inset ring-navy-700">
        {open && <WhyContent kind={kind} id={id} />}
      </div>
    </details>
  )
}
