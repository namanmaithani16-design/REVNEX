import { Cable, RefreshCw } from 'lucide-react'
import { useCallback, useState } from 'react'
import { Link } from 'react-router'

import { useToast } from '../../app/toastContext'
import { PageHeader } from '../../components/PageHeader'
import { ErrorState } from '../../components/crm/ListStates'
import { Alert } from '../../components/ui/Alert'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { EmptyState } from '../../components/ui/EmptyState'
import { Panel } from '../../components/ui/Panel'
import { LoadingBlock } from '../../components/ui/Spinner'
import { useApiQuery } from '../../hooks/useApiQuery'
import { useAuth } from '../../hooks/useAuth'
import { redirectTo } from '../../lib/browser'
import { CONNECTION_STATUS, OBJECT_LABEL, PROVIDER_STYLE } from '../../lib/integrationLabels'
import { formatDateTime } from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import {
  listConnections,
  listProviders,
  rememberPendingConnect,
  requestSync,
  startConnect,
} from '../../services/integrationService'
import type { IntegrationConnection, IntegrationProviderInfo } from '../../types/api'

export function ProviderTile({ provider }: { provider: string }) {
  const style = PROVIDER_STYLE[provider] ?? { initials: provider.slice(0, 2).toUpperCase(), className: 'bg-slate-500/15 text-slate-300 ring-slate-500/30' }
  return (
    <span
      aria-hidden="true"
      className={`inline-flex size-11 shrink-0 items-center justify-center rounded-xl text-sm font-bold ring-1 ring-inset ${style.className}`}
    >
      {style.initials}
    </span>
  )
}

function ProviderCard({
  provider,
  connections,
  onSynced,
}: {
  provider: IntegrationProviderInfo
  connections: IntegrationConnection[]
  onSynced: () => void
}) {
  const { can, activeOrganization } = useAuth()
  const { notify } = useToast()
  const [busy, setBusy] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const ready = provider.configured && provider.encryption_configured
  const active = connections.filter((c) => c.status !== 'disconnected')

  async function connect() {
    if (!activeOrganization) return
    setBusy('connect')
    setError(null)
    try {
      const url = await startConnect(provider.key)
      rememberPendingConnect({ provider: provider.key, organizationId: activeOrganization.organization_id })
      redirectTo(url) // a real page change to the provider's consent screen
    } catch (caught) {
      setError(getErrorMessage(caught))
      setBusy(null)
    }
  }

  async function syncNow(connection: IntegrationConnection) {
    setBusy(connection.id)
    setError(null)
    try {
      const result = await requestSync(connection.id, 'incremental')
      notify(
        result.jobs.length > 0
          ? `Sync queued for ${String(result.jobs.length)} object type(s).`
          : 'A sync is already queued or running.',
      )
      onSynced()
    } catch (caught) {
      setError(getErrorMessage(caught))
    } finally {
      setBusy(null)
    }
  }

  return (
    <Panel
      title={provider.display_name}
      action={
        ready ? (
          <Badge tone={active.length > 0 ? 'success' : 'neutral'}>
            {active.length > 0 ? `${String(active.length)} connected` : 'Not connected'}
          </Badge>
        ) : (
          <Badge tone="warning">Setup required</Badge>
        )
      }
    >
      <div className="flex items-start gap-4">
        <ProviderTile provider={provider.key} />
        <div className="min-w-0 space-y-1">
          <p className="text-sm text-slate-300">{provider.description}</p>
          <p className="text-xs text-slate-500">
            Imports: {provider.objects.map((o) => `${o.external_name}${o.maps_to === 'staged' ? ' (kept as external records)' : ''}`).join(', ')}
          </p>
        </div>
      </div>

      {error && (
        <div className="mt-4">
          <Alert tone="error">{error}</Alert>
        </div>
      )}

      {!ready && (
        <div className="mt-4">
          <Alert tone="info">
            {provider.configured
              ? 'Credential encryption is not configured on this server, so connections cannot be stored safely.'
              : `${provider.display_name} is not configured on this server yet (an administrator must add OAuth app credentials).`}{' '}
            See docs/integrations.md.
          </Alert>
        </div>
      )}

      {active.length > 0 && (
        <ul className="mt-5 divide-y divide-navy-700/60 border-t border-navy-700/60">
          {active.map((connection) => {
            const status = CONNECTION_STATUS[connection.status]
            return (
              <li key={connection.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
                <div className="min-w-0">
                  <Link
                    to={`/integrations/${connection.id}`}
                    className="font-medium text-white hover:text-blue-300"
                  >
                    {connection.connection_name}
                  </Link>
                  <p className="text-xs text-slate-400">
                    {connection.external_account_name ?? connection.external_account_id} ·{' '}
                    {connection.last_synced_at
                      ? `Last sync ${formatDateTime(connection.last_synced_at)}`
                      : 'Never synced'}{' '}
                    · {String(connection.records_synced)} records
                  </p>
                  {connection.last_error_message && connection.status !== 'connected' && (
                    <p className="mt-1 text-xs text-amber-300">{connection.last_error_message}</p>
                  )}
                </div>
                <div className="flex items-center gap-2">
                  <Badge tone={status.tone}>{status.label}</Badge>
                  {can('integrations:sync') && connection.status !== 'reauth_required' && (
                    <Button
                      variant="secondary"
                      loading={busy === connection.id}
                      onClick={() => void syncNow(connection)}
                    >
                      <RefreshCw aria-hidden="true" className="size-4" /> Sync now
                    </Button>
                  )}
                </div>
              </li>
            )
          })}
        </ul>
      )}

      {can('integrations:manage') && ready && (
        <div className="mt-5 flex justify-end">
          <Button loading={busy === 'connect'} onClick={() => void connect()}>
            {active.length > 0 ? 'Connect another account' : `Connect ${provider.display_name}`}
          </Button>
        </div>
      )}
    </Panel>
  )
}

export function IntegrationsPage() {
  const providersQuery = useApiQuery(useCallback((signal: AbortSignal) => listProviders(signal), []))
  const connectionsQuery = useApiQuery(useCallback((signal: AbortSignal) => listConnections(signal), []))
  const providers = providersQuery.data
  const connections = connectionsQuery.data
  const error = providersQuery.error ?? connectionsQuery.error
  const disconnected = connections?.filter((c) => c.status === 'disconnected') ?? []

  return (
    <>
      <PageHeader
        title="Data & Integrations"
        description="Connect your CRM. REVNEX imports companies, contacts and leads in the background and never overwrites edits made here."
      />
      {error !== null && <ErrorState error={error} onRetry={() => { providersQuery.reload(); connectionsQuery.reload() }} />}
      {error === null && (!providers || !connections) && <LoadingBlock label="Loading integrations…" />}
      {providers && connections && (
        <div className="space-y-6">
          {providers.length === 0 ? (
            <EmptyState icon={Cable} title="No connectors available" description="This server has no integration providers." />
          ) : (
            <div className="grid gap-6 lg:grid-cols-2">
              {providers.map((provider) => (
                <ProviderCard
                  key={provider.key}
                  provider={provider}
                  connections={connections.filter((c) => c.provider === provider.key)}
                  onSynced={connectionsQuery.reload}
                />
              ))}
            </div>
          )}
          {disconnected.length > 0 && (
            <Panel title="Disconnected">
              <ul className="divide-y divide-navy-700/60">
                {disconnected.map((connection) => (
                  <li key={connection.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-sm">
                    <Link to={`/integrations/${connection.id}`} className="text-slate-200 hover:text-blue-300">
                      {connection.connection_name}
                    </Link>
                    <span className="text-xs text-slate-500">
                      {connection.provider_name} · disconnected {formatDateTime(connection.disconnected_at)} ·{' '}
                      imported data kept
                    </span>
                  </li>
                ))}
              </ul>
            </Panel>
          )}
          <p className="text-xs text-slate-500">
            Gmail, billing, support and product-analytics connectors are planned for a later sprint. Supported
            objects: {Object.values(OBJECT_LABEL).join(', ')}.
          </p>
        </div>
      )}
    </>
  )
}
