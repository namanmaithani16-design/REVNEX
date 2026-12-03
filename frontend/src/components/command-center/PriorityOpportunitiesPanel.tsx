import { Target } from 'lucide-react'
import { useCallback, useMemo } from 'react'
import { Link } from 'react-router'

import { useApiQuery } from '../../hooks/useApiQuery'
import { useCompanyOptions } from '../../hooks/useCompanyOptions'
import { formatDate, formatExactMoney } from '../../lib/labels'
import { opportunityActions } from '../../lib/priorityActions'
import { listOpportunities } from '../../services/opportunityService'
import type { OpportunityListItem } from '../../types/api'
import { ErrorState } from '../crm/ListStates'
import { Badge } from '../ui/Badge'
import { EmptyState } from '../ui/EmptyState'
import { Panel } from '../ui/Panel'
import { PriorityRowsSkeleton } from './LayoutSkeletons'
import { PRIORITY_ROWS } from './PriorityAccountsPanel'
import { ActionsFootnote, PriorityAccessRequired, SuggestionsChip, type SharedActions } from './priorityPanelParts'
import { PriorityMetrics } from './PriorityMetrics'
import { PriorityWhy } from './PriorityWhy'

/** Local calendar date as YYYY-MM-DD (close dates are calendar dates). */
function today(): string {
  const now = new Date()
  return `${String(now.getFullYear())}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`
}

/** The exact amount in its own currency; never converted, never a guessed currency. */
function amountText(deal: OpportunityListItem): string {
  if (deal.amount === null) return 'No amount'
  if (deal.currency === null) return `${deal.amount} (no currency)`
  return formatExactMoney(deal.amount, deal.currency)
}

function CompanyCell({ deal, names }: { deal: OpportunityListItem; names: ReadonlyMap<string, string> }) {
  if (deal.company_id === null) return <Badge tone="neutral">Orphan · no company</Badge>
  const name = names.get(deal.company_id)
  return (
    <Link to={`/companies/${deal.company_id}`} className="text-slate-300 hover:text-blue-300">
      {name ?? 'View company'}
    </Link>
  )
}

function DealRow({
  deal,
  names,
  actions,
  canExplain,
  todayIso,
}: {
  deal: OpportunityListItem
  names: ReadonlyMap<string, string>
  actions: SharedActions
  canExplain: boolean
  todayIso: string
}) {
  const overdue = deal.expected_close_date !== null && deal.expected_close_date < todayIso
  const rowActions = actions.index ? opportunityActions(actions.index, deal.id) : []
  return (
    <li className="py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        {deal.company_id === null ? (
          <span className="truncate font-medium text-slate-100">{deal.name}</span>
        ) : (
          <Link to={`/companies/${deal.company_id}`} className="truncate font-medium text-slate-100 hover:text-blue-300">
            {deal.name}
          </Link>
        )}
        <span className="text-sm text-slate-200 tabular-nums">{amountText(deal)}</span>
      </div>
      <div className="mt-0.5 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-400">
        <CompanyCell deal={deal} names={names} />
        <span>· {deal.stage ?? 'No stage'}</span>
        <span>
          · Closes {formatDate(deal.expected_close_date)}
          {overdue && <span className="text-rose-300"> (overdue)</span>}
        </span>
      </div>
      <div className="mt-1">
        <PriorityMetrics priority={deal.priority} />
      </div>
      <SuggestionsChip actions={rowActions} name={deal.name} />
      {canExplain && deal.priority !== null && <PriorityWhy kind="opportunity" id={deal.id} name={deal.name} />}
    </li>
  )
}

/** The priority-sorted list; rendered only with companies + opportunities + signals read. */
function PriorityOpportunitiesList({ actions }: { actions: SharedActions }) {
  const { data, error, reload } = useApiQuery(
    useCallback(
      (signal: AbortSignal) => listOpportunities({ sort: 'priority', status: 'open', page_size: PRIORITY_ROWS }, signal),
      [],
    ),
  )
  // ONE lookup for company names (the first 100 by name); others show "View company".
  const { companies } = useCompanyOptions()
  const names = useMemo(() => new Map(companies.map((company) => [company.id, company.name])), [companies])
  const todayIso = today()

  return (
    <Panel headingLevel={3} title="Priority opportunities" icon={Target}>
      {error !== null && <ErrorState error={error} onRetry={reload} />}
      {error === null && !data && <PriorityRowsSkeleton label="Loading priority opportunities…" rows={PRIORITY_ROWS} />}
      {data?.items.length === 0 && (
        <EmptyState icon={Target} title="No open opportunities" description="Open deals are ranked here by priority." />
      )}
      {data && data.items.length > 0 && (
        <>
          <ul className="divide-y divide-navy-700/70">
            {data.items.map((deal) => (
              <DealRow key={deal.id} deal={deal} names={names} actions={actions} canExplain todayIso={todayIso} />
            ))}
          </ul>
          <ActionsFootnote
            actions={actions}
            extra="A deal's suggestions are listed when they are among its company's top 3."
          />
        </>
      )}
    </Panel>
  )
}

/**
 * Priority opportunities (Sprint 5.3b): the top OPEN deals by stored priority
 * (GET /opportunities?sort=priority&status=open), grouped and orphan deals.
 * Each deal appears once; only its own suggestions are counted (a chip to
 * the Next Actions section, which holds their details).
 *
 * The API refuses `sort=priority` (403) without companies + opportunities +
 * signals read, so without `canPriority` NO request is made (neither the list
 * nor the company-name lookup) and the panel says which access is needed.
 */
export function PriorityOpportunitiesPanel({ actions, canPriority }: { actions: SharedActions; canPriority: boolean }) {
  if (!canPriority) return <PriorityAccessRequired title="Priority opportunities" icon={Target} />
  return <PriorityOpportunitiesList actions={actions} />
}
