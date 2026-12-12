import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AxiosError, AxiosHeaders } from 'axios'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { evidenceSummary, safeHttpUrl, signalTypeLabel } from '../../lib/signalLabels'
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
    last_observed_at: null,
    created_at: '2026-11-28T10:00:00Z',
    updated_at: '2026-11-28T10:00:00Z',
    ...overrides,
  }
}

function page(items: BuyingSignal[]): Page<BuyingSignal> {
  return { items, total: items.length, page: 1, page_size: 20 }
}

/** A request whose answer the test releases itself. */
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

/** The element marking the shown list as current or loading. */
function busyWrapper(itemName: string): Element | null {
  return screen.getByRole('listitem', { name: itemName }).closest('[aria-busy]')
}

/**
 * N6-A: an in-memory signal list behind listCompanySignals / changeSignalStatus,
 * so dismissing really shrinks the total. Records every list request; the next
 * list request can be held open or made to fail.
 */
function fakeSignalApi(count: number) {
  const store = Array.from({ length: count }, (_, index) =>
    signal({ id: `s${String(index + 1)}`, reason: `Reason ${String(index + 1)}` }),
  )
  const calls: { status: string; page: number }[] = []
  let failNext = false
  let holdNext: ReturnType<typeof deferred<undefined>> | null = null
  vi.mocked(signalService.listCompanySignals).mockImplementation((_companyId, { status, page: pageNumber }) => {
    calls.push({ status, page: pageNumber })
    if (failNext) {
      failNext = false
      return Promise.reject(conflict())
    }
    const matching = store.filter((item) => status === 'all' || item.effective_status === status)
    const answer: Page<BuyingSignal> = {
      items: matching.slice((pageNumber - 1) * 20, pageNumber * 20),
      total: matching.length,
      page: pageNumber,
      page_size: 20,
    }
    const held = holdNext
    holdNext = null
    return held ? held.promise.then(() => answer) : Promise.resolve(answer)
  })
  vi.mocked(signalService.changeSignalStatus).mockImplementation((id) => {
    const target = store.find((item) => item.id === id)
    if (!target) return Promise.reject(new Error(`unknown signal ${id}`))
    target.status = 'dismissed'
    target.effective_status = 'dismissed'
    return Promise.resolve(target)
  })
  return {
    calls,
    failNextList: () => {
      failNext = true
    },
    holdNextList: () => {
      const held = deferred<undefined>()
      holdNext = held
      return held
    },
  }
}

async function goToPage(user: ReturnType<typeof userEvent.setup>, firstReasonOnPage: string) {
  await user.click(screen.getByRole('button', { name: 'Next page' }))
  await screen.findByText(firstReasonOnPage)
}

async function dismiss(user: ReturnType<typeof userEvent.setup>, reason: string) {
  const item = (await screen.findByText(reason)).closest('li[aria-label]')
  if (!(item instanceof HTMLElement)) throw new Error(`no signal item for ${reason}`)
  await user.click(within(item).getByRole('button', { name: 'Dismiss' }))
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Dismiss' }))
}

const active = (page: number) => ({ status: 'active', page })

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

  // N5: useApiQuery keeps the previous answer while the next one loads and after a failure.
  it('dims the previous list while a new filter loads and shows the empty state only for its own answer', async () => {
    const user = userEvent.setup()
    vi.mocked(signalService.listCompanySignals).mockResolvedValue(page([signal()]))
    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MEMBER) })
    await screen.findByRole('listitem', { name: 'Budget confirmed signal' })
    expect(busyWrapper('Budget confirmed signal')).toHaveAttribute('aria-busy', 'false')

    const next = deferred<Page<BuyingSignal>>()
    vi.mocked(signalService.listCompanySignals).mockReturnValueOnce(next.promise)
    await user.selectOptions(screen.getByLabelText('Show'), 'dismissed')
    await waitFor(() => {
      expect(signalService.listCompanySignals).toHaveBeenLastCalledWith('c1', { status: 'dismissed', page: 1 }, expect.any(AbortSignal))
    })
    const wrapper = busyWrapper('Budget confirmed signal')
    expect(wrapper).toHaveAttribute('aria-busy', 'true')
    expect(wrapper).toHaveClass('opacity-60')
    expect(screen.queryByText(/^No .*signals$/)).not.toBeInTheDocument()

    next.resolve(page([]))
    expect(await screen.findByText('No dismissed signals')).toBeInTheDocument()
    expect(screen.queryByRole('listitem', { name: 'Budget confirmed signal' })).not.toBeInTheDocument()
  })

  it('shows a loading block, never the previous empty state, while the next filter loads', async () => {
    const user = userEvent.setup()
    vi.mocked(signalService.listCompanySignals).mockResolvedValue(page([]))
    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MEMBER) })
    expect(await screen.findByText('No active buying signals')).toBeInTheDocument()

    const next = deferred<Page<BuyingSignal>>()
    vi.mocked(signalService.listCompanySignals).mockReturnValueOnce(next.promise)
    await user.selectOptions(screen.getByLabelText('Show'), 'all')
    await waitFor(() => {
      expect(signalService.listCompanySignals).toHaveBeenLastCalledWith('c1', { status: 'all', page: 1 }, expect.any(AbortSignal))
    })
    expect(screen.queryByText('No active buying signals')).not.toBeInTheDocument()
    expect(screen.queryByText('No signals')).not.toBeInTheDocument()
    expect(screen.getByText('Loading buying signals…')).toBeInTheDocument()

    next.resolve(page([signal()]))
    expect(await screen.findByRole('listitem', { name: 'Budget confirmed signal' })).toBeInTheDocument()
    expect(screen.queryByText('Loading buying signals…')).not.toBeInTheDocument()
    expect(busyWrapper('Budget confirmed signal')).toHaveAttribute('aria-busy', 'false')
  })

  it('after a failed filter change shows only the error (no previous list, empty state or pagination); retry restores', async () => {
    const user = userEvent.setup()
    vi.mocked(signalService.listCompanySignals).mockResolvedValue({ items: [signal()], total: 45, page: 1, page_size: 20 })
    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MEMBER) })
    await screen.findByRole('listitem', { name: 'Budget confirmed signal' })
    expect(screen.getByRole('button', { name: 'Next page' })).toBeInTheDocument()

    vi.mocked(signalService.listCompanySignals)
      .mockRejectedValueOnce(conflict())
      .mockResolvedValueOnce(
        page([signal({ id: 'r1', signal_type: 'funding', status: 'resolved', effective_status: 'resolved' })]),
      )
    await user.selectOptions(screen.getByLabelText('Show'), 'resolved')

    const retry = await screen.findByRole('button', { name: 'Try again' })
    expect(screen.queryByRole('listitem', { name: 'Budget confirmed signal' })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Next page' })).not.toBeInTheDocument()
    expect(screen.queryByText(/^No .*signals$/)).not.toBeInTheDocument()

    await user.click(retry)
    expect(await screen.findByRole('listitem', { name: 'Funding signal' })).toBeInTheDocument()
    expect(signalService.listCompanySignals).toHaveBeenLastCalledWith('c1', { status: 'resolved', page: 1 }, expect.any(AbortSignal))
    expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument()
    expect(screen.queryByRole('listitem', { name: 'Budget confirmed signal' })).not.toBeInTheDocument()
  })
})

describe('BuyingSignalsPanel page recovery (N6-A)', () => {
  function renderPanel() {
    return renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MEMBER) })
  }

  it('page 2, 21 → 20: dismissing its only signal goes to page 1 and shows it', async () => {
    const user = userEvent.setup()
    const api = fakeSignalApi(21)
    renderPanel()
    await screen.findByText('Reason 1')
    await goToPage(user, 'Reason 21')
    await dismiss(user, 'Reason 21')

    expect(await screen.findByText('Reason 1')).toBeInTheDocument()
    expect(screen.getByText('Reason 20')).toBeInTheDocument()
    expect(screen.queryByText('Reason 21')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Next page' })).not.toBeInTheDocument() // 20 fit on one page
    // Exactly one corrective request, for page 1, with the status kept.
    expect(api.calls).toEqual([active(1), active(2), active(2), active(1)])
  })

  it('page 3, 41 → 40: goes to page 2, the new last page', async () => {
    const user = userEvent.setup()
    const api = fakeSignalApi(41)
    renderPanel()
    await screen.findByText('Reason 1')
    await goToPage(user, 'Reason 21')
    await goToPage(user, 'Reason 41')
    await dismiss(user, 'Reason 41')

    expect(await screen.findByText('Reason 21')).toBeInTheDocument()
    expect(screen.getByText('Reason 40')).toBeInTheDocument()
    expect(screen.getByText('Page 2 of 2')).toBeInTheDocument()
    expect(screen.queryByText(/Showing 41/)).not.toBeInTheDocument()
    expect(api.calls).toEqual([active(1), active(2), active(3), active(3), active(2)])
  })

  it('stays on a page that is still valid after the total decreases (page 2, 41 → 40)', async () => {
    const user = userEvent.setup()
    const api = fakeSignalApi(41)
    renderPanel()
    await screen.findByText('Reason 1')
    await goToPage(user, 'Reason 21')
    await dismiss(user, 'Reason 21')

    expect(await screen.findByText('Reason 41')).toBeInTheDocument() // page 2 now starts at the next signal
    expect(screen.getByText('Page 2 of 2')).toBeInTheDocument()
    expect(api.calls).toEqual([active(1), active(2), active(2)])
  })

  it('page 1 becoming empty shows the normal empty state without an extra request', async () => {
    const user = userEvent.setup()
    const api = fakeSignalApi(1)
    renderPanel()
    await dismiss(user, 'Reason 1')

    expect(await screen.findByText('No active buying signals')).toBeInTheDocument()
    expect(api.calls).toEqual([active(1), active(1)])
  })

  it('does not correct the page while the reload is still loading', async () => {
    const user = userEvent.setup()
    const api = fakeSignalApi(21)
    renderPanel()
    await screen.findByText('Reason 1')
    await goToPage(user, 'Reason 21')
    const held = api.holdNextList()
    await dismiss(user, 'Reason 21')
    await waitFor(() => {
      expect(api.calls).toEqual([active(1), active(2), active(2)])
    })
    // The page-2 list shown meanwhile is the previous answer: no page change from it.
    expect(screen.getByText('Reason 21').closest('[aria-busy]')).toHaveAttribute('aria-busy', 'true')
    expect(api.calls).toHaveLength(3)

    held.resolve(undefined)
    expect(await screen.findByText('Reason 1')).toBeInTheDocument()
    expect(api.calls).toEqual([active(1), active(2), active(2), active(1)])
  })

  it('does not correct the page after a failed reload; retry then recovers', async () => {
    const user = userEvent.setup()
    const api = fakeSignalApi(21)
    renderPanel()
    await screen.findByText('Reason 1')
    await goToPage(user, 'Reason 21')
    api.failNextList()
    await dismiss(user, 'Reason 21')

    const retry = await screen.findByRole('button', { name: 'Try again' })
    expect(screen.queryByText('Reason 21')).not.toBeInTheDocument()
    expect(screen.queryByText(/^No .*signals$/)).not.toBeInTheDocument()
    expect(api.calls).toEqual([active(1), active(2), active(2)])

    await user.click(retry)
    expect(await screen.findByText('Reason 1')).toBeInTheDocument()
    expect(api.calls).toEqual([active(1), active(2), active(2), active(2), active(1)])
  })

  it('a status change from page 2 still starts at page 1 with the new status', async () => {
    const user = userEvent.setup()
    const api = fakeSignalApi(21)
    renderPanel()
    await screen.findByText('Reason 1')
    await goToPage(user, 'Reason 21')
    await user.selectOptions(screen.getByLabelText('Show'), 'all')

    await waitFor(() => {
      expect(api.calls.at(-1)).toEqual({ status: 'all', page: 1 })
    })
    expect(await screen.findByText('Reason 1')).toBeInTheDocument()
    expect(api.calls).toEqual([active(1), active(2), { status: 'all', page: 1 }])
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

describe('automatic (derived) signals, Sprint 4D-3', () => {
  it('summarizes evidence per rule from known keys only', () => {
    expect(
      evidenceSummary('inbound_interest', {
        days: ['2026-11-20', '2026-11-25'],
        counts: { call: 2, email: 1 },
        activity_ids: ['a1'],
      }),
    ).toEqual(['On Nov 20, Nov 25 (UTC)', '2 calls, 1 email'])
    expect(
      evidenceSummary('engagement_rising', {
        previous: { category: 'low', score: 32, computed_at: '2026-10-29T12:00:00Z' },
        current: { category: 'high', score: 74 },
      }),
    ).toEqual(['Engagement Low (32) → High (74) since Oct 29'])
    expect(
      evidenceSummary('new_opportunity', { created_at: '2026-11-26T10:00:00Z', created_at_basis: 'crm', source: 'hubspot' }),
    ).toEqual(['Created Nov 26 in HubSpot'])
    expect(evidenceSummary('opportunity_probability_increased', { from: '40.00', to: '60.00', changed_via: 'salesforce' })).toEqual([
      'Probability 40% → 60% (Salesforce)',
    ])
    expect(
      evidenceSummary('opportunity_value_increased', { from: '10000.00', to: '15000.00', currency: 'EUR', changed_via: 'manual' }),
    ).toEqual(['Amount €10,000.00 → €15,000.00 (edited in REVNEX)'])
  })

  it('skips malformed or unexpected evidence instead of rendering raw data', () => {
    expect(evidenceSummary('opportunity_value_increased', { from: '<script>', to: '2', currency: 'USD' })).toEqual([])
    expect(evidenceSummary('inbound_interest', { days: 'not-a-list', counts: { call: 'x' }, payload: { secret: 1 } })).toEqual([])
    expect(evidenceSummary('unknown_rule', { anything: 'goes' })).toEqual([])
    expect(signalTypeLabel('opportunity_probability_increased')).toBe('Probability increased')
    expect(signalTypeLabel('meeting_momentum')).toBe('Meeting momentum')
  })

  it('shows an automatic signal with its source, evidence and last observation', async () => {
    vi.mocked(signalService.listCompanySignals).mockResolvedValue(
      page([
        signal({
          id: 'd1',
          source: 'derived',
          signal_type: 'meeting_momentum',
          model_version: 'signals-v1',
          severity: 'medium',
          reason: 'Completed meetings on 2 or more different days within 14 days',
          evidence: { days: ['2026-11-24', '2026-11-27'], counts: { meeting: 2 } },
          evidence_url: null,
          created_by_user_id: null,
          observed_at: '2026-11-24T10:00:00Z',
          last_observed_at: '2026-11-27T10:00:00Z',
        }),
      ]),
    )
    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MANAGER) })
    const item = await screen.findByRole('listitem', { name: 'Meeting momentum signal' })
    expect(within(item).getByText('Automatic')).toBeInTheDocument()
    const evidence = within(item).getByRole('list', { name: 'Evidence' })
    expect(within(evidence).getByText('On Nov 24, Nov 27 (UTC)')).toBeInTheDocument()
    expect(within(evidence).getByText('2 meetings')).toBeInTheDocument()
    expect(within(evidence).getByText('Detected automatically by signals-v1 from data in REVNEX')).toBeInTheDocument()
    expect(within(item).getByText(/Last seen/)).toBeInTheDocument()
    expect(within(item).queryByText(/^By /)).not.toBeInTheDocument() // no creator
    expect(within(item).getByRole('button', { name: 'Dismiss' })).toBeInTheDocument() // manager
  })

  it('explains automatic resolutions in the history', async () => {
    const user = userEvent.setup()
    vi.mocked(signalService.listCompanySignals).mockResolvedValue(
      page([signal({ source: 'derived', signal_type: 'inbound_interest', created_by_user_id: null })]),
    )
    vi.mocked(signalService.listSignalEvents).mockResolvedValue({
      items: [
        { id: 'e1', signal_id: 's1', event_type: 'detected', from_status: null, to_status: 'active', actor_user_id: null, reason: null, details: { model_version: 'signals-v1' }, created_at: '2026-11-28T10:00:00Z' },
        { id: 'e2', signal_id: 's1', event_type: 'auto_resolved', from_status: 'active', to_status: 'resolved', actor_user_id: 'user-2', reason: null, details: { reason_code: 'evidence_removed' }, created_at: '2026-11-28T11:00:00Z' },
      ],
      total: 2,
      page: 1,
      page_size: 100,
    })
    renderWithAuth(<BuyingSignalsPanel companyId="c1" accountOwnerId={null} />, { auth: auth(MANAGER) })
    await user.click(await screen.findByRole('button', { name: 'Show history' }))
    const history = await screen.findByRole('list', { name: 'Signal history' })
    expect(within(history).getByText('Detected automatically')).toBeInTheDocument()
    expect(within(history).getByText('Resolved automatically')).toBeInTheDocument()
    expect(within(history).getByText('Because the evidence was removed')).toBeInTheDocument()
  })
})
