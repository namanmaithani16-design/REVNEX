import { Link } from 'react-router'

import { categoryLabel, URGENCY_LABELS } from '../../lib/actionLabels'
import { formatDateTime } from '../../lib/labels'
import { evidenceItemText } from '../../lib/priorityEvidence'
import { TOUCH_TEXT_CONTROL } from '../../lib/touchTargets'
import type { NextAction } from '../../types/api'
import { FreshnessIndicator } from '../intelligence/FreshnessIndicator'
import { PriorityBadge } from '../intelligence/PriorityBadge'
import { Badge } from '../ui/Badge'
import { PriorityWhy } from './PriorityWhy'

/** The stored priority result the action comes from (`source` carries no id of its own). */
function sourceEntity(action: NextAction): { kind: 'company' | 'opportunity'; id: string } | null {
  if (action.source.type === 'company') {
    return action.company_id === null ? null : { kind: 'company', id: action.company_id }
  }
  // An orphan deal's result only carries that deal's own actions.
  return { kind: 'opportunity', id: action.entity_id }
}

function RelatedRecords({ action }: { action: NextAction }) {
  const deal = action.entity_type === 'opportunity' ? (action.opportunity_name ?? 'Opportunity') : null
  if (action.company_id === null) {
    // A deal without a company: no company page to link to (as in Priority opportunities).
    return (
      <>
        {deal && <span className="text-slate-300">{deal}</span>}
        <Badge tone="neutral">Orphan · no company</Badge>
      </>
    )
  }
  return (
    <>
      <Link to={`/companies/${action.company_id}`} className="text-slate-300 hover:text-blue-300">
        {action.company_name ?? 'View company'}
      </Link>
      {deal && (
        <>
          <span aria-hidden="true">›</span>
          <span className="text-slate-300">{deal}</span>
        </>
      )}
    </>
  )
}

/**
 * One STORED suggestion (GET /intelligence/actions), shown exactly as the
 * API returned it: text, reason, evidence, the source's tier / urgency and
 * how current that source is. A suggestion only: there is no completion,
 * dismissal or execution. "Why? (live)" evaluates the source NOW, on demand.
 */
export function NextActionItem({ action }: { action: NextAction }) {
  const category = categoryLabel(action.category)
  const source = sourceEntity(action)
  const name = action.opportunity_name ?? action.company_name ?? 'this suggestion'
  return (
    <li className="py-4">
      <div className="flex flex-wrap items-start gap-2">
        <Badge tone={category.tone}>{category.label}</Badge>
        <p className="min-w-0 flex-1 text-sm font-medium text-slate-100">{action.text}</p>
      </div>
      <p className="mt-1 text-sm text-slate-400">{action.reason}</p>
      <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-400">
        <RelatedRecords action={action} />
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-400">
        <PriorityBadge tier={action.source.tier} />
        <span>{URGENCY_LABELS[action.source.urgency]}</span>
        <span>· {action.source.type === 'company' ? 'From account priority' : 'From deal priority'}</span>
        <FreshnessIndicator priority={action.source} />
        <span className="text-slate-400">computed {formatDateTime(action.source.evaluated_at)}</span>
      </div>
      <div className="mt-1 flex flex-wrap gap-x-4">
        {action.evidence.length > 0 && (
          <details className="mt-1">
            <summary className={`cursor-pointer text-xs text-blue-300 hover:text-blue-200 ${TOUCH_TEXT_CONTROL}`}>
              Evidence ({action.evidence.length})
            </summary>
            <ul className="mt-1 space-y-0.5 text-xs text-slate-400" aria-label={`Evidence for: ${action.text}`}>
              {action.evidence.map((item, index) => (
                <li key={`${item.type}-${item.id}-${String(index)}`}>{evidenceItemText(item)}</li>
              ))}
            </ul>
          </details>
        )}
        {source && <PriorityWhy kind={source.kind} id={source.id} name={name} label="Why? (live)" />}
      </div>
    </li>
  )
}
