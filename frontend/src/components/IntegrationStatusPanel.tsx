import { Cable } from 'lucide-react'
import { useCallback } from 'react'
import { Link } from 'react-router'

import { useApiQuery } from '../hooks/useApiQuery'
import { CONNECTION_STATUS } from '../lib/integrationLabels'
import { listConnections } from '../services/integrationService'
import { ErrorState } from './crm/ListStates'
import { Badge } from './ui/Badge'
import { Panel } from './ui/Panel'
import { LoadingBlock } from './ui/Spinner'

const PROVIDERS = [
  { key: 'hubspot', name: 'HubSpot', category: 'CRM' },
  { key: 'salesforce', name: 'Salesforce', category: 'CRM' },
] as const

const PLANNED = [
  { name: 'Gmail', category: 'Email' },
  { name: 'Billing & subscriptions', category: 'Revenue' },
  { name: 'Support platform', category: 'Support' },
  { name: 'Product analytics', category: 'Usage' },
] as const

/** Real connection status from the API; future connectors are labelled "Planned". */
export function IntegrationStatusPanel() {
  const { data, error, reload } = useApiQuery(useCallback((signal: AbortSignal) => listConnections(signal), []))
  return (
    <Panel
      title="Integration Status"
      icon={Cable}
      className="lg:col-span-3"
      action={
        <Link to="/integrations" className="text-sm text-blue-400 hover:text-blue-300">
          Manage
        </Link>
      }
    >
      {error !== null && <ErrorState error={error} onRetry={reload} />}
      {!data && error === null && <LoadingBlock />}
      {data && (
        <ul className="grid gap-x-8 divide-navy-700/70 sm:grid-cols-2 lg:grid-cols-3">
          {PROVIDERS.map((provider) => {
            const live = data.filter((c) => c.provider === provider.key && c.status !== 'disconnected')
            const worst =
              live.find((c) => c.status === 'reauth_required') ??
              live.find((c) => c.status === 'error') ??
              live[0]
            const status = worst ? CONNECTION_STATUS[worst.status] : null
            return (
              <li key={provider.key} className="flex items-center justify-between gap-3 py-2.5 text-sm">
                <span>
                  <span className="text-slate-200">{provider.name}</span>
                  <span className="ml-2 text-xs text-slate-500">{provider.category}</span>
                </span>
                {status ? <Badge tone={status.tone}>{status.label}</Badge> : <Badge tone="neutral">Not connected</Badge>}
              </li>
            )
          })}
          {PLANNED.map((integration) => (
            <li key={integration.name} className="flex items-center justify-between gap-3 py-2.5 text-sm">
              <span>
                <span className="text-slate-200">{integration.name}</span>
                <span className="ml-2 text-xs text-slate-500">{integration.category}</span>
              </span>
              <Badge tone="neutral">Planned</Badge>
            </li>
          ))}
        </ul>
      )}
    </Panel>
  )
}
