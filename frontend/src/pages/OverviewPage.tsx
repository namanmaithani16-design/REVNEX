import { Building2, Cable, History, Sparkles, Target, UserRound, Users } from 'lucide-react'
import { useCallback } from 'react'
import { Link } from 'react-router'

import { PageHeader } from '../components/PageHeader'
import { SystemStatusPanel } from '../components/SystemStatusPanel'
import { ErrorState } from '../components/crm/ListStates'
import { Badge } from '../components/ui/Badge'
import { EmptyState } from '../components/ui/EmptyState'
import { Panel } from '../components/ui/Panel'
import { LoadingBlock } from '../components/ui/Spinner'
import { StatCard } from '../components/ui/StatCard'
import { useApiQuery } from '../hooks/useApiQuery'
import { useAuth } from '../hooks/useAuth'
import { useBackendHealth } from '../hooks/useBackendHealth'
import { formatDateTime, LEAD_STATUSES, plural } from '../lib/labels'
import { getDashboardSummary } from '../services/crmService'
import { listAuditEvents } from '../services/organizationService'

const PLANNED_INTEGRATIONS = [
  { name: 'HubSpot', category: 'CRM' },
  { name: 'Salesforce', category: 'CRM' },
  { name: 'Gmail', category: 'Email' },
  { name: 'Billing & subscriptions', category: 'Revenue' },
  { name: 'Support platform', category: 'Support' },
  { name: 'Product analytics', category: 'Usage' },
] as const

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
  const { data, error } = useApiQuery(fetcher)
  if (error !== null) return <ErrorState error={error} />
  if (!data) return <LoadingBlock />
  if (data.items.length === 0) {
    return <EmptyState icon={History} title="Nothing has happened yet" description="Changes made by your team will be listed here." />
  }
  return (
    <ul className="divide-y divide-navy-700/70 text-sm">
      {data.items.map((event) => (
        <li key={event.id} className="flex items-center justify-between gap-3 py-2">
          <span className="text-slate-200">{describeEvent(event.event_type)}</span>
          <span className="shrink-0 text-xs text-slate-500">{formatDateTime(event.created_at)}</span>
        </li>
      ))}
    </ul>
  )
}

export function OverviewPage() {
  const { activeOrganization, can } = useAuth()
  const { systemStatus, isRefreshing, refresh } = useBackendHealth()
  const fetchSummary = useCallback((signal: AbortSignal) => getDashboardSummary(signal), [])
  const summary = useApiQuery(fetchSummary)
  const data = summary.data

  return (
    <>
      <PageHeader
        title="Overview"
        description={`${activeOrganization?.organization_name ?? ''} · live figures from your organization's data`}
      />

      {summary.error !== null && <ErrorState error={summary.error} onRetry={summary.reload} />}
      <section aria-label="Key metrics" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <StatCard
          label="Companies"
          value={data?.companies_total ?? 0}
          icon={Building2}
          hint={data ? plural(data.companies_by_stage.customer ?? 0, 'customer') : 'Loading…'}
        />
        <StatCard label="Contacts" value={data?.contacts_total ?? 0} icon={UserRound} hint="People in your CRM" />
        <StatCard
          label="Open leads"
          value={data?.leads_open ?? 0}
          icon={Target}
          hint={data ? `${plural(data.leads_total, 'lead')} in total` : 'Loading…'}
        />
        <StatCard label="Active members" value={data?.active_members ?? 0} icon={Users} hint="People in this organization" />
      </section>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Panel title="Lead pipeline by status" icon={Target} className="lg:col-span-2">
          {!data && summary.error === null && <LoadingBlock />}
          {data?.leads_total === 0 && (
            <EmptyState
              icon={Target}
              title="No leads yet"
              description="Leads you add will be counted here by status."
            />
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
                      <div className="h-full rounded-full bg-gradient-to-r from-blue-500 to-violet-500" style={{ width: `${percent}%` }} />
                    </div>
                  </li>
                )
              })}
            </ul>
          )}
        </Panel>

        <SystemStatusPanel systemStatus={systemStatus} isRefreshing={isRefreshing} onRefresh={refresh} />

        <Panel title="Recent Activity" icon={History} className="lg:col-span-2">
          {activeOrganization && can('audit:read') ? (
            <RecentActivity organizationId={activeOrganization.organization_id} />
          ) : (
            <EmptyState
              icon={History}
              title="Visible to owners and admins"
              description="The organization's activity log is shown to owners and admins."
            />
          )}
        </Panel>

        <Panel title="AI Intelligence" icon={Sparkles}>
          <EmptyState
            icon={Sparkles}
            title="No AI insights yet"
            description="Research, scoring and outreach agents are planned for Sprint 7 and will always require human approval before acting."
          />
        </Panel>

        <Panel title="Integration Status" icon={Cable} className="lg:col-span-3">
          <ul className="grid gap-x-8 divide-navy-700/70 sm:grid-cols-2 lg:grid-cols-3">
            {PLANNED_INTEGRATIONS.map((integration) => (
              <li key={integration.name} className="flex items-center justify-between gap-3 py-2.5 text-sm">
                <span>
                  <span className="text-slate-200">{integration.name}</span>
                  <span className="ml-2 text-xs text-slate-500">{integration.category}</span>
                </span>
                <Badge tone="neutral">Not connected</Badge>
              </li>
            ))}
          </ul>
        </Panel>
      </div>
    </>
  )
}
