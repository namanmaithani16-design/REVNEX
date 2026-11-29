import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AxiosError, AxiosHeaders } from 'axios'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { safeHttpUrl } from '../../lib/signalLabels'
import * as opportunityService from '../../services/opportunityService'
import * as organizationService from '../../services/organizationService'
import * as signalService from '../../services/signalService'
import { makeAuth, membership, renderWithAuth } from '../../test/renderWithAuth'
import type { BuyingSignal, Member, Page } from '../../types/api'
import { BuyingSignalsPanel } from './BuyingSignalsPanel'
import { SignalForm } from './SignalForm'

vi.mock('../../services/signalService', async (importOriginal) => ({
  ...(await importOriginal<typeof signalService>()),
  listCompanySignals: vi.fn(),
  createSignal: vi.fn(),
  changeSignalStatus: vi.fn(),
  listSignalEvents: vi.fn(),
}))
vi.mock('../../services/opportunityService')
vi.mock('../../services/organizationService')

const MEMBERS: Member[] = [
  { membership_id: 'm1', user_id: 'user-1', email: 'ada@example.com', first_name: 'Ada', last_name: 'Lovelace', role: 'member', status: 'active', joined_at: null, created_at: '' },
  { membership_id: 'm2', user_id: 'user-2', email: 'bob@example.com', first_name: 'Bob', last_name: 'Builder', role: 'member', status: 'active', joined_at: null, created_at: '' },
]
const READ = ['signals:read']
const MEMBER = ['signals:read', 'signals:create', 'signals:update_own']
const MANAGER = [...MEMBER, 'signals:update_any']

function signal(overrides: Partial<BuyingSignal> = {}): BuyingSignal {
  return {
    id: 's1',
    organization_id: 'org-1',
    company_id: 'c1',
    company_name: 'Acme',
    opportunity_id: null,
    opportunity_name: null,
    source: 'manual',
    signal_type: 'budget_confirmed',
    model_version: null,
    severity: 'high',
    confidence: 'medium',
    status: 'active',
    effective_status: 'active',
    is_expired: false,
    reason: 'CFO confirmed the 2027 budget',
    evidence: {},
    evidence_url: 'https://acme.com/news',
    observed_at: '2026-11-28T10:00:00Z',
    expires_at: '2027-02-26T10:00:00Z',
    status_changed_at: null,
    status_changed_by_user_id: null,
    status_reason: null,
    created_by_user_id: 'user-1',
    created_at: '2026-11-28T10:00:00Z',
    updated_at: '2026-11-28T10:00:00Z',
    ...overrides,
  }
}

function page(items: BuyingSignal[]): Page<BuyingSignal> {
  return { items, total: items.length, page: 1, page_size: 20 }
}

function auth(permissions: string[]) {
  return makeAuth({ memberships: [membership({ permissions })] })
}

function conflict(): AxiosError {
  return new AxiosError('conflict', 'ERR_BAD_REQUEST', undefined, undefined, {
    status: 409,
    statusText: 'Conflict',
    headers: {},
    config: { headers: new AxiosHeaders() },
    data: { error: { code: 'invalid_signal_transition', message: 'Cannot dismiss a signal that is dismissed.' } },
  })
}

beforeEach(() => {
  vi.mocked(organizationService.listMembers).mockResolvedValue(MEMBERS)
  vi.mocked(opportunityService.listCompanyOpportunities).mockResolvedValue({
    items: [],
    total: 0,
    page: 1,
    page_size: 100,
  })
  vi.mocked(signalService.listCompanySignals).mockReset()
  vi.mocked(signalService.changeSignalStatus).mockReset()
  vi.mocked(signalService.createSignal).mockReset()
  vi.mocked(signalService.listSignalEvents).mockReset()
})

describe('BuyingSignalsPanel', () => {
  it('shows each signal with its labels, reason and a safe evidence link', async () => {
    vi.mocked(signalService.listCompanySignals).mockResolvedValue(page([signal()]))
    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MEMBER) })
    const item = await screen.findByRole('listitem', { name: 'Budget confirmed signal' })
    expect(within(item).getByText('high severity')).toBeInTheDocument()
    expect(within(item).getByText('medium confidence')).toBeInTheDocument()
    expect(within(item).getByText('Active')).toBeInTheDocument()
    expect(within(item).getByText('Manual')).toBeInTheDocument()
    expect(within(item).getByText('CFO confirmed the 2027 budget')).toBeInTheDocument()
    const link = within(item).getByRole('link', { name: 'Evidence: acme.com' })
    expect(link).toHaveAttribute('href', 'https://acme.com/news')
    expect(link).toHaveAttribute('target', '_blank')
    expect(link).toHaveAttribute('rel', 'noreferrer noopener')
    expect(signalService.listCompanySignals).toHaveBeenCalledWith('c1', { status: 'active', page: 1 }, expect.any(AbortSignal))
  })

  it('never renders a non-http evidence link', () => {
    expect(safeHttpUrl('javascript:alert(1)')).toBeNull()
    expect(safeHttpUrl('ftp://x.example.com')).toBeNull()
    expect(safeHttpUrl('not a url')).toBeNull()
    expect(safeHttpUrl('https://acme.com/a?b=1')).toBe('https://acme.com/a?b=1')
  })

  it('shows an empty state and switches the status filter', async () => {
    const user = userEvent.setup()
    vi.mocked(signalService.listCompanySignals).mockResolvedValue(page([]))
    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MEMBER) })
    expect(await screen.findByText('No active buying signals')).toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('Show'), 'all')
    await waitFor(() => {
      expect(signalService.listCompanySignals).toHaveBeenLastCalledWith('c1', { status: 'all', page: 1 }, expect.any(AbortSignal))
    })
  })

  it('offers lifecycle actions only to the creator, the account owner and managers', async () => {
    const others = signal({ id: 's2', created_by_user_id: 'user-2', signal_type: 'hiring' })
    vi.mocked(signalService.listCompanySignals).mockResolvedValue(page([signal(), others]))

    const { unmount } = renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MEMBER) })
    const own = await screen.findByRole('listitem', { name: 'Budget confirmed signal' })
    expect(within(own).getByRole('button', { name: 'Dismiss' })).toBeInTheDocument()
    const foreign = screen.getByRole('listitem', { name: 'Hiring signal' })
    expect(within(foreign).queryByRole('button', { name: 'Dismiss' })).not.toBeInTheDocument()
    unmount()

    // The current account owner may act on every signal of the company.
    const owner = renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId="user-1" />, { auth: auth(MEMBER) })
    const asOwner = await screen.findByRole('listitem', { name: 'Hiring signal' })
    expect(within(asOwner).getByRole('button', { name: 'Resolve' })).toBeInTheDocument()
    owner.unmount()

    const manager = renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MANAGER) })
    const asManager = await screen.findByRole('listitem', { name: 'Hiring signal' })
    expect(within(asManager).getByRole('button', { name: 'Dismiss' })).toBeInTheDocument()
    manager.unmount()

    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(READ) })
    await screen.findByRole('listitem', { name: 'Hiring signal' })
    expect(screen.queryByRole('button', { name: /Dismiss|Resolve|Reactivate/ })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Add signal' })).not.toBeInTheDocument()
  })

  it('offers the actions each state allows (expired, dismissed)', async () => {
    vi.mocked(signalService.listCompanySignals).mockResolvedValue(
      page([
        signal({ id: 'e', signal_type: 'funding', effective_status: 'expired', is_expired: true }),
        signal({ id: 'd', signal_type: 'hiring', status: 'dismissed', effective_status: 'dismissed', status_reason: 'Wrong person' }),
      ]),
    )
    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MEMBER) })
    const expired = await screen.findByRole('listitem', { name: 'Funding signal' })
    expect(within(expired).getByText('Expired')).toBeInTheDocument()
    expect(within(expired).getAllByRole('button').map((b) => b.textContent)).toEqual(
      expect.arrayContaining(['Dismiss', 'Resolve', 'Reactivate']),
    )
    const dismissed = screen.getByRole('listitem', { name: 'Hiring signal' })
    expect(within(dismissed).getByRole('button', { name: 'Reactivate' })).toBeInTheDocument()
    expect(within(dismissed).queryByRole('button', { name: 'Dismiss' })).not.toBeInTheDocument()
    expect(within(dismissed).getByText('Dismissed: “Wrong person”')).toBeInTheDocument()
  })

  it('dismisses with an optional reason after confirmation, then reloads', async () => {
    const user = userEvent.setup()
    vi.mocked(signalService.listCompanySignals).mockResolvedValue(page([signal()]))
    vi.mocked(signalService.changeSignalStatus).mockResolvedValue(signal({ status: 'dismissed' }))
    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MEMBER) })
    await user.click(await screen.findByRole('button', { name: 'Dismiss' }))
    const dialog = screen.getByRole('dialog')
    expect(signalService.changeSignalStatus).not.toHaveBeenCalled()
    await user.type(within(dialog).getByLabelText('Reason (optional)'), 'Wrong contact')
    await user.click(within(dialog).getByRole('button', { name: 'Dismiss' }))
    expect(signalService.changeSignalStatus).toHaveBeenCalledWith('s1', 'dismiss', 'Wrong contact')
    await waitFor(() => {
      expect(signalService.listCompanySignals).toHaveBeenCalledTimes(2)
    })
  })

  it('reloads after a refused (409) transition instead of showing stale state', async () => {
    const user = userEvent.setup()
    vi.mocked(signalService.listCompanySignals).mockResolvedValue(page([signal()]))
    vi.mocked(signalService.changeSignalStatus).mockRejectedValue(conflict())
    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MEMBER) })
    await user.click(await screen.findByRole('button', { name: 'Resolve' }))
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Resolve' }))
    expect(signalService.changeSignalStatus).toHaveBeenCalledWith('s1', 'resolve', null)
    await waitFor(() => {
      expect(signalService.listCompanySignals).toHaveBeenCalledTimes(2)
    })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
  })

  it('shows the history of a signal', async () => {
    const user = userEvent.setup()
    vi.mocked(signalService.listCompanySignals).mockResolvedValue(page([signal()]))
    vi.mocked(signalService.listSignalEvents).mockResolvedValue({
      items: [
        { id: 'e1', signal_id: 's1', event_type: 'created', from_status: null, to_status: 'active', actor_user_id: 'user-1', reason: null, details: {}, created_at: '2026-11-28T10:00:00Z' },
        { id: 'e2', signal_id: 's1', event_type: 'dismissed', from_status: 'active', to_status: 'dismissed', actor_user_id: 'user-2', reason: 'Not now', details: {}, created_at: '2026-11-28T11:00:00Z' },
      ],
      total: 2,
      page: 1,
      page_size: 100,
    })
    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MEMBER) })
    await user.click(await screen.findByRole('button', { name: 'Show history' }))
    const history = await screen.findByRole('list', { name: 'Signal history' })
    expect(within(history).getByText('Created')).toBeInTheDocument()
    expect(within(history).getByText('Dismissed')).toBeInTheDocument()
    expect(within(history).getByText('“Not now”')).toBeInTheDocument()
    expect(signalService.listSignalEvents).toHaveBeenCalledWith('s1', expect.any(AbortSignal))
  })

  it('shows an error with a retry', async () => {
    const user = userEvent.setup()
    vi.mocked(signalService.listCompanySignals).mockRejectedValueOnce(conflict()).mockResolvedValue(page([signal()]))
    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MEMBER) })
    await user.click(await screen.findByRole('button', { name: 'Try again' }))
    expect(await screen.findByRole('listitem', { name: 'Budget confirmed signal' })).toBeInTheDocument()
  })
})

describe('SignalForm', () => {
  it('validates the reason and the evidence link before sending', async () => {
    const user = userEvent.setup()
    renderWithAuth(<SignalForm companyId="c1" onSaved={vi.fn()} onCancel={vi.fn()} />, { auth: auth(MEMBER) })
    await user.type(screen.getByLabelText('Evidence link'), 'javascript:alert(1)')
    await user.click(screen.getByRole('button', { name: 'Save signal' }))
    expect(await screen.findByText(/Reason is required/)).toBeInTheDocument()
    expect(screen.getByText(/http:\/\/ or https:\/\//)).toBeInTheDocument()
    expect(signalService.createSignal).not.toHaveBeenCalled()
  })

  it('sends a manual signal with the chosen values and an optional opportunity', async () => {
    const user = userEvent.setup()
    const onSaved = vi.fn()
    vi.mocked(opportunityService.listCompanyOpportunities).mockResolvedValue({
      items: [{ id: 'o1', name: 'Acme renewal' } as never],
      total: 1,
      page: 1,
      page_size: 100,
    })
    vi.mocked(signalService.createSignal).mockResolvedValue(signal())
    renderWithAuth(<SignalForm companyId="c1" onSaved={onSaved} onCancel={vi.fn()} />, { auth: auth(MEMBER) })
    await user.selectOptions(screen.getByLabelText('Signal type'), 'funding')
    await user.type(screen.getByLabelText(/Reason/), '  Raised a Series B  ')
    await user.selectOptions(screen.getByLabelText('Severity'), 'high')
    await user.type(screen.getByLabelText('Evidence link'), 'https://news.example.com/b')
    await user.selectOptions(await screen.findByLabelText('Opportunity'), 'o1')
    await user.click(screen.getByRole('button', { name: 'Save signal' }))
    await waitFor(() => {
      expect(onSaved).toHaveBeenCalled()
    })
    expect(signalService.createSignal).toHaveBeenCalledWith('c1', {
      signal_type: 'funding',
      reason: 'Raised a Series B',
      severity: 'high',
      confidence: 'medium',
      observed_at: expect.stringMatching(/Z$/) as string,
      evidence_url: 'https://news.example.com/b',
      opportunity_id: 'o1',
    })
  })

  it('shows server-side field errors', async () => {
    const user = userEvent.setup()
    vi.mocked(signalService.createSignal).mockRejectedValue(
      new AxiosError('bad', 'ERR_BAD_REQUEST', undefined, undefined, {
        status: 422,
        statusText: 'Unprocessable',
        headers: {},
        config: { headers: new AxiosHeaders() },
        data: {
          error: {
            code: 'validation_error',
            message: 'Request validation failed.',
            details: [{ loc: ['body', 'observed_at'], msg: 'Value error, observed_at cannot be in the future.' }],
          },
        },
      }),
    )
    renderWithAuth(<SignalForm companyId="c1" onSaved={vi.fn()} onCancel={vi.fn()} />, { auth: auth(MEMBER) })
    await user.type(screen.getByLabelText(/Reason/), 'Budget approved')
    await user.click(screen.getByRole('button', { name: 'Save signal' }))
    expect(await screen.findByText('observed_at cannot be in the future.')).toBeInTheDocument()
    expect(screen.getByText('Request validation failed.')).toBeInTheDocument()
  })
})
