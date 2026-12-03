import { screen, within } from '@testing-library/react'
import { AxiosError, AxiosHeaders, type InternalAxiosRequestConfig } from 'axios'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { formatExactMoney } from '../../lib/labels'
import { indexActions } from '../../lib/priorityActions'
import * as crmService from '../../services/crmService'
import * as intelligenceService from '../../services/intelligenceService'
import * as opportunityService from '../../services/opportunityService'
import { actionsPageOf, companyItem, dealItem, nextAction, pageOf, storedPriority } from '../../test/priorityFixtures'
import { renderWithAuth } from '../../test/renderWithAuth'
import { PriorityOpportunitiesPanel } from './PriorityOpportunitiesPanel'
import type { SharedActions } from './priorityPanelParts'

vi.mock('../../services/crmService')
vi.mock('../../services/intelligenceService')
vi.mock('../../services/opportunityService')

/** The n-th rendered row (fails clearly instead of asserting a type). */
function row(list: HTMLElement[], index: number): HTMLElement {
  const element = list[index]
  if (!element) throw new Error(`missing row ${String(index)}`)
  return element
}

function shared(overrides: Partial<SharedActions> = {}): SharedActions {
  return { enabled: true, index: null, error: null, reload: vi.fn(), ...overrides }
}

beforeEach(() => {
  // The ONE company-name lookup (first 100 by name).
  vi.mocked(crmService.listCompanies).mockResolvedValue(pageOf([companyItem('c1', 'Acme')]))
})

afterEach(() => {
  vi.resetAllMocks()
})

describe('PriorityOpportunitiesPanel', () => {
  it('lists open deals by stored priority with exact amounts in their own currency', async () => {
    vi.mocked(opportunityService.listOpportunities).mockResolvedValue(
      pageOf([
        dealItem('o1', 'Renewal', { expected_close_date: '2020-01-01' }),
        dealItem('o2', 'Euro deal', { amount: '500.00', currency: 'EUR', company_id: 'c9' }),
        dealItem('o3', 'No amount deal', { amount: null }),
        dealItem('o4', 'Currencyless', { amount: '70.00', currency: null }),
      ]),
    )
    renderWithAuth(<PriorityOpportunitiesPanel actions={shared()} canPriority />)
    const rows = await screen.findAllByRole('listitem')
    expect(within(row(rows, 0)).getByText(formatExactMoney('13000.00', 'USD'))).toBeInTheDocument()
    expect(within(row(rows, 0)).getByText('(overdue)')).toBeInTheDocument()
    expect(within(row(rows, 1)).getByText(formatExactMoney('500.00', 'EUR'))).toBeInTheDocument()
    expect(within(row(rows, 2)).getByText('No amount')).toBeInTheDocument()
    expect(within(row(rows, 3)).getByText('70.00 (no currency)')).toBeInTheDocument()
    expect(opportunityService.listOpportunities).toHaveBeenCalledWith(
      { sort: 'priority', status: 'open', page_size: 8 },
      expect.any(AbortSignal),
    )
  })

  it('links deals to their company (name, or "View company" outside the lookup); orphans get no link', async () => {
    vi.mocked(opportunityService.listOpportunities).mockResolvedValue(
      pageOf([
        dealItem('o1', 'Renewal'),
        dealItem('o2', 'Far deal', { company_id: 'c9' }),
        dealItem('o3', 'Loose deal', { company_id: null }),
      ]),
    )
    renderWithAuth(<PriorityOpportunitiesPanel actions={shared()} canPriority />)
    expect(await screen.findByRole('link', { name: 'Renewal' })).toHaveAttribute('href', '/companies/c1')
    expect(await screen.findByRole('link', { name: 'Acme' })).toHaveAttribute('href', '/companies/c1')
    expect(screen.getByRole('link', { name: 'View company' })).toHaveAttribute('href', '/companies/c9')
    expect(screen.queryByRole('link', { name: 'Loose deal' })).not.toBeInTheDocument()
    expect(screen.getByText('Orphan · no company')).toBeInTheDocument()
    expect(crmService.listCompanies).toHaveBeenCalledTimes(1)
  })

  it('counts ONLY the deal’s own actions (chip to Next actions) and explains the top-3 limit', async () => {
    vi.mocked(opportunityService.listOpportunities).mockResolvedValue(pageOf([dealItem('o1', 'Renewal')]))
    const index = indexActions(
      actionsPageOf([
        nextAction('schedule_meeting', 'company', 'c1', 'Schedule a meeting with Acme'),
        nextAction('update_close_date', 'opportunity', 'o1', 'Update the close date of Renewal', 'dirty'),
      ]),
    )
    renderWithAuth(<PriorityOpportunitiesPanel actions={shared({ index })} canPriority />)
    const chip = await screen.findByRole('link', { name: '1 suggestion for Renewal: see Next actions' })
    expect(chip).toHaveAttribute('href', '#next-actions')
    // Text, reason and freshness of the action live only in Next actions.
    expect(screen.queryByText('Update the close date of Renewal')).not.toBeInTheDocument()
    expect(screen.queryByText('Schedule a meeting with Acme')).not.toBeInTheDocument()
    expect(screen.getByText(/among its company's top 3/)).toBeInTheDocument()
  })

  it('says when a deal closed meanwhile ("Why?" answers 409)', async () => {
    vi.mocked(opportunityService.listOpportunities).mockResolvedValue(pageOf([dealItem('o1', 'Renewal')]))
    const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig
    vi.mocked(intelligenceService.getOpportunityPriority).mockRejectedValue(
      new AxiosError('conflict', 'ERR_BAD_REQUEST', config, undefined, {
        data: { error: { code: 'opportunity_not_open', message: 'Only open opportunities are prioritized.' } },
        status: 409,
        statusText: '',
        headers: {},
        config,
      }),
    )
    renderWithAuth(<PriorityOpportunitiesPanel actions={shared()} canPriority />)
    await userEvent.click(await screen.findByText('Why?'))
    expect(await screen.findByText('This deal is no longer open, so it has no priority.')).toBeInTheDocument()
  })

  it('without priority access: NO list or company-name request, and says which access is needed', () => {
    renderWithAuth(<PriorityOpportunitiesPanel actions={shared({ enabled: false })} canPriority={false} />)
    expect(screen.getByText('Not available for your role')).toBeInTheDocument()
    expect(screen.getByText(/need read access to companies, opportunities and signals/)).toBeInTheDocument()
    expect(opportunityService.listOpportunities).not.toHaveBeenCalled()
    expect(crmService.listCompanies).not.toHaveBeenCalled()
    expect(screen.queryByText('Why?')).not.toBeInTheDocument()
  })

  it('shows stale and not-computed states honestly, and an empty state', async () => {
    vi.mocked(opportunityService.listOpportunities).mockResolvedValue(
      pageOf([
        dealItem('o1', 'Old one', { priority: storedPriority('expired', { tier: 'P2' }) }),
        dealItem('o2', 'Fresh one', { priority: storedPriority('missing') }),
      ]),
    )
    const { unmount } = renderWithAuth(<PriorityOpportunitiesPanel actions={shared()} canPriority />)
    const rows = await screen.findAllByRole('listitem')
    expect(within(row(rows, 0)).getByText('Out of date')).toBeInTheDocument()
    expect(within(row(rows, 1)).getByText('Not computed yet')).toBeInTheDocument()
    unmount()
    vi.mocked(opportunityService.listOpportunities).mockResolvedValue(pageOf([]))
    renderWithAuth(<PriorityOpportunitiesPanel actions={shared()} canPriority />)
    expect(await screen.findByText('No open opportunities')).toBeInTheDocument()
  })

  it('while loading, reserves eight priority-row placeholders (the number of rows shown)', () => {
    vi.mocked(opportunityService.listOpportunities).mockReturnValue(new Promise(() => undefined))
    renderWithAuth(<PriorityOpportunitiesPanel actions={shared()} canPriority />)
    const loading = screen.getByRole('status', { name: 'Loading priority opportunities…' })
    expect(within(loading).getAllByTestId('priority-row-placeholder')).toHaveLength(8)
    expect(opportunityService.listOpportunities).toHaveBeenCalledTimes(1)
  })
})
