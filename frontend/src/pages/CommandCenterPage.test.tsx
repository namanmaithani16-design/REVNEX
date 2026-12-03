import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import type { ReactNode } from 'react'
import { MemoryRouter, useLocation } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AuthContext } from '../app/authContext'
import { BackendHealthContext } from '../app/backendHealthContext'
import type { SystemStatusState } from '../hooks/useSystemStatusPolling'
import { formatExactMoney } from '../lib/labels'
import * as crmService from '../services/crmService'
import * as intelligenceService from '../services/intelligenceService'
import * as opportunityService from '../services/opportunityService'
import * as organizationService from '../services/organizationService'
import * as revenueService from '../services/revenueService'
import * as signalService from '../services/signalService'
import { actionsPageOf, companyItem, dealItem, nextAction, pageOf } from '../test/priorityFixtures'
import { companiesOf, currencyRow, stagesOf, summaryOf } from '../test/revenueFixtures'
import { buyingSignal, signalPage } from '../test/signalFixtures'
import { makeAuth, membership, renderWithAuth } from '../test/renderWithAuth'
import type { DashboardSummary, MembershipSummary } from '../types/api'
import { CommandCenterPage } from './CommandCenterPage'

vi.mock('../services/revenueService')
vi.mock('../services/crmService')
vi.mock('../services/organizationService')
vi.mock('../services/intelligenceService')
vi.mock('../services/opportunityService')
vi.mock('../services/signalService')
vi.mock('../components/IntegrationStatusPanel', () => ({ IntegrationStatusPanel: () => <p>Integrations</p> }))

const HEALTH: SystemStatusState = {
  systemStatus: { status: 'online', health: null, readiness: null, checkedAt: null },
  isRefreshing: false,
  refresh: vi.fn(),
}

const DASHBOARD: DashboardSummary = {
  companies_total: 12,
  companies_by_stage: { customer: 4 },
  contacts_total: 30,
  leads_total: 5,
  leads_open: 3,
  leads_by_status: { new: 2, contacted: 1, qualified: 1, disqualified: 1 },
  active_members: 2,
}

const ALL = [
  'companies:read',
  'opportunities:read',
  'signals:read',
  'leads:read',
  'audit:read',
  'integrations:read',
]

function renderPage(permissions: string[] = ALL, path = '/') {
  const auth = makeAuth({ memberships: [membership({ permissions })] })
  const page: ReactNode = (
    <BackendHealthContext value={HEALTH}>
      <CommandCenterPage />
    </BackendHealthContext>
  )
  return renderWithAuth(page, { auth, path, route: '/' })
}

beforeEach(() => {
  vi.mocked(crmService.getDashboardSummary).mockResolvedValue(DASHBOARD)
  vi.mocked(organizationService.listAuditEvents).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 8 })
  vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(
    summaryOf([
      currencyRow('USD', { open: { count: 2, amount: '9000.00', without_amount: 0 } }),
      currencyRow('EUR', { open: { count: 7, amount: '100.00', without_amount: 0 } }),
    ]),
  )
  vi.mocked(revenueService.getRevenueByStage).mockResolvedValue(
    stagesOf([{ pipeline: 'Sales', stage: 'Proposal', currency: 'EUR', count: 7, with_amount: 7, amount: '100.00' }]),
  )
  vi.mocked(revenueService.getRevenueByCompany).mockImplementation((filters) =>
    Promise.resolve(companiesOf(filters.currency)),
  )
  vi.mocked(organizationService.listMembers).mockResolvedValue([])
  vi.mocked(signalService.listSignals).mockResolvedValue(
    signalPage([buyingSignal({ company_name: 'Acme Corp', reason: 'CFO confirmed the 2027 budget' })]),
  )
  vi.mocked(crmService.listCompanies).mockResolvedValue(pageOf([companyItem('c1', 'Acme Corp')]))
  vi.mocked(opportunityService.listOpportunities).mockResolvedValue(pageOf([dealItem('o1', 'Renewal')]))
  vi.mocked(intelligenceService.getNextActions).mockResolvedValue(
    actionsPageOf([
      nextAction('schedule_meeting', 'company', 'c1', 'Schedule a meeting with Acme Corp'),
      nextAction('update_close_date', 'opportunity', 'o1', 'Update the close date of Renewal'),
    ]),
  )
})

afterEach(() => {
  vi.resetAllMocks()
})

describe('CommandCenterPage', () => {
  it('renders the Revenue Command Center with every section', async () => {
    renderPage()
    expect(screen.getByRole('heading', { level: 1, name: 'Revenue Command Center' })).toBeInTheDocument()
    expect(await screen.findByRole('region', { name: 'Revenue KPIs in EUR' })).toBeInTheDocument()
    expect(screen.getByText('Organization-wide · live')).toBeInTheDocument()
    expect(await screen.findByText('Sales · Proposal')).toBeInTheDocument()
    expect(await screen.findByRole('link', { name: 'Acme' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Lead pipeline by status' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: 'Recent Activity' })).toBeInTheDocument()
    expect(screen.getByText('Planned for Sprint 7')).toBeInTheDocument()
    expect(screen.getByText('Workspace health')).toBeInTheDocument()
  })

  it('defaults to the currency with the most open deals and never mixes currencies', async () => {
    renderPage()
    const kpis = await screen.findByRole('region', { name: 'Revenue KPIs in EUR' })
    expect(within(kpis).getByText(formatExactMoney('100.00', 'EUR'))).toBeInTheDocument()
    expect(within(kpis).queryByText(formatExactMoney('9000.00', 'USD'))).not.toBeInTheDocument()
    // The stage panel requests in an effect after the KPIs render: wait for it.
    await waitFor(() => {
      expect(revenueService.getRevenueByStage).toHaveBeenCalledWith('EUR', expect.any(AbortSignal))
    })
  })

  it('uses the currency from the URL when the organization has it', async () => {
    renderPage(ALL, '/?currency=USD&period=ytd')
    expect(await screen.findByRole('region', { name: 'Revenue KPIs in USD' })).toBeInTheDocument()
    const call = vi.mocked(revenueService.getRevenueSummary).mock.calls[0]?.[0]
    expect(call?.closed_from).toMatch(/^\d{4}-01-01$/) // year to date
  })

  it('keeps the rest of the dashboard working when the revenue API fails', async () => {
    vi.mocked(revenueService.getRevenueSummary).mockRejectedValue(new Error('revenue down'))
    renderPage()
    expect(await screen.findByRole('button', { name: 'Try again' })).toBeInTheDocument()
    expect(await screen.findByText('12')).toBeInTheDocument() // CRM strip still loaded
    expect(screen.getByRole('heading', { name: 'Lead pipeline by status' })).toBeInTheDocument()
    expect(screen.getByText('Workspace health')).toBeInTheDocument()
  })

  it('makes no revenue request without opportunities:read and says why', async () => {
    renderPage(['companies:read', 'leads:read'])
    // Revenue and (since 5.3b) priority opportunities both need opportunities:read;
    // Next actions (5.3c) needs companies + opportunities + signals; buying signals (5.3d) signals:read.
    // Since 5.3e every permission state uses this title: + priority accounts (no priority access)
    // and recent activity (no audit:read).
    expect(await screen.findAllByText('Not available for your role')).toHaveLength(6)
    expect(screen.getByRole('region', { name: 'Revenue overview' })).toHaveTextContent('Not available for your role')
    expect(revenueService.getRevenueSummary).not.toHaveBeenCalled()
    expect(screen.getByText("The organization's activity log is shown to owners and admins.")).toBeInTheDocument() // no audit:read
  })

  it('shows an honest empty state when no deal has a currency', async () => {
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(summaryOf([], 2))
    renderPage()
    expect(await screen.findByText('No opportunities with a currency yet')).toBeInTheDocument()
    expect(screen.getByText(/2 opportunities have no currency/)).toBeInTheDocument()
    expect(revenueService.getRevenueByStage).not.toHaveBeenCalled()
  })

  it('adds the stored priority panels with ONE shared next-actions request (counts only)', async () => {
    renderPage()
    expect(screen.getByRole('heading', { name: 'Priorities' })).toBeInTheDocument()
    expect(screen.getByText('Stored intelligence')).toBeInTheDocument()
    // The priority rows count their suggestions and link to Next actions (5.3c, D1).
    expect(await screen.findByRole('link', { name: '1 suggestion for Acme Corp: see Next actions' })).toHaveAttribute(
      'href',
      '#next-actions',
    )
    expect(await screen.findByRole('link', { name: '1 suggestion for Renewal: see Next actions' })).toBeInTheDocument()
    // Two action requests in all: the shared one (priority rows) and the Next actions page.
    expect(intelligenceService.getNextActions).toHaveBeenCalledTimes(2)
    expect(intelligenceService.getNextActions).toHaveBeenCalledWith({ page_size: 100 }, expect.any(AbortSignal))
    expect(intelligenceService.getNextActions).toHaveBeenCalledWith({ page: 1, page_size: 10 }, expect.any(AbortSignal))
    // The revenue section (5.3a) is still there and still the only "live" one.
    expect(await screen.findByRole('region', { name: 'Revenue KPIs in EUR' })).toBeInTheDocument()
    expect(screen.getAllByText('Organization-wide · live')).toHaveLength(1)
  })

  it('keeps the opportunities panel and revenue working when the accounts list fails', async () => {
    vi.mocked(crmService.listCompanies).mockRejectedValue(new Error('companies down'))
    renderPage()
    expect(await screen.findByRole('link', { name: 'Renewal' })).toBeInTheDocument()
    expect(await screen.findByRole('region', { name: 'Revenue KPIs in EUR' })).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Try again' }).length).toBeGreaterThan(0)
  })

  it('sends no priority or actions requests without the permissions', async () => {
    renderPage(['leads:read'])
    // revenue, accounts, deals, next actions, signals, recent activity (unified titles since 5.3e)
    expect(await screen.findAllByText('Not available for your role')).toHaveLength(6)
    expect(crmService.listCompanies).not.toHaveBeenCalled()
    expect(opportunityService.listOpportunities).not.toHaveBeenCalled()
    expect(intelligenceService.getNextActions).not.toHaveBeenCalled()
  })

  it('with all three read permissions: the priority panels request the stored ranking', async () => {
    renderPage()
    expect(await screen.findByRole('link', { name: 'Renewal' })).toBeInTheDocument()
    expect(crmService.listCompanies).toHaveBeenCalledWith({ sort: 'priority', page_size: 8 }, expect.any(AbortSignal))
    expect(opportunityService.listOpportunities).toHaveBeenCalledWith(
      { sort: 'priority', status: 'open', page_size: 8 },
      expect.any(AbortSignal),
    )
  })

  it('without signals:read: NO priority-sorted request (the API would answer 403), and says why', async () => {
    renderPage(['companies:read', 'opportunities:read', 'leads:read'])
    const accounts = screen.getByRole('region', { name: 'Priority accounts' })
    const deals = screen.getByRole('region', { name: 'Priority opportunities' })
    expect(within(accounts).getByText('Not available for your role')).toBeInTheDocument()
    expect(within(deals).getByText('Not available for your role')).toBeInTheDocument()
    expect(within(accounts).getByText(/companies, opportunities and signals/)).toBeInTheDocument()
    // Revenue (opportunities:read) still loads.
    expect(await screen.findByRole('region', { name: 'Revenue KPIs in EUR' })).toBeInTheDocument()
    expect(crmService.listCompanies).not.toHaveBeenCalled()
    expect(opportunityService.listOpportunities).not.toHaveBeenCalled()
    expect(intelligenceService.getNextActions).not.toHaveBeenCalled()
  })

  it('without opportunities:read: no priority-sorted request either', async () => {
    renderPage(['companies:read', 'signals:read', 'leads:read'])
    const accounts = screen.getByRole('region', { name: 'Priority accounts' })
    expect(within(accounts).getByText('Not available for your role')).toBeInTheDocument()
    const deals = screen.getByRole('region', { name: 'Priority opportunities' })
    expect(within(deals).getByText('Not available for your role')).toBeInTheDocument()
    // Signals (signals:read) still load.
    expect(await screen.findByText('CFO confirmed the 2027 budget')).toBeInTheDocument()
    expect(crmService.listCompanies).not.toHaveBeenCalled()
    expect(opportunityService.listOpportunities).not.toHaveBeenCalled()
    expect(intelligenceService.getNextActions).not.toHaveBeenCalled()
  })

  it('adds the Next actions section (stored suggestions, anchor of the chips) with full details', async () => {
    renderPage()
    const section = screen.getByRole('region', { name: 'Next actions' })
    expect(section).toHaveAttribute('id', 'next-actions')
    expect(within(section).getByText('Stored suggestions')).toBeInTheDocument()
    const list = await within(section).findByRole('list', { name: 'Suggested next actions' })
    expect(within(list).getByText('Schedule a meeting with Acme Corp')).toBeInTheDocument()
    expect(within(list).getByText('Update the close date of Renewal')).toBeInTheDocument()
    // The action text appears ONCE on the page: only in Next actions.
    expect(screen.getAllByText('Schedule a meeting with Acme Corp')).toHaveLength(1)
  })

  it('keeps every other panel working when Next actions fails', async () => {
    vi.mocked(intelligenceService.getNextActions).mockImplementation((params) =>
      params?.page_size === 10
        ? Promise.reject(new Error('actions down'))
        : Promise.resolve(actionsPageOf([nextAction('schedule_meeting', 'company', 'c1', 'Schedule a meeting with Acme Corp')])),
    )
    renderPage()
    const section = screen.getByRole('region', { name: 'Next actions' })
    expect(await within(section).findByRole('button', { name: 'Try again' })).toBeInTheDocument()
    expect(await screen.findByRole('link', { name: '1 suggestion for Acme Corp: see Next actions' })).toBeInTheDocument()
    expect(await screen.findByRole('region', { name: 'Revenue KPIs in EUR' })).toBeInTheDocument()
  })

  it('adds the read-only Buying signals section (newest first, 10 per page)', async () => {
    renderPage()
    const section = screen.getByRole('region', { name: 'Buying signals' })
    expect(within(section).getByText('Recorded & detected signals')).toBeInTheDocument()
    expect(await within(section).findByText('CFO confirmed the 2027 budget')).toBeInTheDocument()
    expect(signalService.listSignals).toHaveBeenCalledWith({ status: 'active', page: 1, page_size: 10 }, expect.any(AbortSignal))
    expect(within(section).queryByRole('button', { name: 'Dismiss' })).not.toBeInTheDocument()
  })

  it('keeps every other panel working when the signals API fails', async () => {
    vi.mocked(signalService.listSignals).mockRejectedValue(new Error('signals down'))
    renderPage()
    const section = screen.getByRole('region', { name: 'Buying signals' })
    expect(await within(section).findByRole('button', { name: 'Try again' })).toBeInTheDocument()
    expect(await screen.findByRole('region', { name: 'Revenue KPIs in EUR' })).toBeInTheDocument()
    expect(await screen.findByRole('link', { name: '1 suggestion for Acme Corp: see Next actions' })).toBeInTheDocument()
    expect(await screen.findByRole('list', { name: 'Suggested next actions' })).toBeInTheDocument()
  })

  it('shows signals with signals:read alone (the priority panels say why they are missing)', async () => {
    renderPage(['signals:read', 'leads:read'])
    const section = screen.getByRole('region', { name: 'Buying signals' })
    expect(await within(section).findByText('CFO confirmed the 2027 budget')).toBeInTheDocument()
    expect(within(section).queryByRole('link', { name: 'Acme Corp' })).not.toBeInTheDocument() // no companies:read
    expect(intelligenceService.getNextActions).not.toHaveBeenCalled()
  })

  it('sends no signals request without signals:read', async () => {
    renderPage(['companies:read', 'opportunities:read', 'leads:read'])
    const section = screen.getByRole('region', { name: 'Buying signals' })
    expect(await within(section).findByText('Not available for your role')).toBeInTheDocument()
    expect(signalService.listSignals).not.toHaveBeenCalled()
  })

  it('has a heading outline: one h1, an h2 per section, h3 panels inside', async () => {
    renderPage()
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1)
    for (const name of ['Revenue overview', 'Priorities', 'Next actions', 'Buying signals', 'Workspace']) {
      expect(screen.getByRole('heading', { level: 2, name })).toBeInTheDocument()
    }
    for (const name of ['Priority accounts', 'Priority opportunities', 'Suggestions', 'Signals', 'Recent Activity']) {
      expect(screen.getByRole('heading', { level: 3, name })).toBeInTheDocument()
    }
    // The loading layout shows the same panel heading; wait for the LOADED panel (its data) first.
    expect(await screen.findByText('Sales · Proposal')).toBeInTheDocument()
    expect(screen.getByRole('heading', { level: 3, name: 'Open pipeline by stage' })).toBeInTheDocument()
    expect(screen.queryByRole('heading', { level: 2, name: 'Priority accounts' })).not.toBeInTheDocument()
  })

  it('announces result counts politely after filter changes', async () => {
    renderPage()
    const suggestions = await screen.findByText('2 suggestions')
    expect(suggestions).toHaveAttribute('aria-live', 'polite')
    expect(await screen.findByText('1 active signal')).toHaveAttribute('aria-live', 'polite')
  })

  it('requests the member list ONCE with members:read, and never without it', async () => {
    const { unmount } = renderPage([...ALL, 'members:read'])
    expect(await screen.findByText('CFO confirmed the 2027 budget')).toBeInTheDocument()
    await screen.findByRole('list', { name: 'Suggested next actions' })
    await waitFor(() => {
      expect(organizationService.listMembers).toHaveBeenCalledTimes(1)
    })
    unmount()
    vi.mocked(organizationService.listMembers).mockClear()
    renderPage()
    expect(await screen.findByText('CFO confirmed the 2027 budget')).toBeInTheDocument()
    await screen.findByRole('list', { name: 'Suggested next actions' })
    expect(organizationService.listMembers).not.toHaveBeenCalled()
  })

  it('tablet layout: priority panels side by side from md; workspace panels 2 equal (md), 2/3 + 1/3 (lg)', async () => {
    renderPage()
    const accounts = screen.getByRole('region', { name: 'Priority accounts' })
    const deals = screen.getByRole('region', { name: 'Priority opportunities' })
    // PanelBoundary adds no wrapper, so both panels are direct cells of the same grid.
    const prioritiesGrid = accounts.parentElement
    expect(prioritiesGrid).toBe(deals.parentElement)
    expect(prioritiesGrid).toHaveClass('grid', 'grid-cols-1', 'md:grid-cols-2')
    expect(prioritiesGrid).not.toHaveClass('lg:grid-cols-2')

    const metrics = screen.getByRole('region', { name: 'Workspace metrics' })
    expect(metrics).toHaveClass('grid-cols-1', 'sm:grid-cols-2', 'lg:grid-cols-4')
    const leads = screen.getByRole('region', { name: 'Lead pipeline by status' })
    const ai = screen.getByRole('region', { name: 'AI Intelligence' })
    expect(leads.parentElement).toBe(ai.parentElement)
    expect(leads.parentElement).toHaveClass('grid', 'grid-cols-1', 'md:grid-cols-2', 'lg:grid-cols-3')
    expect(leads).toHaveClass('lg:col-span-2')
    await screen.findByRole('region', { name: 'Revenue KPIs in EUR' })
  })

  it('workspace counts are "—" while loading and after a failure, never a 0; then the real counts', async () => {
    let fail: (error: Error) => void = () => undefined
    vi.mocked(crmService.getDashboardSummary).mockReturnValueOnce(
      new Promise((_done, reject) => {
        fail = reject
      }),
    )
    renderPage()
    const metrics = screen.getByRole('region', { name: 'Workspace metrics' })
    expect(within(metrics).getAllByText('—')).toHaveLength(4)
    expect(within(metrics).getAllByText('Loading…')).toHaveLength(4)
    expect(metrics).not.toHaveTextContent(/\d/)

    fail(new Error('down'))
    expect(await within(metrics).findAllByText('Not available')).toHaveLength(4)
    expect(within(metrics).getAllByText('—')).toHaveLength(4)
    expect(metrics).not.toHaveTextContent(/\d/)

    await userEvent.click(screen.getByRole('button', { name: 'Try again' }))
    expect(await within(metrics).findByText('12')).toBeInTheDocument()
    expect(within(metrics).queryByText('—')).not.toBeInTheDocument()
  })

  it('a real count of 0 is still shown as 0', async () => {
    vi.mocked(crmService.getDashboardSummary).mockResolvedValue({ ...DASHBOARD, contacts_total: 0 })
    renderPage()
    const metrics = screen.getByRole('region', { name: 'Workspace metrics' })
    expect(await within(metrics).findByText('0')).toBeInTheDocument()
  })
})

const ORG_A = membership({ organization_id: 'org-a', organization_name: 'Org A', permissions: ALL })
const ORG_B = membership({ membership_id: 'membership-2', organization_id: 'org-b', organization_name: 'Org B', permissions: ALL })

function LocationProbe() {
  const location = useLocation()
  return <output data-testid="search">{location.search}</output>
}

function tree(active: MembershipSummary) {
  const auth = makeAuth({ memberships: [ORG_A, ORG_B], activeOrganization: active })
  return (
    <AuthContext value={auth}>
      <BackendHealthContext value={HEALTH}>
        <CommandCenterPage />
        <LocationProbe />
      </BackendHealthContext>
    </AuthContext>
  )
}

describe('CommandCenterPage organization switch', () => {
  function renderSwitchable(path: string) {
    return render(<MemoryRouter initialEntries={[path]}>{tree(ORG_A)}</MemoryRouter>)
  }

  it('drops the previous organization at once, reloads everything and resets the Next actions filters', async () => {
    const { rerender } = renderSwitchable(
      '/?currency=EUR&actions_category=signals&actions_owner=3bdda8cc-7619-4df7-ab60-a7aa517fea1c&actions_page=2&signals_type=funding&signals_page=3',
    )
    expect(await screen.findByText('12')).toBeInTheDocument() // Org A's companies
    expect((await screen.findAllByText('Acme Corp', { selector: 'a' })).length).toBeGreaterThan(0)
    await waitFor(() => {
      expect(intelligenceService.getNextActions).toHaveBeenCalledWith(
        { page: 2, page_size: 10, code: ['review_signal'], owner_user_id: '3bdda8cc-7619-4df7-ab60-a7aa517fea1c' },
        expect.any(AbortSignal),
      )
    })
    expect(await screen.findByText('CFO confirmed the 2027 budget')).toBeInTheDocument()
    expect(signalService.listSignals).toHaveBeenCalledWith(
      { status: 'active', page: 3, page_size: 10, signal_type: 'funding' },
      expect.any(AbortSignal),
    )

    // Org B's requests stay pending: nothing of Org A may remain meanwhile.
    vi.mocked(crmService.getDashboardSummary).mockReturnValue(new Promise(() => undefined))
    vi.mocked(crmService.listCompanies).mockReturnValue(new Promise(() => undefined))
    vi.mocked(intelligenceService.getNextActions).mockClear()
    vi.mocked(intelligenceService.getNextActions).mockReturnValue(new Promise(() => undefined))
    vi.mocked(signalService.listSignals).mockReturnValue(new Promise(() => undefined))
    rerender(<MemoryRouter initialEntries={['/']}>{tree(ORG_B)}</MemoryRouter>)

    await waitFor(() => {
      expect(screen.queryByText('12')).not.toBeInTheDocument()
    })
    expect(screen.queryAllByText('Acme Corp', { selector: 'a' })).toHaveLength(0)
    expect(screen.queryByText('Schedule a meeting with Acme Corp')).not.toBeInTheDocument()
    expect(screen.queryByText('CFO confirmed the 2027 budget')).not.toBeInTheDocument()
    expect(screen.getByText(/Org B/)).toBeInTheDocument()
    // Filters and page reset (the revenue currency is not a Next actions filter).
    await waitFor(() => {
      expect(screen.getByTestId('search')).toHaveTextContent('?currency=EUR')
    })
    expect(screen.getByTestId('search')).not.toHaveTextContent('actions_')
    expect(screen.getByTestId('search')).not.toHaveTextContent('signals_')
    // Org B's signals are requested from scratch, unfiltered (active, page 1).
    await waitFor(() => {
      expect(signalService.listSignals).toHaveBeenLastCalledWith(
        { status: 'active', page: 1, page_size: 10 },
        expect.any(AbortSignal),
      )
    })
    // Org B's Next actions page is requested from scratch, unfiltered.
    await waitFor(() => {
      expect(intelligenceService.getNextActions).toHaveBeenCalledWith({ page: 1, page_size: 10 }, expect.any(AbortSignal))
    })
    expect(intelligenceService.getNextActions).not.toHaveBeenCalledWith(
      expect.objectContaining({ code: ['review_signal'] }),
      expect.any(AbortSignal),
    )
  })

  it('reloads the new organization when no Next actions filter is set', async () => {
    const { rerender } = renderSwitchable('/')
    expect(await screen.findByText('12')).toBeInTheDocument()
    vi.mocked(crmService.getDashboardSummary).mockResolvedValue({ ...DASHBOARD, companies_total: 77 })
    rerender(<MemoryRouter initialEntries={['/']}>{tree(ORG_B)}</MemoryRouter>)
    expect(await screen.findByText('77')).toBeInTheDocument()
    expect(screen.queryByText('12')).not.toBeInTheDocument()
    expect(crmService.getDashboardSummary).toHaveBeenCalledTimes(2)
  })
})
