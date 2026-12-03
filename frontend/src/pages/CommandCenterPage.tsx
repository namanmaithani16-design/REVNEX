import { Banknote, Building2, Crown, History, ListChecks, Radar, Sparkles, Target, UserRound, Users } from 'lucide-react'
import { useCallback, useMemo, useState } from 'react'
import { Link, Navigate, useSearchParams } from 'react-router'

import { PageHeader } from '../components/PageHeader'
import { NextActionsPanel } from '../components/command-center/NextActionsPanel'
import { PanelBoundary } from '../components/command-center/PanelBoundary'
import { PanelSkeleton } from '../components/command-center/PanelSkeleton'
import { PriorityAccountsPanel } from '../components/command-center/PriorityAccountsPanel'
import { PriorityOpportunitiesPanel } from '../components/command-center/PriorityOpportunitiesPanel'
import { NEXT_ACTIONS_ANCHOR, type SharedActions } from '../components/command-center/priorityPanelParts'
import { RevenueOverview } from '../components/command-center/RevenueOverview'
import { SignalsPanel } from '../components/command-center/SignalsPanel'
import { WorkspaceHealth } from '../components/command-center/WorkspaceHealth'
import { ErrorState } from '../components/crm/ListStates'
import { Badge } from '../components/ui/Badge'
import { EmptyState } from '../components/ui/EmptyState'
import { Panel } from '../components/ui/Panel'
import { StatCard } from '../components/ui/StatCard'
import { useApiQuery } from '../hooks/useApiQuery'
import { useAuth } from '../hooks/useAuth'
import { useBackendHealth } from '../hooks/useBackendHealth'
import { formatDateTime, LEAD_STATUSES, plural } from '../lib/labels'
import { clearNextActionsFilters, hasNextActionsFilters } from '../lib/nextActionsFilters'
import { clearSignalFilters, hasSignalFilters } from '../lib/signalFilters'
import { indexActions } from '../lib/priorityActions'
import { getDashboardSummary } from '../services/crmService'
import { getNextActions } from '../services/intelligenceService'
import { listAuditEvents, listMembers } from '../services/organizationService'

/** "company.created" -> "Company created" */
function describeEvent(eventType: string): string {
  const text = eventType.replace(/[._]/g, ' ')
  return text.charAt(0).toUpperCase() + text.slice(1)
}

function RecentActivity({ organizationId }: { organizationId: string }) {
  const fetcher = useCallback(
    (signal: AbortSignal) => listAuditEvents(organizationId, 8, signal),
    [organizationId],
  )
  const { data, error, reload } = useApiQuery(fetcher)
  if (error !== null) return <ErrorState error={error} onRetry={reload} />
  if (!data) return <PanelSkeleton label="Loading recent activity…" rows={4} />
  if (data.items.length === 0) {
    return <EmptyState icon={History} title="Nothing has happened yet" description="Changes made by your team will be listed here." />
  }
  return (
    <ul className="divide-y divide-navy-700/70 text-sm">
      {data.items.map((event) => (
        <li key={event.id} className="flex items-center justify-between gap-3 py-2">
          <span className="text-slate-200">{describeEvent(event.event_type)}</span>
          <span className="shrink-0 text-xs text-slate-400">{formatDateTime(event.created_at)}</span>
        </li>
      ))}
    </ul>
  )
}

/** CRM counts and the lead pipeline (GET /dashboard/summary), as on the former Overview. */
function WorkspaceOverview() {
  const fetchSummary = useCallback((signal: AbortSignal) => getDashboardSummary(signal), [])
  const summary = useApiQuery(fetchSummary)
  const data = summary.data
  // Without an answer there is no count: never a 0 that could pass for data.
  const missingHint = summary.error === null ? 'Loading…' : 'Not available'
  return (
    <>
      {summary.error !== null && <ErrorState error={summary.error} onRetry={summary.reload} />}
      <section aria-label="Workspace metrics" className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatCard
          label="Companies"
          value={data?.companies_total ?? '—'}
          icon={Building2}
          hint={data ? plural(data.companies_by_stage.customer ?? 0, 'customer') : missingHint}
        />
        <StatCard label="Contacts" value={data?.contacts_total ?? '—'} icon={UserRound} hint={data ? 'People in your CRM' : missingHint} />
        <StatCard
          label="Open leads"
          value={data?.leads_open ?? '—'}
          icon={Target}
          hint={data ? `${plural(data.leads_total, 'lead')} in total` : missingHint}
        />
        <StatCard
          label="Active members"
          value={data?.active_members ?? '—'}
          icon={Users}
          hint={data ? 'People in this organization' : missingHint}
        />
      </section>

      <div className="grid grid-cols-1 gap-6 md:grid-cols-2 lg:grid-cols-3">
        <Panel headingLevel={3} title="Lead pipeline by status" icon={Target} className="lg:col-span-2">
          {!data && summary.error === null && <PanelSkeleton label="Loading lead pipeline…" rows={4} />}
          {data?.leads_total === 0 && (
            <EmptyState icon={Target} title="No leads yet" description="Leads you add will be counted here by status." />
          )}
          {data && data.leads_total > 0 && (
            <ul className="space-y-3">
              {LEAD_STATUSES.map((status) => {
                const count = data.leads_by_status[status.value] ?? 0
                const percent = Math.round((count / data.leads_total) * 100)
                return (
                  <li key={status.value}>
                    <div className="mb-1 flex justify-between text-sm">
                      <Link to={`/leads?status=${status.value}`} className="text-slate-300 hover:text-white">
                        {status.label}
                      </Link>
                      <span className="text-slate-400 tabular-nums">{count}</span>
                    </div>
                    <div className="h-2 overflow-hidden rounded-full bg-navy-800" aria-hidden="true">
                      <div
                        className="h-full rounded-full bg-gradient-to-r from-blue-500 to-violet-500"
                        style={{ width: `${String(percent)}%` }}
                      />
                    </div>
                  </li>
                )
              })}
            </ul>
          )}
        </Panel>
        <AiIntelligencePanel />
      </div>
    </>
  )
}

/** Honest placeholder: AI agents are planned (Sprint 7), not built. */
function AiIntelligencePanel() {
  return (
    <Panel headingLevel={3} title="AI Intelligence" icon={Sparkles}>
      <EmptyState
        icon={Sparkles}
        title="Planned for Sprint 7"
        description="Research, scoring and outreach agents are not built yet. When they arrive they will always require human approval before acting."
      />
    </Panel>
  )
}

/**
 * Everything below the header, for ONE organization. The page mounts it with
 * `key={organization id}`, so a switch discards every panel's data, filter
 * state and in-flight request (they are aborted) and loads the new
 * organization from scratch.
 */
function CommandCenterContent() {
  const { activeOrganization, can } = useAuth()
  const health = useBackendHealth()
  // ONE member list for every panel that names people (owners, history actors,
  // the owner picker), and none without members:read.
  const canMembers = can('members:read')
  const organizationId = activeOrganization?.organization_id ?? null
  const membersQuery = useApiQuery(
    useCallback(
      (signal: AbortSignal) =>
        canMembers && organizationId ? listMembers(organizationId, signal) : Promise.resolve(null),
      [canMembers, organizationId],
    ),
  )
  const members = membersQuery.data
  // Stored priority (and its actions / live "Why?") needs all three read permissions.
  const canPriority = can('companies:read') && can('opportunities:read') && can('signals:read')
  // ONE next-actions request for both priority panels (never per row).
  const actionsQuery = useApiQuery(
    useCallback(
      (signal: AbortSignal) => (canPriority ? getNextActions({ page_size: 100 }, signal) : Promise.resolve(null)),
      [canPriority],
    ),
  )
  const actionsPage = actionsQuery.data
  const actions: SharedActions = useMemo(
    () => ({
      enabled: canPriority,
      index: actionsPage ? indexActions(actionsPage) : null,
      error: actionsQuery.error,
      reload: actionsQuery.reload,
    }),
    [canPriority, actionsPage, actionsQuery.error, actionsQuery.reload],
  )

  return (
    <div className="space-y-8">
      {can('opportunities:read') ? (
        <PanelBoundary title="Revenue overview">
          <RevenueOverview />
        </PanelBoundary>
      ) : (
        <Panel title="Revenue overview" icon={Banknote}>
          <EmptyState
            icon={Banknote}
            title="Not available for your role"
            description="Revenue figures need permission to read opportunities. Ask an admin if you need them."
          />
        </Panel>
      )}

      <section aria-labelledby="priorities-heading" className="space-y-4">
        <div>
          <h2 id="priorities-heading" className="flex items-center gap-2 text-base font-semibold text-white">
            <Crown aria-hidden="true" className="size-4 text-blue-400" />
            Priorities
          </h2>
          <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-400">
            <Badge tone="neutral">Stored intelligence</Badge>
            <span>Computed by the priority worker; each row shows how current it is.</span>
          </p>
        </div>
        <div className="grid grid-cols-1 gap-6 md:grid-cols-2">
          <PanelBoundary title="Priority accounts">
            {can('companies:read') ? (
              <PriorityAccountsPanel actions={actions} canPriority={canPriority} members={members} />
            ) : (
              <Panel headingLevel={3} title="Priority accounts" icon={Crown}>
                <EmptyState icon={Crown} title="Not available for your role" description="Needs permission to read companies." />
              </Panel>
            )}
          </PanelBoundary>
          <PanelBoundary title="Priority opportunities">
            {can('opportunities:read') ? (
              <PriorityOpportunitiesPanel actions={actions} canPriority={canPriority} />
            ) : (
              <Panel headingLevel={3} title="Priority opportunities" icon={Target}>
                <EmptyState icon={Target} title="Not available for your role" description="Needs permission to read opportunities." />
              </Panel>
            )}
          </PanelBoundary>
        </div>
      </section>

      <section id={NEXT_ACTIONS_ANCHOR} aria-labelledby="next-actions-heading" className="scroll-mt-20 space-y-4">
        <div>
          <h2 id="next-actions-heading" className="flex items-center gap-2 text-base font-semibold text-white">
            <ListChecks aria-hidden="true" className="size-4 text-blue-400" />
            Next actions
          </h2>
          <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-400">
            <Badge tone="neutral">Stored suggestions</Badge>
            <span>From the stored priorities, in their ranking order; "Why? (live)" evaluates now.</span>
          </p>
        </div>
        <PanelBoundary title="Next actions">
          {canPriority ? (
            <NextActionsPanel members={members} />
          ) : (
            <Panel headingLevel={3} title="Suggestions" icon={ListChecks}>
              <EmptyState
                icon={ListChecks}
                title="Not available for your role"
                description="Next actions need permission to read companies, opportunities and signals."
              />
            </Panel>
          )}
        </PanelBoundary>
      </section>

      <section aria-labelledby="signals-heading" className="space-y-4">
        <div>
          <h2 id="signals-heading" className="flex items-center gap-2 text-base font-semibold text-white">
            <Radar aria-hidden="true" className="size-4 text-blue-400" />
            Buying signals
          </h2>
          <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-400">
            <Badge tone="neutral">Recorded &amp; detected signals</Badge>
            <span>Entered by your team or detected automatically from REVNEX data; read-only here.</span>
          </p>
        </div>
        <PanelBoundary title="Buying signals">
          {can('signals:read') ? (
            <SignalsPanel members={members} />
          ) : (
            <Panel headingLevel={3} title="Signals" icon={Radar}>
              <EmptyState icon={Radar} title="Not available for your role" description="Needs permission to read signals." />
            </Panel>
          )}
        </PanelBoundary>
      </section>

      <section aria-labelledby="workspace-heading" className="space-y-6">
        <h2 id="workspace-heading" className="text-base font-semibold text-white">
          Workspace
        </h2>
        <PanelBoundary title="Workspace metrics">
          <WorkspaceOverview />
        </PanelBoundary>
        <PanelBoundary title="Recent activity">
          <Panel headingLevel={3} title="Recent Activity" icon={History}>
            {activeOrganization && can('audit:read') ? (
              <RecentActivity organizationId={activeOrganization.organization_id} />
            ) : (
              <EmptyState
                icon={History}
                title="Not available for your role"
                description="The organization's activity log is shown to owners and admins."
              />
            )}
          </Panel>
        </PanelBoundary>
      </section>

      <PanelBoundary title="Workspace health">
        <WorkspaceHealth health={health} showIntegrations={can('integrations:read')} />
      </PanelBoundary>
    </div>
  )
}

/**
 * Revenue Command Center (Sprint 5.3a), the dashboard at `/`. Every panel
 * checks its own permission, loads on its own and fails on its own: one
 * failing panel never takes the page down.
 *
 * Organization switch: the PRIMARY safeguard is `AppLayout`, which keys
 * `<main>` by organization (since Sprint 2), so a switch remounts this page
 * (pinned by layouts/AppLayout.test.tsx). The reset below (Sprint 5.3c) is a
 * SECOND safeguard for this page on its own (e.g. rendered without that
 * layout): it clears the Next Actions and buying-signal URL filters (member
 * ids belong to one organization) and mounts fresh content for the new
 * organization, so nothing of the previous one stays on screen.
 */
export function CommandCenterPage() {
  const { activeOrganization } = useAuth()
  const organizationId = activeOrganization?.organization_id ?? null
  const [searchParams] = useSearchParams()
  const [shownOrganizationId, setShownOrganizationId] = useState(organizationId)
  const [clearingFilters, setClearingFilters] = useState(false)
  // Organization-scoped URL filters (member ids, record filters): Next actions and signals.
  const hasFilters = hasNextActionsFilters(searchParams) || hasSignalFilters(searchParams)

  // Adjusting state while rendering (React's pattern for "a prop changed"):
  // the old content is never rendered for the new organization.
  if (organizationId !== shownOrganizationId) {
    setShownOrganizationId(organizationId)
    setClearingFilters(hasFilters)
  } else if (clearingFilters && !hasFilters) {
    setClearingFilters(false)
  }
  const switching = organizationId !== shownOrganizationId || (clearingFilters && hasFilters)

  return (
    <>
      <PageHeader
        title="Revenue Command Center"
        description={`${activeOrganization?.organization_name ?? ''} · revenue, priorities, next actions and buying signals at a glance`}
      />
      {switching ? (
        <>
          {clearingFilters && <Navigate to={{ search: clearSignalFilters(clearNextActionsFilters(searchParams)).toString() }} replace />}
          <PanelSkeleton label="Switching organization…" rows={6} />
        </>
      ) : (
        <CommandCenterContent key={organizationId ?? 'none'} />
      )}
    </>
  )
}
