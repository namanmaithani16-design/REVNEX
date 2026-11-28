/**
 * Integrations API. Scoped to the selected organization (X-Organization-ID is
 * added by the API client). No call here ever receives an OAuth token: the
 * provider credentials are exchanged and stored on the server only.
 */
import type {
  ConnectionTestResult,
  ExternalRecordItem,
  IntegrationConnection,
  IntegrationEventItem,
  IntegrationObjectStatus,
  IntegrationObjectType,
  IntegrationProviderInfo,
  Opportunity,
  Page,
  SyncJob,
  SyncRequestResult,
  SyncType,
  WebhookEndpointCreated,
} from '../types/api'
import { apiClient, requestOptions } from './apiClient'

export async function listProviders(signal?: AbortSignal): Promise<IntegrationProviderInfo[]> {
  const { data } = await apiClient.get<IntegrationProviderInfo[]>('/integrations/providers', requestOptions(signal))
  return data
}

export async function listConnections(signal?: AbortSignal): Promise<IntegrationConnection[]> {
  const { data } = await apiClient.get<IntegrationConnection[]>('/integrations', requestOptions(signal))
  return data
}

export async function getConnection(id: string, signal?: AbortSignal): Promise<IntegrationConnection> {
  const { data } = await apiClient.get<IntegrationConnection>(
    `/integrations/${encodeURIComponent(id)}`,
    requestOptions(signal),
  )
  return data
}

/** Step 1 of OAuth: the server returns the provider's consent page URL. */
export async function startConnect(provider: string, connectionName?: string): Promise<string> {
  const { data } = await apiClient.post<{ authorization_url: string }>(
    `/integrations/${encodeURIComponent(provider)}/connect`,
    connectionName ? { connection_name: connectionName } : {},
  )
  return data.authorization_url
}

/** Step 2 of OAuth: hand the provider's code + state back to the server. */
export async function completeConnect(
  provider: string,
  code: string,
  state: string,
): Promise<IntegrationConnection> {
  const { data } = await apiClient.post<IntegrationConnection>(
    `/integrations/${encodeURIComponent(provider)}/callback`,
    { code, state },
  )
  return data
}

export async function updateConnection(
  id: string,
  changes: { connection_name?: string; sync_interval_minutes?: number | null },
): Promise<IntegrationConnection> {
  const { data } = await apiClient.patch<IntegrationConnection>(`/integrations/${encodeURIComponent(id)}`, changes)
  return data
}

export async function disconnect(id: string): Promise<void> {
  await apiClient.delete(`/integrations/${encodeURIComponent(id)}`)
}

/**
 * Create (or rotate) the Salesforce change-notification URL. The URL contains
 * a secret and is returned only this once: callers show it, never store it.
 */
export async function createWebhookEndpoint(id: string): Promise<WebhookEndpointCreated> {
  const { data } = await apiClient.post<WebhookEndpointCreated>(
    `/integrations/${encodeURIComponent(id)}/webhook-endpoint`,
  )
  return data
}

export async function disableWebhookEndpoint(id: string): Promise<void> {
  await apiClient.delete(`/integrations/${encodeURIComponent(id)}/webhook-endpoint`)
}

export async function testConnection(id: string): Promise<ConnectionTestResult> {
  const { data } = await apiClient.post<ConnectionTestResult>(`/integrations/${encodeURIComponent(id)}/test`)
  return data
}

export async function requestSync(
  id: string,
  syncType: SyncType,
  objectTypes?: IntegrationObjectType[],
): Promise<SyncRequestResult> {
  const { data } = await apiClient.post<SyncRequestResult>(`/integrations/${encodeURIComponent(id)}/sync`, {
    sync_type: syncType,
    ...(objectTypes ? { object_types: objectTypes } : {}),
  })
  return data
}

export async function listSyncJobs(id: string, page: number, signal?: AbortSignal): Promise<Page<SyncJob>> {
  const { data } = await apiClient.get<Page<SyncJob>>(
    `/integrations/${encodeURIComponent(id)}/sync-jobs`,
    requestOptions(signal, { page, page_size: 10 }),
  )
  return data
}

export async function cancelSyncJob(id: string, jobId: string): Promise<SyncJob> {
  const { data } = await apiClient.post<SyncJob>(
    `/integrations/${encodeURIComponent(id)}/sync-jobs/${encodeURIComponent(jobId)}/cancel`,
  )
  return data
}

export async function listIntegrationEvents(id: string, signal?: AbortSignal): Promise<Page<IntegrationEventItem>> {
  const { data } = await apiClient.get<Page<IntegrationEventItem>>(
    `/integrations/${encodeURIComponent(id)}/events`,
    requestOptions(signal, { page_size: 15 }),
  )
  return data
}

export async function listObjectStatus(id: string, signal?: AbortSignal): Promise<IntegrationObjectStatus[]> {
  const { data } = await apiClient.get<IntegrationObjectStatus[]>(
    `/integrations/${encodeURIComponent(id)}/objects`,
    requestOptions(signal),
  )
  return data
}

/** Opportunities this connection imported (Sprint 4A-2), most recently changed first. */
export async function listConnectionOpportunities(id: string, signal?: AbortSignal): Promise<Page<Opportunity>> {
  const { data } = await apiClient.get<Page<Opportunity>>(
    '/opportunities',
    requestOptions(signal, { integration_connection_id: id, page_size: 10, sort: '-updated_at' }),
  )
  return data
}

export async function listExternalRecords(
  id: string,
  objectType: IntegrationObjectType,
  signal?: AbortSignal,
): Promise<Page<ExternalRecordItem>> {
  const { data } = await apiClient.get<Page<ExternalRecordItem>>(
    `/integrations/${encodeURIComponent(id)}/external-records`,
    requestOptions(signal, { object_type: objectType, page_size: 10 }),
  )
  return data
}

// --- remembering an OAuth flow across the provider redirect ----------------------

const PENDING_KEY = 'revnex.pendingIntegration'

export interface PendingConnect {
  provider: string
  organizationId: string
}

/** Only which provider/organization a flow started in: no secret is stored. */
export function rememberPendingConnect(pending: PendingConnect): void {
  try {
    window.sessionStorage.setItem(PENDING_KEY, JSON.stringify(pending))
  } catch {
    // Storage unavailable (private mode): the callback falls back to the URL path.
  }
}

export function clearPendingConnect(): void {
  try {
    window.sessionStorage.removeItem(PENDING_KEY)
  } catch {
    // ignore
  }
}

export function peekPendingConnect(): PendingConnect | null {
  try {
    const raw = window.sessionStorage.getItem(PENDING_KEY)
    if (!raw) return null
    const parsed = JSON.parse(raw) as Partial<PendingConnect>
    return typeof parsed.provider === 'string' && typeof parsed.organizationId === 'string'
      ? { provider: parsed.provider, organizationId: parsed.organizationId }
      : null
  } catch {
    return null
  }
}
