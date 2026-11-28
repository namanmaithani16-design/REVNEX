import { History, PlugZap, RefreshCw, Unplug } from 'lucide-react'
import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { useToast } from '../../app/toastContext'
import { PageHeader } from '../../components/PageHeader'
import { DetailList, ErrorState, TableCard, Td, Th } from '../../components/crm/ListStates'
import { Alert } from '../../components/ui/Alert'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { EmptyState } from '../../components/ui/EmptyState'
import { SelectField } from '../../components/ui/Field'
import { Pagination } from '../../components/ui/Pagination'
import { Panel } from '../../components/ui/Panel'
import { LoadingBlock } from '../../components/ui/Spinner'
import { type ApiQuery, useApiQuery } from '../../hooks/useApiQuery'
import { useAuth } from '../../hooks/useAuth'
import {
  CONNECTION_STATUS,
  isActiveJob,
  OBJECT_LABEL,
  SYNC_INTERVALS,
  SYNC_STATUS,
} from '../../lib/integrationLabels'
import { formatDateTime, formatMoney } from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import {
  cancelSyncJob,
  disconnect,
  getConnection,
  listConnectionOpportunities,
  listIntegrationEvents,
  listObjectStatus,
  listSyncJobs,
  requestSync,
  testConnection,
  updateConnection,
} from '../../services/integrationService'
import type { IntegrationConnection, Opportunity, Page, SyncJob, SyncType } from '../../types/api'
import { ChangeNotificationsPanel } from './ChangeNotificationsPanel'
import { ProviderTile } from './IntegrationsPage'

const POLL_MS = 3000

function SyncHistory({
  connectionId,
  query,
  page,
  onPage,
  canSync,
  onChanged,
}: {
  connectionId: string
  query: ApiQuery<Page<SyncJob>>
  page: number
  onPage: (page: number) => void
  canSync: boolean
  onChanged: () => void
}) {
  const { notify } = useToast()
  const { data, error, reload } = query

  async function cancel(job: SyncJob) {
    try {
      await cancelSyncJob(connectionId, job.id)
      notify('Sync cancelled.')
      onChanged()
    } catch (caught) {
      notify(getErrorMessage(caught), 'error')
    }
  }

  if (error !== null) return <ErrorState error={error} onRetry={reload} />
  if (!data) return <LoadingBlock label="Loading sync history…" />
  if (data.total === 0) {
    return <EmptyState icon={History} title="No syncs yet" description="Run a sync to import records from this account." />
  }
  return (
    <TableCard>
      <div className="overflow-x-auto">
        <table aria-label="Sync history" className="w-full min-w-[56rem] text-left text-sm">
          <thead>
            <tr>
              <Th>Job</Th>
              <Th>Object</Th>
              <Th>Type</Th>
              <Th>Started</Th>
              <Th>Completed</Th>
              <Th>Status</Th>
              <Th>Fetched</Th>
              <Th>Created</Th>
              <Th>Updated</Th>
              <Th>Failed</Th>
              <Th>{' '}</Th>
            </tr>
          </thead>
          <tbody>
            {data.items.map((job) => {
              const status = SYNC_STATUS[job.status]
              return (
                <tr key={job.id} className="border-t border-navy-700/60 align-top">
                  <Td className="font-mono text-xs text-slate-400">{job.id.slice(0, 8)}</Td>
                  <Td>{OBJECT_LABEL[job.object_type]}</Td>
                  <Td>
                    <span className="capitalize">{job.sync_type}</span>
                    <span className="block text-xs text-slate-500 capitalize">{job.trigger}</span>
                  </Td>
                  <Td>{formatDateTime(job.started_at)}</Td>
                  <Td>{formatDateTime(job.completed_at)}</Td>
                  <Td>
                    <Badge tone={status.tone}>{status.label}</Badge>
                    {job.status === 'pending' && job.attempts > 0 && (
                      <span className="mt-1 block text-xs text-slate-500">
                        retry {String(job.attempts + 1)}/{String(job.max_attempts)} after {formatDateTime(job.run_after)}
                      </span>
                    )}
                    {(job.error_summary ?? job.error_code) && (
                      <span className="mt-1 block max-w-xs text-xs break-words text-slate-400">
                        {job.error_summary ?? job.error_code}
                      </span>
                    )}
                  </Td>
                  <Td>{job.records_fetched}</Td>
                  <Td>{job.records_created}</Td>
                  <Td>
                    {job.records_updated}
                    {job.conflicts > 0 && (
                      <span className="block text-xs text-amber-300" title="Fields edited in REVNEX were kept">
                        {String(job.conflicts)} kept
                      </span>
                    )}
                  </Td>
                  <Td>{job.records_failed + job.records_skipped}</Td>
                  <Td>
                    {canSync && isActiveJob(job.status) && !job.cancel_requested && (
                      <Button variant="ghost" onClick={() => void cancel(job)}>
                        Cancel
                      </Button>
                    )}
                  </Td>
                </tr>
              )
            })}
          </tbody>
        </table>
      </div>
      <Pagination page={page} pageSize={10} total={data.total} onPageChange={onPage} />
    </TableCard>
  )
}

const OUTCOME_LABEL: Record<Opportunity['status'], string> = { open: 'Open', won: 'Won', lost: 'Lost' }

/** An amount is only formatted as money when its currency is known; otherwise
 * it is shown as-is with "currency unknown" (never assumed). */
function opportunityAmount(opportunity: Opportunity): string {
  if (opportunity.amount === null) return ''
  return opportunity.currency
    ? formatMoney(opportunity.amount, opportunity.currency)
    : `${opportunity.amount} (currency unknown)`
}

function ConnectionOpportunities({ query }: { query: ApiQuery<Page<Opportunity>> }) {
  const { data, error } = query
  if (error !== null) return <ErrorState error={error} />
  if (!data) return <LoadingBlock />
  if (data.total === 0) return <p className="text-sm text-slate-500">No deals imported yet.</p>
  return (
    <ul className="divide-y divide-navy-700/60 text-sm">
      {data.items.map((opportunity) => (
        <li key={opportunity.id} className="flex flex-wrap items-center justify-between gap-2 py-2">
          <span className="text-slate-200">{opportunity.name}</span>
          <span className="text-xs text-slate-400">
            {[
              OUTCOME_LABEL[opportunity.status],
              opportunity.stage,
              opportunityAmount(opportunity),
              opportunity.status === 'open'
                ? opportunity.expected_close_date
                : opportunity.actual_close_date,
            ]
              .filter(Boolean)
              .join(' · ')}
          </span>
        </li>
      ))}
      {data.total > data.items.length && (
        <li className="py-2 text-xs text-slate-500">and {String(data.total - data.items.length)} more</li>
      )}
    </ul>
  )
}

export function IntegrationDetailPage() {
  const { connectionId = '' } = useParams()
  const navigate = useNavigate()
  const { notify } = useToast()
  const { can } = useAuth()
  const [page, setPage] = useState(1)
  const [busy, setBusy] = useState<string | null>(null)
  const [message, setMessage] = useState<{ tone: 'success' | 'error'; text: string } | null>(null)
  const [confirming, setConfirming] = useState(false)

  const connectionQuery = useApiQuery(
    useCallback((signal: AbortSignal) => getConnection(connectionId, signal), [connectionId]),
  )
  const objectsQuery = useApiQuery(
    useCallback((signal: AbortSignal) => listObjectStatus(connectionId, signal), [connectionId]),
  )
  const eventsQuery = useApiQuery(
    useCallback((signal: AbortSignal) => listIntegrationEvents(connectionId, signal), [connectionId]),
  )
  const jobsQuery = useApiQuery(
    useCallback((signal: AbortSignal) => listSyncJobs(connectionId, page, signal), [connectionId, page]),
  )
  const dealsQuery = useApiQuery(
    useCallback((signal: AbortSignal) => listConnectionOpportunities(connectionId, signal), [connectionId]),
  )
  const connection = connectionQuery.data
  const { reload: reloadConnection } = connectionQuery
  const { reload: reloadObjects } = objectsQuery
  const { reload: reloadEvents } = eventsQuery
  const { reload: reloadJobs } = jobsQuery
  const { reload: reloadDeals } = dealsQuery
  const refresh = useCallback(() => {
    reloadConnection()
    reloadObjects()
    reloadEvents()
    reloadJobs()
    reloadDeals()
  }, [reloadConnection, reloadObjects, reloadEvents, reloadJobs, reloadDeals])

  // While a sync is queued or running, poll for progress.
  const hasActiveJobs = (connection?.active_jobs ?? 0) > 0
  const polledAt = connectionQuery.isLoading
  useEffect(() => {
    if (!hasActiveJobs || polledAt) return
    const timer = window.setTimeout(refresh, POLL_MS)
    return () => {
      window.clearTimeout(timer)
    }
  }, [hasActiveJobs, polledAt, refresh])

  async function run(label: string, action: () => Promise<string>) {
    setBusy(label)
    setMessage(null)
    try {
      const text = await action()
      setMessage({ tone: 'success', text })
      refresh()
    } catch (caught) {
      setMessage({ tone: 'error', text: getErrorMessage(caught) })
    } finally {
      setBusy(null)
    }
  }

  const sync = (syncType: SyncType) =>
    run(syncType, async () => {
      const result = await requestSync(connectionId, syncType)
      const queued = result.jobs.map((j) => OBJECT_LABEL[j.object_type]).join(', ')
      return result.jobs.length > 0
        ? `${syncType === 'full' ? 'Full' : 'Incremental'} sync queued: ${queued}. It runs in the background.`
        : 'A sync for these objects is already queued or running.'
    })

  async function confirmDisconnect() {
    setBusy('disconnect')
    try {
      await disconnect(connectionId)
      notify('Integration disconnected. Imported records were kept.')
      setConfirming(false)
      void navigate('/integrations')
    } catch (caught) {
      setMessage({ tone: 'error', text: getErrorMessage(caught) })
      setConfirming(false)
    } finally {
      setBusy(null)
    }
  }

  if (connectionQuery.error !== null) return <ErrorState error={connectionQuery.error} />
  if (!connection) return <LoadingBlock />
  const status = CONNECTION_STATUS[connection.status]
  const live = connection.status !== 'disconnected'
  const canSync = can('integrations:sync') && live && connection.status !== 'reauth_required'

  return (
    <>
      <PageHeader
        title={connection.connection_name}
        description={`${connection.provider_name} · ${connection.external_account_name ?? connection.external_account_id}`}
        actions={
          <div className="flex flex-wrap gap-2">
            {canSync && (
              <>
                <Button loading={busy === 'incremental'} onClick={() => void sync('incremental')}>
                  <RefreshCw aria-hidden="true" className="size-4" /> Sync changes
                </Button>
                <Button variant="secondary" loading={busy === 'full'} onClick={() => void sync('full')}>
                  Full sync
                </Button>
              </>
            )}
            {can('integrations:sync') && live && (
              <Button
                variant="secondary"
                loading={busy === 'test'}
                onClick={() =>
                  void run('test', async () => {
                    const result = await testConnection(connectionId)
                    if (!result.ok) throw new Error(result.message)
                    return result.message
                  })
                }
              >
                <PlugZap aria-hidden="true" className="size-4" /> Test
              </Button>
            )}
            {can('integrations:manage') && live && (
              <Button
                variant="danger"
                onClick={() => {
                  setConfirming(true)
                }}
              >
                <Unplug aria-hidden="true" className="size-4" /> Disconnect
              </Button>
            )}
          </div>
        }
      />

      {message && (
        <div className="mb-6">
          <Alert tone={message.tone}>{message.text}</Alert>
        </div>
      )}
      {connection.status === 'reauth_required' && (
        <div className="mb-6">
          <Alert tone="error">
            {connection.provider_name} no longer accepts REVNEX's access (it was revoked or expired).{' '}
            {can('integrations:manage') ? (
              <Link to="/integrations" className="underline">
                Reconnect the same account
              </Link>
            ) : (
              'Ask an admin to reconnect it'
            )}
            ; existing links are kept.
          </Alert>
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-3">
        <Panel title="Connection" className="lg:col-span-1">
          <div className="mb-4 flex items-center gap-3">
            <ProviderTile provider={connection.provider} />
            <Badge tone={status.tone}>{status.label}</Badge>
          </div>
          <DetailList
            items={[
              { label: 'Account', value: connection.external_account_name ?? connection.external_account_id },
              { label: 'Account ID', value: connection.external_account_id },
              { label: 'Connected', value: formatDateTime(connection.connected_at) },
              { label: 'Last sync', value: formatDateTime(connection.last_synced_at) },
              { label: 'Records linked', value: String(connection.records_synced) },
              {
                label: 'Last error',
                value: connection.last_error_code
                  ? `${connection.last_error_message ?? connection.last_error_code} (${formatDateTime(connection.last_error_at)})`
                  : null,
              },
            ]}
          />
          {can('integrations:manage') && live && (
            <div className="mt-5">
              <SelectField
                label="Automatic sync"
                value={connection.sync_interval_minutes === null ? '' : String(connection.sync_interval_minutes)}
                options={SYNC_INTERVALS}
                hint="Scheduled syncs import changes in the background."
                disabled={busy === 'interval'}
                onChange={(value) =>
                  void run('interval', async () => {
                    const updated: IntegrationConnection = await updateConnection(connectionId, {
                      sync_interval_minutes: value === '' ? null : Number(value),
                    })
                    return updated.sync_interval_minutes === null
                      ? 'Automatic sync turned off.'
                      : 'Automatic sync schedule saved.'
                  })
                }
              />
            </div>
          )}
        </Panel>

        <Panel title="Objects" className="lg:col-span-2">
          {objectsQuery.error !== null && <ErrorState error={objectsQuery.error} />}
          {!objectsQuery.data && objectsQuery.error === null && <LoadingBlock />}
          {objectsQuery.data && (
            <div className="overflow-x-auto">
              <table aria-label="Objects" className="w-full min-w-[32rem] text-left text-sm">
                <thead>
                  <tr>
                    <Th>{connection.provider_name} object</Th>
                    <Th>Imported as</Th>
                    <Th>Records linked</Th>
                    <Th>Last successful sync</Th>
                  </tr>
                </thead>
                <tbody>
                  {objectsQuery.data.map((object) => (
                    <tr key={object.object_type} className="border-t border-navy-700/60">
                      <Td>{object.external_name}</Td>
                      <Td>{object.maps_to === 'opportunity' ? 'Opportunities' : OBJECT_LABEL[object.object_type]}</Td>
                      <Td>{object.records_linked}</Td>
                      <Td>{formatDateTime(object.last_successful_sync_at)}</Td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </Panel>
      </div>

      {connection.supports_webhook_endpoint && (
        <div className="mt-6">
          <ChangeNotificationsPanel
            connection={connection}
            canManage={can('integrations:manage')}
            onChanged={refresh}
          />
        </div>
      )}

      <section className="mt-8 space-y-3">
        <h2 className="text-lg font-semibold text-white">Sync history</h2>
        <SyncHistory
          connectionId={connectionId}
          query={jobsQuery}
          page={page}
          onPage={setPage}
          canSync={can('integrations:sync')}
          onChanged={refresh}
        />
      </section>

      <div className="mt-8 grid gap-6 lg:grid-cols-2">
        <Panel title="Opportunities from this connection">
          <ConnectionOpportunities query={dealsQuery} />
        </Panel>
        <Panel title="Activity">
          {eventsQuery.error !== null && <ErrorState error={eventsQuery.error} />}
          {!eventsQuery.data && eventsQuery.error === null && <LoadingBlock />}
          {eventsQuery.data?.items.length === 0 && (
            <p className="text-sm text-slate-500">No activity yet.</p>
          )}
          {eventsQuery.data && eventsQuery.data.items.length > 0 && (
            <ul className="divide-y divide-navy-700/60 text-sm">
              {eventsQuery.data.items.map((event) => (
                <li key={event.id} className="flex items-start justify-between gap-3 py-2">
                  <span className={event.level === 'error' ? 'text-rose-300' : event.level === 'warning' ? 'text-amber-300' : 'text-slate-200'}>
                    {event.message}
                  </span>
                  <span className="shrink-0 text-xs text-slate-500">{formatDateTime(event.created_at)}</span>
                </li>
              ))}
            </ul>
          )}
        </Panel>
      </div>

      <ConfirmDialog
        open={confirming}
        title={`Disconnect ${connection.provider_name}?`}
        confirmLabel="Disconnect"
        busy={busy === 'disconnect'}
        onConfirm={() => void confirmDisconnect()}
        onCancel={() => {
          setConfirming(false)
        }}
      >
        REVNEX will revoke its access at {connection.provider_name}, delete the stored credentials and stop
        syncing. Records already imported stay in REVNEX, and reconnecting the same account later will not
        duplicate them.
      </ConfirmDialog>
    </>
  )
}
