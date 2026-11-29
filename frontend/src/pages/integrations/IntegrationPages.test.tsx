import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AxiosError, AxiosHeaders } from 'axios'
import { MemoryRouter, Route, Routes } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AuthContext } from '../../app/authContext'
import * as browser from '../../lib/browser'
import * as service from '../../services/integrationService'
import { makeAuth, membership, renderWithAuth } from '../../test/renderWithAuth'
import type { IntegrationConnection, IntegrationProviderInfo, SyncJob } from '../../types/api'
import { IntegrationDetailPage } from './IntegrationDetailPage'
import { IntegrationsPage } from './IntegrationsPage'
import { OAuthCallbackPage } from './OAuthCallbackPage'

vi.mock('../../services/integrationService', async (importOriginal) => {
  const actual = await importOriginal<typeof service>()
  return {
    ...actual,
    listProviders: vi.fn(),
    listConnections: vi.fn(),
    getConnection: vi.fn(),
    startConnect: vi.fn(),
    completeConnect: vi.fn(),
    requestSync: vi.fn(),
    listSyncJobs: vi.fn(),
    listObjectStatus: vi.fn(),
    listIntegrationEvents: vi.fn(),
    listConnectionOpportunities: vi.fn(),
    disconnect: vi.fn(),
    testConnection: vi.fn(),
    cancelSyncJob: vi.fn(),
    updateConnection: vi.fn(),
    createWebhookEndpoint: vi.fn(),
    disableWebhookEndpoint: vi.fn(),
  }
})
vi.mock('../../lib/browser', () => ({ redirectTo: vi.fn() }))

const OWNER_PERMISSIONS = ['integrations:read', 'integrations:sync', 'integrations:manage']

const HUBSPOT: IntegrationProviderInfo = {
  key: 'hubspot',
  display_name: 'HubSpot',
  description: 'Import companies, contacts and deals from HubSpot CRM.',
  configured: true,
  encryption_configured: true,
  supports_webhooks: true,
  objects: [
    { object_type: 'company', external_name: 'Companies', maps_to: 'company', description: '' },
    { object_type: 'deal', external_name: 'Deals', maps_to: 'staged', description: '' },
  ],
}
const SALESFORCE: IntegrationProviderInfo = {
  ...HUBSPOT,
  key: 'salesforce',
  display_name: 'Salesforce',
  description: 'Import accounts.',
  configured: false,
  supports_webhooks: false,
}

function job(overrides: Partial<SyncJob> = {}): SyncJob {
  return {
    id: 'job-1-abcdef',
    integration_connection_id: 'conn-1',
    object_type: 'company',
    sync_type: 'full',
    trigger: 'manual',
    status: 'completed',
    attempts: 1,
    max_attempts: 5,
    run_after: '2026-11-28T10:00:00Z',
    created_at: '2026-11-28T10:00:00Z',
    started_at: '2026-11-28T10:00:01Z',
    completed_at: '2026-11-28T10:00:05Z',
    records_fetched: 12,
    records_created: 10,
    records_updated: 2,
    records_unchanged: 0,
    records_skipped: 0,
    records_failed: 0,
    conflicts: 1,
    error_code: null,
    error_summary: null,
    cancel_requested: false,
    ...overrides,
  }
}

function connection(overrides: Partial<IntegrationConnection> = {}): IntegrationConnection {
  return {
    id: 'conn-1',
    provider: 'hubspot',
    provider_name: 'HubSpot',
    connection_name: 'Main HubSpot',
    external_account_id: '12345',
    external_account_name: 'acme.hubspot.com',
    status: 'connected',
    connected_by_user_id: 'user-1',
    connected_at: '2026-11-28T09:00:00Z',
    disconnected_at: null,
    last_synced_at: '2026-11-28T10:00:05Z',
    last_error_at: null,
    last_error_code: null,
    last_error_message: null,
    sync_interval_minutes: null,
    created_at: '2026-11-28T09:00:00Z',
    updated_at: '2026-11-28T10:00:05Z',
    details: {},
    records_synced: 12,
    active_jobs: 0,
    latest_job: job(),
    supports_webhook_endpoint: false,
    webhook_endpoint_configured: false,
    webhook_endpoint_created_at: null,
    ...overrides,
  }
}

function auth(permissions = OWNER_PERMISSIONS) {
  return makeAuth({ memberships: [membership({ permissions })] })
}

beforeEach(() => {
  window.sessionStorage.clear()
})

afterEach(() => {
  vi.clearAllMocks()
})

describe('IntegrationsPage', () => {
  it('lists providers, real connections and an honest setup-required state', async () => {
    vi.mocked(service.listProviders).mockResolvedValue([HUBSPOT, SALESFORCE])
    vi.mocked(service.listConnections).mockResolvedValue([connection()])
    renderWithAuth(<IntegrationsPage />, { auth: auth(), path: '/integrations' })

    expect(await screen.findByRole('link', { name: 'Main HubSpot' })).toHaveAttribute('href', '/integrations/conn-1')
    expect(screen.getByText('Connected')).toBeInTheDocument()
    expect(screen.getByText('Setup required')).toBeInTheDocument()
    expect(screen.getByText(/Salesforce is not configured on this server yet/)).toBeInTheDocument()
    // No connect button for an unconfigured provider.
    expect(screen.queryByRole('button', { name: 'Connect Salesforce' })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Connect another account' })).toBeInTheDocument()
  })

  it('starts OAuth on the server and only then leaves for the provider', async () => {
    const user = userEvent.setup()
    vi.mocked(service.listProviders).mockResolvedValue([HUBSPOT])
    vi.mocked(service.listConnections).mockResolvedValue([])
    vi.mocked(service.startConnect).mockResolvedValue('https://app.hubspot.com/oauth/authorize?state=abc')
    renderWithAuth(<IntegrationsPage />, { auth: auth(), path: '/integrations' })

    await user.click(await screen.findByRole('button', { name: 'Connect HubSpot' }))
    await waitFor(() => {
      expect(browser.redirectTo).toHaveBeenCalledWith('https://app.hubspot.com/oauth/authorize?state=abc')
    })
    expect(service.startConnect).toHaveBeenCalledWith('hubspot')
    expect(service.peekPendingConnect()).toEqual({ provider: 'hubspot', organizationId: 'org-1' })
    expect(JSON.stringify(window.sessionStorage)).not.toContain('state=abc')
  })

  it('shows the server error and does not redirect when connecting fails', async () => {
    const user = userEvent.setup()
    vi.mocked(service.listProviders).mockResolvedValue([HUBSPOT])
    vi.mocked(service.listConnections).mockResolvedValue([])
    vi.mocked(service.startConnect).mockRejectedValue(
      new AxiosError('x', 'ERR_BAD_RESPONSE', undefined, undefined, {
        data: { error: { code: 'integration_not_configured', message: 'HubSpot is not configured.' } },
        status: 503,
        statusText: '',
        headers: {},
        config: { headers: new AxiosHeaders() },
      }),
    )
    renderWithAuth(<IntegrationsPage />, { auth: auth(), path: '/integrations' })
    await user.click(await screen.findByRole('button', { name: 'Connect HubSpot' }))
    expect(await screen.findByText('HubSpot is not configured.')).toBeInTheDocument()
    expect(browser.redirectTo).not.toHaveBeenCalled()
  })

  it('members can view but not connect or sync', async () => {
    vi.mocked(service.listProviders).mockResolvedValue([HUBSPOT])
    vi.mocked(service.listConnections).mockResolvedValue([connection()])
    renderWithAuth(<IntegrationsPage />, { auth: auth(['integrations:read']), path: '/integrations' })
    expect(await screen.findByText('Main HubSpot')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /sync now/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /connect/i })).not.toBeInTheDocument()
  })

  it('queues a sync from the card', async () => {
    const user = userEvent.setup()
    vi.mocked(service.listProviders).mockResolvedValue([HUBSPOT])
    vi.mocked(service.listConnections).mockResolvedValue([connection()])
    vi.mocked(service.requestSync).mockResolvedValue({ jobs: [job({ status: 'pending' })], already_queued: [] })
    renderWithAuth(<IntegrationsPage />, { auth: auth(), path: '/integrations' })
    await user.click(await screen.findByRole('button', { name: /sync now/i }))
    expect(service.requestSync).toHaveBeenCalledWith('conn-1', 'incremental')
  })
})

function renderCallback(search: string, authValue = auth()) {
  return render(
    <AuthContext value={authValue}>
      <MemoryRouter initialEntries={[`/integrations/oauth/callback${search}`]}>
        <Routes>
          <Route path="/integrations/oauth/callback" element={<OAuthCallbackPage />} />
          <Route path="/integrations/:connectionId" element={<p>Detail page</p>} />
          <Route path="/integrations" element={<p>Integrations list</p>} />
        </Routes>
      </MemoryRouter>
    </AuthContext>,
  )
}

describe('OAuthCallbackPage', () => {
  it('hands code and state to the server and opens the new connection', async () => {
    service.rememberPendingConnect({ provider: 'hubspot', organizationId: 'org-1' })
    vi.mocked(service.completeConnect).mockResolvedValue(connection())
    renderCallback('?code=abc&state=xyz')
    expect(await screen.findByText('Detail page')).toBeInTheDocument()
    expect(service.completeConnect).toHaveBeenCalledTimes(1)
    expect(service.completeConnect).toHaveBeenCalledWith('hubspot', 'abc', 'xyz')
    expect(service.peekPendingConnect()).toBeNull() // one use only
  })

  it('reports a provider-side refusal without calling the server', async () => {
    service.rememberPendingConnect({ provider: 'hubspot', organizationId: 'org-1' })
    renderCallback('?error=access_denied&state=xyz')
    expect(await screen.findByText(/cancelled or refused at the provider/)).toBeInTheDocument()
    expect(service.completeConnect).not.toHaveBeenCalled()
  })

  it('refuses links without a pending flow (e.g. replayed or opened elsewhere)', async () => {
    renderCallback('?code=abc&state=xyz')
    expect(await screen.findByText(/incomplete or was already used/)).toBeInTheDocument()
    expect(service.completeConnect).not.toHaveBeenCalled()
  })

  it('shows the server error when the state is rejected', async () => {
    service.rememberPendingConnect({ provider: 'hubspot', organizationId: 'org-1' })
    vi.mocked(service.completeConnect).mockRejectedValue(
      new AxiosError('x', 'ERR_BAD_REQUEST', undefined, undefined, {
        data: { error: { code: 'invalid_oauth_state', message: 'This connection attempt is invalid or has expired.' } },
        status: 400,
        statusText: '',
        headers: {},
        config: { headers: new AxiosHeaders() },
      }),
    )
    renderCallback('?code=abc&state=xyz')
    expect(await screen.findByText('This connection attempt is invalid or has expired.')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /back to data & integrations/i })).toBeInTheDocument()
  })
})

function renderDetail(permissions = OWNER_PERMISSIONS) {
  return renderWithAuth(<IntegrationDetailPage />, {
    auth: auth(permissions),
    path: '/integrations/conn-1',
    route: '/integrations/:connectionId',
    extraRoutes: <Route path="/integrations" element={<p>Integrations list</p>} />,
  })
}

describe('IntegrationDetailPage', () => {
  beforeEach(() => {
    vi.mocked(service.getConnection).mockResolvedValue(connection())
    vi.mocked(service.listObjectStatus).mockResolvedValue([
      { object_type: 'company', external_name: 'Companies', maps_to: 'company', description: '',
        records_linked: 10, cursor: null, last_successful_sync_at: '2026-11-28T10:00:05Z' },
    ])
    vi.mocked(service.listIntegrationEvents).mockResolvedValue({
      items: [{ id: 'e1', event_type: 'sync.completed', level: 'info', message: 'company sync completed',
        created_at: '2026-11-28T10:00:05Z', metadata: {} }],
      total: 1, page: 1, page_size: 15,
    })
    vi.mocked(service.listConnectionOpportunities).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 10 })
    vi.mocked(service.listSyncJobs).mockResolvedValue({
      items: [job(), job({ id: 'job-2-failed', status: 'failed', conflicts: 0, error_code: 'auth_revoked',
        error_summary: 'HubSpot rejected the authorization' })],
      total: 2, page: 1, page_size: 10,
    })
  })

  it('shows account details, objects, sync history and activity from the API', async () => {
    renderDetail()
    expect(await screen.findByRole('heading', { name: 'Main HubSpot' })).toBeInTheDocument()
    expect(await screen.findByRole('table', { name: 'Sync history' })).toBeInTheDocument()
    expect(screen.getByRole('table', { name: 'Objects' })).toBeInTheDocument()
    expect(screen.getByText('job-1-ab')).toBeInTheDocument()
    const history = screen.getByRole('table', { name: 'Sync history' })
    expect(within(history).getAllByText('Failed')).toHaveLength(2) // column header + the failed job's badge
    expect(screen.getByText('HubSpot rejected the authorization')).toBeInTheDocument()
    expect(screen.getByText('1 kept')).toBeInTheDocument() // REVNEX edits preserved
    expect(screen.getByText('company sync completed')).toBeInTheDocument()
    expect(screen.getByText('No deals imported yet.')).toBeInTheDocument()
  })

  it('queues incremental and full syncs', async () => {
    const user = userEvent.setup()
    vi.mocked(service.requestSync).mockResolvedValue({ jobs: [job({ status: 'pending' })], already_queued: [] })
    renderDetail()
    await user.click(await screen.findByRole('button', { name: /sync changes/i }))
    expect(service.requestSync).toHaveBeenLastCalledWith('conn-1', 'incremental')
    expect(await screen.findByText(/Incremental sync queued: Companies/)).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Full sync' }))
    expect(service.requestSync).toHaveBeenLastCalledWith('conn-1', 'full')
  })

  it('disconnects only after confirmation', async () => {
    const user = userEvent.setup()
    vi.mocked(service.disconnect).mockResolvedValue()
    renderDetail()
    await user.click(await screen.findByRole('button', { name: /disconnect/i }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText(/Records already imported stay in REVNEX/)).toBeInTheDocument()
    expect(service.disconnect).not.toHaveBeenCalled()
    await user.click(within(dialog).getByRole('button', { name: 'Disconnect' }))
    expect(service.disconnect).toHaveBeenCalledWith('conn-1')
    expect(await screen.findByText('Integrations list')).toBeInTheDocument()
  })

  it('members see history but no actions', async () => {
    renderDetail(['integrations:read'])
    expect(await screen.findByRole('heading', { name: 'Main HubSpot' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /sync changes/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /disconnect/i })).not.toBeInTheDocument()
  })

  it('tells the user when the provider access was revoked', async () => {
    vi.mocked(service.getConnection).mockResolvedValue(connection({ status: 'reauth_required' }))
    renderDetail()
    expect(await screen.findByText(/no longer accepts REVNEX's access/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /sync changes/i })).not.toBeInTheDocument()
  })

  it('lists the opportunities this connection imported, never guessing a currency', async () => {
    const base = {
      organization_id: 'org-1', company_id: null, contact_id: null, owner_user_id: null,
      pipeline: 'default', probability: null, expected_close_date: '2027-03-31',
      actual_close_date: null, description: null, source: 'hubspot' as const,
      integration_connection_id: 'conn-1', created_by_user_id: null,
      external_created_at: null, change_revision: 0,
      created_at: '2026-11-28T10:00:00Z', updated_at: '2026-11-28T10:00:00Z',
    }
    vi.mocked(service.listConnectionOpportunities).mockResolvedValue({
      items: [
        { ...base, id: 'o1', name: 'Acme renewal', stage: 'contractsent', status: 'open', amount: '12000.50', currency: 'USD' },
        { ...base, id: 'o2', name: 'Mystery deal', stage: null, status: 'won', amount: '999.99', currency: null,
          actual_close_date: '2026-10-01' },
      ],
      total: 2, page: 1, page_size: 10,
    })
    renderDetail()
    expect(await screen.findByText('Acme renewal')).toBeInTheDocument()
    expect(service.listConnectionOpportunities).toHaveBeenCalledWith('conn-1', expect.anything())
    expect(screen.getByText(/Open · contractsent · \$12,001 · 2027-03-31/)).toBeInTheDocument()
    expect(screen.getByText('Won · 999.99 (currency unknown) · 2026-10-01')).toBeInTheDocument()
  })

  it('has no change-notification panel for app-level webhooks (HubSpot)', async () => {
    renderDetail()
    expect(await screen.findByRole('heading', { name: 'Main HubSpot' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { name: 'Change notifications' })).not.toBeInTheDocument()
  })

  it('creates a Salesforce notification URL and shows it only once', async () => {
    const user = userEvent.setup()
    const salesforce = connection({
      provider: 'salesforce',
      provider_name: 'Salesforce',
      connection_name: 'Main Salesforce',
      supports_webhook_endpoint: true,
    })
    vi.mocked(service.getConnection).mockResolvedValue(salesforce)
    vi.mocked(service.createWebhookEndpoint).mockResolvedValue({
      url: 'https://api.example.com/api/v1/webhooks/salesforce/secret-part',
      created_at: '2026-11-28T11:00:00Z',
      replaced_previous: false,
    })
    renderDetail()
    expect(await screen.findByRole('heading', { name: 'Change notifications' })).toBeInTheDocument()
    expect(screen.getByText('Off')).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Create notification URL' }))
    expect(service.createWebhookEndpoint).toHaveBeenCalledWith('conn-1')
    expect(await screen.findByLabelText('Endpoint URL')).toHaveValue(
      'https://api.example.com/api/v1/webhooks/salesforce/secret-part',
    )
    expect(screen.getByText(/will not be shown again/)).toBeInTheDocument()
    // The secret URL is never written to browser storage.
    for (const storage of [window.sessionStorage, window.localStorage]) {
      for (let i = 0; i < storage.length; i++) {
        const key = storage.key(i) ?? ''
        expect(`${key}=${storage.getItem(key) ?? ''}`).not.toContain('secret-part')
      }
    }
  })

  it('turns notifications off only after confirmation', async () => {
    const user = userEvent.setup()
    vi.mocked(service.getConnection).mockResolvedValue(
      connection({
        provider: 'salesforce',
        provider_name: 'Salesforce',
        supports_webhook_endpoint: true,
        webhook_endpoint_configured: true,
        webhook_endpoint_created_at: '2026-11-28T11:00:00Z',
      }),
    )
    vi.mocked(service.disableWebhookEndpoint).mockResolvedValue()
    renderDetail()
    expect(await screen.findByText('URL active')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Replace URL' })).toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Turn off' }))
    expect(service.disableWebhookEndpoint).not.toHaveBeenCalled()
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Turn off' }))
    expect(service.disableWebhookEndpoint).toHaveBeenCalledWith('conn-1')
  })

  it('members see the notification status but cannot change it', async () => {
    vi.mocked(service.getConnection).mockResolvedValue(
      connection({ provider: 'salesforce', supports_webhook_endpoint: true, webhook_endpoint_configured: true }),
    )
    renderDetail(['integrations:read'])
    expect(await screen.findByText('URL active')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Replace URL' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Turn off' })).not.toBeInTheDocument()
  })

  it('shows an error state when the connection cannot be loaded', async () => {
    vi.mocked(service.getConnection).mockRejectedValue(
      new AxiosError('x', 'ERR_BAD_REQUEST', undefined, undefined, {
        data: { error: { code: 'not_found', message: 'Integration not found.' } },
        status: 404,
        statusText: '',
        headers: {},
        config: { headers: new AxiosHeaders() },
      }),
    )
    renderDetail()
    expect(await screen.findByText('This record does not exist in the selected organization.')).toBeInTheDocument()
  })
})
