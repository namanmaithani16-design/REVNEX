import { Building2, Crown } from 'lucide-react'
import { useCallback } from 'react'
import { Link } from 'react-router'

import { useApiQuery } from '../../hooks/useApiQuery'
import { fullName } from '../../lib/labels'
import { companyActions } from '../../lib/priorityActions'
import { listCompanies } from '../../services/crmService'
import type { CompanyListItem, Member } from '../../types/api'
import { ErrorState } from '../crm/ListStates'
import { EmptyState } from '../ui/EmptyState'
import { Panel } from '../ui/Panel'
import { PriorityRowsSkeleton } from './LayoutSkeletons'
import { ActionsFootnote, PriorityAccessRequired, SuggestionsChip, type SharedActions } from './priorityPanelParts'
import { PriorityMetrics } from './PriorityMetrics'
import { PriorityWhy } from './PriorityWhy'

export const PRIORITY_ROWS = 8

function ownerLabel(members: Member[] | null, userId: string | null): string | null {
  if (!userId) return 'No owner'
  // Name the owner only when the member list is known (never guess "former member").
  const member = members?.find((m) => m.user_id === userId)
  return member ? `Owner ${fullName(member)}` : null
}

function AccountRow({
  company,
  members,
  actions,
  canExplain,
}: {
  company: CompanyListItem
  members: Member[] | null
  actions: SharedActions
  canExplain: boolean
}) {
  const owner = ownerLabel(members, company.owner_user_id)
  const rowActions = actions.index ? companyActions(actions.index, company.id) : []
  return (
    <li className="py-3">
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <Link to={`/companies/${company.id}`} className="truncate font-medium text-slate-100 hover:text-blue-300">
          {company.name}
        </Link>
        {owner && <span className="text-xs text-slate-400">{owner}</span>}
      </div>
      <div className="mt-1">
        <PriorityMetrics priority={company.priority} />
      </div>
      <SuggestionsChip actions={rowActions} name={company.name} />
      {canExplain && company.priority !== null && <PriorityWhy kind="company" id={company.id} name={company.name} />}
    </li>
  )
}

/** The priority-sorted list; rendered only with companies + opportunities + signals read. */
function PriorityAccountsList({ actions, members }: { actions: SharedActions; members: Member[] | null }) {
  const { data, error, reload } = useApiQuery(
    useCallback((signal: AbortSignal) => listCompanies({ sort: 'priority', page_size: PRIORITY_ROWS }, signal), []),
  )

  return (
    <Panel headingLevel={3}
      title="Priority accounts"
      icon={Crown}
      action={
        <Link to="/companies?sort=priority" className="text-xs text-blue-300 hover:text-blue-200">
          View all by priority
        </Link>
      }
    >
      {error !== null && <ErrorState error={error} onRetry={reload} />}
      {error === null && !data && <PriorityRowsSkeleton label="Loading priority accounts…" rows={PRIORITY_ROWS} />}
      {data?.items.length === 0 && (
        <EmptyState icon={Building2} title="No companies yet" description="Companies you add are ranked here by priority." />
      )}
      {data && data.items.length > 0 && (
        <>
          {data.items.every((company) => (company.priority?.tier ?? null) === null) && (
            <p className="mb-2 text-xs text-slate-400">
              Priorities are not computed yet: the priority worker computes them, and nothing is ranked until then.
            </p>
          )}
          <ul className="divide-y divide-navy-700/70">
            {data.items.map((company) => (
              <AccountRow key={company.id} company={company} members={members} actions={actions} canExplain />
            ))}
          </ul>
          <ActionsFootnote actions={actions} />
        </>
      )}
    </Panel>
  )
}

/**
 * Priority accounts (Sprint 5.3b): the top companies by STORED priority
 * (GET /companies?sort=priority). Unranked companies (not computed yet) come
 * last and show no tier. Only company-level suggestions are COUNTED here
 * (a chip to the Next Actions section, which holds their details).
 *
 * The API refuses `sort=priority` (403) without companies + opportunities +
 * signals read, so without `canPriority` NO request is made and the panel
 * says which access is needed.
 */
export function PriorityAccountsPanel({
  actions,
  canPriority,
  members,
}: {
  actions: SharedActions
  /** May read companies + opportunities + signals (stored priority, live "Why?"). */
  canPriority: boolean
  /** The page's ONE member list (null without members:read or while loading): owners are named only from it. */
  members: Member[] | null
}) {
  if (!canPriority) return <PriorityAccessRequired title="Priority accounts" icon={Crown} />
  return <PriorityAccountsList actions={actions} members={members} />
}
