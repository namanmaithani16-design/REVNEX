import {
  Activity,
  Building2,
  Cable,
  History,
  Info,
  KanbanSquare,
  ShieldAlert,
  Sparkles,
  Users,
} from 'lucide-react'

import { appConfig } from '../app/config'
import { PageHeader } from '../components/PageHeader'
import { SystemStatusPanel } from '../components/SystemStatusPanel'
import { Badge } from '../components/ui/Badge'
import { EmptyState } from '../components/ui/EmptyState'
import { Panel } from '../components/ui/Panel'
import { StatCard } from '../components/ui/StatCard'
import { useBackendHealth } from '../hooks/useBackendHealth'

// Metrics are zero until real data sources exist. They are NOT sample data.
const METRICS = [
  { label: 'Total Customers', icon: Building2, hint: 'No customer data connected yet' },
  { label: 'Active Leads', icon: Users, hint: 'No lead sources connected yet' },
  { label: 'Open Opportunities', icon: KanbanSquare, hint: 'Pipeline arrives in Sprint 4' },
  { label: 'At-Risk Customers', icon: ShieldAlert, hint: 'Risk scoring arrives in Sprint 9' },
] as const

const PLANNED_INTEGRATIONS = [
  { name: 'HubSpot', category: 'CRM' },
  { name: 'Salesforce', category: 'CRM' },
  { name: 'Gmail', category: 'Email' },
  { name: 'Billing & subscriptions', category: 'Revenue' },
  { name: 'Support platform', category: 'Support' },
  { name: 'Product analytics', category: 'Usage' },
] as const

export function OverviewPage() {
  const { systemStatus, isRefreshing, refresh } = useBackendHealth()

  return (
    <>
      <PageHeader title="Overview" description={appConfig.tagline} />

      <div
        role="note"
        className="mb-6 flex items-start gap-3 rounded-xl border border-blue-500/20 bg-blue-500/5 p-4 text-sm text-slate-300"
      >
        <Info aria-hidden="true" className="mt-0.5 size-4 shrink-0 text-blue-400" />
        <p>
          <span className="font-medium text-white">No data sources are connected yet.</span> All
          figures below are real and currently zero. They will fill in automatically once
          integrations are configured.
        </p>
      </div>

      <section aria-label="Key metrics" className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        {METRICS.map((metric) => (
          <StatCard key={metric.label} label={metric.label} value={0} icon={metric.icon} hint={metric.hint} />
        ))}
      </section>

      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Panel title="Customer Activity" icon={Activity} className="lg:col-span-2">
          <EmptyState
            icon={Activity}
            title="No customer activity yet"
            description="Emails, meetings, product usage and support events will appear here once data sources are connected."
          />
        </Panel>

        <SystemStatusPanel systemStatus={systemStatus} isRefreshing={isRefreshing} onRefresh={refresh} />

        <Panel title="AI Intelligence" icon={Sparkles}>
          <EmptyState
            icon={Sparkles}
            title="No AI insights yet"
            description="Research, scoring and outreach agents are planned for Sprint 7 and will always require human approval before acting."
          />
        </Panel>

        <Panel title="Integration Status" icon={Cable}>
          <ul className="divide-y divide-navy-700/70">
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

        <Panel title="Recent Activity" icon={History}>
          <EmptyState
            icon={History}
            title="Nothing has happened yet"
            description="Changes made by your team and automations will be listed here."
          />
        </Panel>
      </div>
    </>
  )
}
