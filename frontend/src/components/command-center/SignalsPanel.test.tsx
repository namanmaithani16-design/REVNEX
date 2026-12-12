import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AxiosError, AxiosHeaders, type InternalAxiosRequestConfig } from 'axios'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as organizationService from '../../services/organizationService'
import * as signalService from '../../services/signalService'
import { makeAuth, membership, renderWithAuth } from '../../test/renderWithAuth'
import { buyingSignal, signalPage } from '../../test/signalFixtures'
import type { BuyingSignal, Member, Page } from '../../types/api'
import { SignalsPanel } from './SignalsPanel'

vi.mock('../../services/signalService')
vi.mock('../../services/organizationService')

const READ = ['signals:read', 'companies:read']

function renderPanel(path = '/', permissions: string[] = READ, members: Member[] | null = null) {
  const auth = makeAuth({ memberships: [membership({ permissions })] })
  return renderWithAuth(<SignalsPanel members={members} />, { auth, path, route: '/' })
}

function lastParams() {
  return vi.mocked(signalService.listSignals).mock.lastCall?.[0]
}

function httpError(status: number): AxiosError {
  const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig
  return new AxiosError('failed', 'ERR_BAD_REQUEST', config, undefined, {
    data: { error: { code: 'x', message: 'failed' } },
    status,
    statusText: '',
    headers: {},
    config,
  })
}

/** A request whose answer the test releases (or fails) itself. */
function deferred<T>() {
  let resolve!: (value: T) => void
  let reject!: (reason: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

/** The always-mounted count next to the panel title (looked up inside the Signals panel only). */
function countRegion(): HTMLElement {
  const panel = screen.getByRole('region', { name: 'Signals' })
  const region = panel.querySelector<HTMLElement>('[aria-live="polite"]')
  if (!region) throw new Error('no count region in the Signals panel')
  return region
}

beforeEach(() => {
  vi.mocked(signalService.listSignals).mockResolvedValue(
    signalPage(
      [
        buyingSignal({ id: 's1', company_name: 'Acme', reason: 'Newest' }),
        buyingSignal({ id: 's2', company_id: 'c2', company_name: 'Beta', reason: 'Older', signal_type: 'funding' }),
      ],
      12,
    ),
  )
})

afterEach(() => {
  vi.resetAllMocks()
})

describe('SignalsPanel', () => {
  it('lists active signals in the API order, 10 per page, with the total', async () => {
    renderPanel()
    const list = await screen.findByRole('list', { name: 'Buying signals list' })
    const items = within(list).getAllByRole('listitem', { name: /signal at/ })
    expect(items.map((item) => item.getAttribute('aria-label'))).toEqual([
      'Budget confirmed signal at Acme',
      'Funding signal at Beta',
    ])
    expect(screen.getByText('12 active signals')).toBeInTheDocument()
    expect(screen.getByText('Showing 1–10 of 12')).toBeInTheDocument()
    expect(signalService.listSignals).toHaveBeenCalledWith({ status: 'active', page: 1, page_size: 10 }, expect.any(AbortSignal))
    expect(screen.getByText(/the owner filter of Next actions does not apply here/)).toBeInTheDocument()
  })

  it('maps each filter to exactly one API parameter and resets the page', async () => {
    renderPanel('/?signals_page=2')
    await screen.findByText('Newest')
    expect(lastParams()).toEqual({ status: 'active', page: 2, page_size: 10 })
    await userEvent.selectOptions(screen.getByLabelText('Type'), 'meeting_momentum')
    await waitFor(() => {
      expect(lastParams()).toEqual({ status: 'active', page: 1, page_size: 10, signal_type: 'meeting_momentum' })
    })
    await userEvent.selectOptions(screen.getByLabelText('Severity'), 'high')
    await userEvent.selectOptions(screen.getByLabelText('Source'), 'derived')
    await userEvent.selectOptions(screen.getByLabelText('Status'), 'all')
    await waitFor(() => {
      expect(lastParams()).toEqual({
        status: 'all',
        page: 1,
        page_size: 10,
        signal_type: 'meeting_momentum',
        severity: 'high',
        source: 'derived',
      })
    })
  })

  it('reads the filters from the URL and pages through the API', async () => {
    renderPanel('/?signals_status=expired&signals_severity=low')
    await screen.findByText('Newest')
    expect(lastParams()).toEqual({ status: 'expired', page: 1, page_size: 10, severity: 'low' })
    expect(screen.getByText('12 expired signals')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Next page' }))
    await waitFor(() => {
      expect(lastParams()).toEqual({ status: 'expired', page: 2, page_size: 10, severity: 'low' })
    })
  })

  it('empty: no active signals', async () => {
    vi.mocked(signalService.listSignals).mockResolvedValue(signalPage([]))
    renderPanel()
    expect(await screen.findByText('No active buying signals')).toBeInTheDocument()
  })

  it('empty: nothing matches the filters, which can be cleared', async () => {
    vi.mocked(signalService.listSignals).mockResolvedValue(signalPage([]))
    renderPanel('/?signals_status=resolved&signals_type=hiring')
    expect(await screen.findByText('No signals match these filters')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    await waitFor(() => {
      expect(lastParams()).toEqual({ status: 'active', page: 1, page_size: 10 })
    })
  })

  it('empty page beyond the end: offers the first page', async () => {
    vi.mocked(signalService.listSignals).mockResolvedValue(signalPage([], 3, 5))
    renderPanel('/?signals_page=5')
    expect(await screen.findByText(/This page is now empty/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Go to first page' }))
    await waitFor(() => {
      expect(lastParams()).toEqual({ status: 'active', page: 1, page_size: 10 })
    })
  })

  it('shows an error with a working retry', async () => {
    vi.mocked(signalService.listSignals)
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValueOnce(signalPage([buyingSignal({ reason: 'Back again' })]))
    renderPanel()
    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('Back again')).toBeInTheDocument()
  })

  // N5: useApiQuery keeps the previous answer while the next one loads.
  it('never shows the previous total under a newly selected filter; the new count follows its own answer', async () => {
    renderPanel()
    await screen.findByText('12 active signals')
    const next = deferred<Page<BuyingSignal>>()
    vi.mocked(signalService.listSignals).mockReturnValueOnce(next.promise)
    await userEvent.selectOptions(screen.getByLabelText('Status'), 'dismissed')
    await waitFor(() => {
      expect(lastParams()).toEqual({ status: 'dismissed', page: 1, page_size: 10 })
    })

    // Loading: no count at all (neither "12 dismissed" nor the old "12 active"); the old list is dimmed and busy.
    expect(countRegion()).toBeEmptyDOMElement()
    const list = screen.getByRole('list', { name: 'Buying signals list' })
    expect(list.parentElement).toHaveAttribute('aria-busy', 'true')
    expect(list.parentElement).toHaveClass('opacity-60')

    next.resolve(
      signalPage([buyingSignal({ id: 's9', reason: 'Dismissed one', status: 'dismissed', effective_status: 'dismissed' })], 3),
    )
    expect(await screen.findByText('Dismissed one')).toBeInTheDocument()
    expect(countRegion()).toHaveTextContent(/^3 dismissed signals$/)
    expect(screen.queryByText('Newest')).not.toBeInTheDocument()
    expect(screen.getByRole('list', { name: 'Buying signals list' }).parentElement).toHaveAttribute('aria-busy', 'false')
  })

  it('shows no empty state while the next filter loads, only a loading placeholder', async () => {
    vi.mocked(signalService.listSignals).mockResolvedValue(signalPage([]))
    renderPanel('/?signals_status=resolved')
    expect(await screen.findByText('No signals match these filters')).toBeInTheDocument()
    expect(countRegion()).toHaveTextContent(/^0 resolved signals$/)
    const next = deferred<Page<BuyingSignal>>()
    vi.mocked(signalService.listSignals).mockReturnValueOnce(next.promise)
    await userEvent.selectOptions(screen.getByLabelText('Status'), 'all')
    await waitFor(() => {
      expect(lastParams()).toEqual({ status: 'all', page: 1, page_size: 10 })
    })

    expect(screen.queryByText('No signals match these filters')).not.toBeInTheDocument()
    expect(screen.queryByText('No active buying signals')).not.toBeInTheDocument()
    expect(screen.getByRole('status', { name: 'Loading buying signals…' })).toHaveAttribute('aria-busy', 'true')
    expect(countRegion()).toBeEmptyDOMElement()

    next.resolve(signalPage([buyingSignal({ reason: 'Arrived' })], 1))
    expect(await screen.findByText('Arrived')).toBeInTheDocument()
    expect(countRegion()).toHaveTextContent(/^1 signal$/)
    expect(screen.queryByRole('status', { name: 'Loading buying signals…' })).not.toBeInTheDocument()
  })

  it('after a failed filter change shows only the error; retry restores the list and its count', async () => {
    renderPanel()
    await screen.findByText('12 active signals')
    vi.mocked(signalService.listSignals)
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValueOnce(
        signalPage([buyingSignal({ id: 'x1', reason: 'Expired one', effective_status: 'expired', is_expired: true })], 4),
      )
    await userEvent.selectOptions(screen.getByLabelText('Status'), 'expired')

    const retry = await screen.findByRole('button', { name: 'Try again' })
    expect(screen.queryByRole('list', { name: 'Buying signals list' })).not.toBeInTheDocument()
    expect(screen.queryByText('Newest')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Next page' })).not.toBeInTheDocument()
    expect(screen.queryByText(/No .*signals/)).not.toBeInTheDocument()
    expect(countRegion()).toBeEmptyDOMElement()

    await userEvent.click(retry)
    expect(await screen.findByText('Expired one')).toBeInTheDocument()
    expect(countRegion()).toHaveTextContent(/^4 expired signals$/)
    expect(lastParams()).toEqual({ status: 'expired', page: 1, page_size: 10 })
    expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument()
  })

  it('explains a 422 and a 403', async () => {
    vi.mocked(signalService.listSignals).mockRejectedValue(httpError(422))
    const { unmount } = renderPanel('/?signals_type=funding')
    expect(await screen.findByText("This filter isn't supported by the server.")).toBeInTheDocument()
    unmount()
    vi.mocked(signalService.listSignals).mockRejectedValue(httpError(403))
    renderPanel()
    expect(await screen.findByText('Not available for your role')).toBeInTheDocument()
  })

  it('names history actors from the page member list and never fetches members itself', async () => {
    vi.mocked(signalService.listSignalEvents).mockResolvedValue({
      items: [
        {
          id: 'e1',
          signal_id: 's1',
          event_type: 'created',
          from_status: null,
          to_status: 'active',
          actor_user_id: 'user-1',
          reason: null,
          details: {},
          created_at: '2026-11-28T10:00:00Z',
        },
      ],
      total: 1,
      page: 1,
      page_size: 100,
    })
    const ada: Member = {
      membership_id: 'm1',
      user_id: 'user-1',
      email: 'ada@example.com',
      first_name: 'Ada',
      last_name: 'Lovelace',
      role: 'member',
      status: 'active',
      joined_at: null,
      created_at: '',
    }
    renderPanel('/', [...READ, 'members:read'], [ada])
    const first = (await screen.findAllByRole('button', { name: 'Show history' }))[0]
    if (!first) throw new Error('no history button')
    await userEvent.click(first)
    expect(await screen.findByText(/Ada Lovelace/)).toBeInTheDocument()
    expect(organizationService.listMembers).not.toHaveBeenCalled()
  })

  it('links companies only with companies:read', async () => {
    renderPanel('/', ['signals:read'])
    await screen.findByText('Newest')
    expect(screen.queryByRole('link', { name: 'Acme' })).not.toBeInTheDocument()
    expect(screen.getByText('Acme')).toBeInTheDocument()
  })

  it('lays the four filters out as a grid (1 / 2x2 from sm / 4 from lg), each select filling its cell', async () => {
    renderPanel('/?signals_type=funding')
    await screen.findByText('Newest')
    const filters = screen.getByTestId('signal-filters')
    expect(filters).toHaveClass('grid', 'grid-cols-1', 'sm:grid-cols-2', 'lg:grid-cols-4')
    const selects = within(filters).getAllByRole('combobox')
    expect(selects.map((select) => select.id && document.querySelector(`label[for="${select.id}"]`)?.textContent)).toEqual([
      'Status',
      'Type',
      'Severity',
      'Source',
    ])
    for (const cell of Array.from(filters.children)) expect(cell.className).not.toMatch(/\bw-\d/) // no fixed widths
    // The selected value from the URL is kept, and changing a filter still maps to its parameter.
    expect(screen.getByLabelText('Type')).toHaveValue('funding')
    await userEvent.selectOptions(screen.getByLabelText('Severity'), 'high')
    await waitFor(() => {
      expect(lastParams()).toEqual({ status: 'active', page: 1, page_size: 10, signal_type: 'funding', severity: 'high' })
    })
  })
})
