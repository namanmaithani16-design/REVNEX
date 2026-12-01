import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AxiosError, AxiosHeaders, type InternalAxiosRequestConfig } from 'axios'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as organizationService from '../../services/organizationService'
import * as signalService from '../../services/signalService'
import { makeAuth, membership, renderWithAuth } from '../../test/renderWithAuth'
import { buyingSignal, signalPage } from '../../test/signalFixtures'
import { SignalsPanel } from './SignalsPanel'

vi.mock('../../services/signalService')
vi.mock('../../services/organizationService')

const READ = ['signals:read', 'companies:read']

function renderPanel(path = '/', permissions: string[] = READ) {
  const auth = makeAuth({ memberships: [membership({ permissions })] })
  return renderWithAuth(<SignalsPanel />, { auth, path, route: '/' })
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
  vi.mocked(organizationService.listMembers).mockResolvedValue([])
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

  it('explains a 422 and a 403', async () => {
    vi.mocked(signalService.listSignals).mockRejectedValue(httpError(422))
    const { unmount } = renderPanel('/?signals_type=funding')
    expect(await screen.findByText("This filter isn't supported by the server.")).toBeInTheDocument()
    unmount()
    vi.mocked(signalService.listSignals).mockRejectedValue(httpError(403))
    renderPanel()
    expect(await screen.findByText('Not available for your role')).toBeInTheDocument()
  })

  it('loads members for history names only with members:read', async () => {
    const { unmount } = renderPanel()
    await screen.findByText('Newest')
    expect(organizationService.listMembers).not.toHaveBeenCalled()
    unmount()
    renderPanel('/', [...READ, 'members:read'])
    await screen.findByText('Newest')
    expect(organizationService.listMembers).toHaveBeenCalledTimes(1)
  })

  it('links companies only with companies:read', async () => {
    renderPanel('/', ['signals:read'])
    await screen.findByText('Newest')
    expect(screen.queryByRole('link', { name: 'Acme' })).not.toBeInTheDocument()
    expect(screen.getByText('Acme')).toBeInTheDocument()
  })
})
