import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { indexActions } from '../../lib/priorityActions'
import * as crmService from '../../services/crmService'
import * as intelligenceService from '../../services/intelligenceService'
import * as organizationService from '../../services/organizationService'
import { actionsPageOf, companyItem, nextAction, pageOf, storedPriority } from '../../test/priorityFixtures'
import { renderWithAuth } from '../../test/renderWithAuth'
import type { Member } from '../../types/api'
import { PriorityAccountsPanel } from './PriorityAccountsPanel'
import type { SharedActions } from './priorityPanelParts'

vi.mock('../../services/crmService')
vi.mock('../../services/intelligenceService')
vi.mock('../../services/organizationService')

/** The n-th rendered row (fails clearly instead of asserting a type). */
function row(list: HTMLElement[], index: number): HTMLElement {
  const element = list[index]
  if (!element) throw new Error(`missing row ${String(index)}`)
  return element
}

function shared(overrides: Partial<SharedActions> = {}): SharedActions {
  return { enabled: true, index: null, error: null, reload: vi.fn(), ...overrides }
}

// The page's ONE member list, passed down (the panel never fetches members itself).
const MEMBERS: Member[] = [
  {
    membership_id: 'm1',
    user_id: 'u1',
    email: 'ada@example.com',
    first_name: 'Ada',
    last_name: 'Lovelace',
    role: 'owner',
    status: 'active',
    joined_at: null,
    created_at: '2026-11-01T00:00:00Z',
  },
]

afterEach(() => {
  vi.resetAllMocks()
})

describe('PriorityAccountsPanel', () => {
  it('lists accounts in the API order with links, owners and stored metrics', async () => {
    vi.mocked(crmService.listCompanies).mockResolvedValue(
      pageOf([
        companyItem('c1', 'Acme', { owner_user_id: 'u1' }),
        companyItem('c2', 'Beta', { priority: storedPriority('dirty', { tier: 'P2' }) }),
        companyItem('c3', 'New Co', { priority: storedPriority('pending') }),
      ]),
    )
    renderWithAuth(<PriorityAccountsPanel actions={shared()} canPriority members={MEMBERS} />)
    const items = await screen.findAllByRole('listitem')
    expect(items.map((li) => within(li).getAllByRole('link')[0]?.textContent)).toEqual(['Acme', 'Beta', 'New Co'])
    expect(screen.getByRole('link', { name: 'Acme' })).toHaveAttribute('href', '/companies/c1')
    expect(await screen.findByText('Owner Ada Lovelace')).toBeInTheDocument()
    expect(within(row(items, 1)).getByText('Updating')).toBeInTheDocument() // dirty: labelled
    expect(within(row(items, 2)).getByText('Not computed yet')).toBeInTheDocument()
    expect(within(row(items, 2)).queryByText(/^P[123]$/)).not.toBeInTheDocument()
    expect(crmService.listCompanies).toHaveBeenCalledWith({ sort: 'priority', page_size: 8 }, expect.any(AbortSignal))
  })

  it('counts ONLY company-level actions on account rows, with a chip to Next actions (no action text)', async () => {
    vi.mocked(crmService.listCompanies).mockResolvedValue(
      pageOf([companyItem('c1', 'Acme'), companyItem('c2', 'Beta')]),
    )
    const index = indexActions(
      actionsPageOf([
        nextAction('schedule_meeting', 'company', 'c1', 'Schedule a meeting with Acme'),
        nextAction('assign_owner', 'company', 'c1', 'Assign an owner to Acme'),
        nextAction('update_close_date', 'opportunity', 'o1', 'Update the close date of Renewal'),
      ]),
    )
    renderWithAuth(<PriorityAccountsPanel actions={shared({ index })} canPriority members={MEMBERS} />)
    const chip = await screen.findByRole('link', { name: '2 suggestions for Acme: see Next actions' })
    expect(chip).toHaveAttribute('href', '#next-actions')
    // The details live only in Next actions: no action text here, deal actions not counted.
    expect(screen.queryByText('Schedule a meeting with Acme')).not.toBeInTheDocument()
    expect(screen.queryByText('Update the close date of Renewal')).not.toBeInTheDocument()
    // No chip (and no "0") for a row without listed suggestions.
    const rows = screen.getAllByRole('listitem')
    expect(within(row(rows, 1)).queryByText(/suggestion/)).not.toBeInTheDocument()
  })

  it('never implies "no suggestions" when the actions page is incomplete', async () => {
    vi.mocked(crmService.listCompanies).mockResolvedValue(pageOf([companyItem('c1', 'Acme')]))
    const index = indexActions(actionsPageOf([], 250))
    renderWithAuth(<PriorityAccountsPanel actions={shared({ index })} canPriority members={MEMBERS} />)
    expect(await screen.findByText(/counts come from the first 0 of 250; a row without one here may still have suggestions/)).toBeInTheDocument()
  })

  it('explains when priorities are not computed yet', async () => {
    vi.mocked(crmService.listCompanies).mockResolvedValue(
      pageOf([companyItem('c1', 'Acme', { priority: storedPriority('missing') })]),
    )
    renderWithAuth(<PriorityAccountsPanel actions={shared()} canPriority members={MEMBERS} />)
    expect(await screen.findByText(/Priorities are not computed yet/)).toBeInTheDocument()
  })

  it('without priority access: NO request (the API would answer 403) and says which access is needed', () => {
    renderWithAuth(<PriorityAccountsPanel actions={shared({ enabled: false })} canPriority={false} members={MEMBERS} />)
    expect(screen.getByText('Not available for your role')).toBeInTheDocument()
    expect(screen.getByText(/need read access to companies, opportunities and signals/)).toBeInTheDocument()
    expect(crmService.listCompanies).not.toHaveBeenCalled()
    expect(organizationService.listMembers).not.toHaveBeenCalled()
    expect(screen.queryByRole('link', { name: 'View all by priority' })).not.toBeInTheDocument()
    expect(screen.queryByText('Why?')).not.toBeInTheDocument()
  })

  it('opens "Why?" with a LIVE evaluation fetched only on demand', async () => {
    vi.mocked(crmService.listCompanies).mockResolvedValue(pageOf([companyItem('c1', 'Acme')]))
    vi.mocked(intelligenceService.getCompanyPriority).mockResolvedValue({
      company_id: 'c1',
      name: 'Acme',
      model_version: 'priority-v1',
      evaluated_at: '2026-12-01T09:00:00Z',
      tier: 'P1',
      urgency: {
        level: 'now',
        notes: [],
        reasons: [
          {
            code: 'close_date_overdue',
            dimension: 'urgency',
            level: 'now',
            text: 'Renewal: close date passed 10 days ago',
            evidence: [{ type: 'opportunity', id: 'o1', field: 'expected_close_date', value: '2026-11-21' }],
            observed_at: null,
            source: null,
            signal_type: null,
            contributes: true,
            incomplete: [],
          },
        ],
      },
      importance: { level: 'high', notes: [], reasons: [] },
      engagement: {
        level: 'medium',
        score: 62,
        rising: false,
        possibly_stale: false,
        floor: false,
        reasons: [],
        notes: [],
        fresh: null,
      },
      confidence: { level: 'high', notes: [] },
      actions: [],
      latest_fact_at: null,
      opportunities: [],
    })
    renderWithAuth(<PriorityAccountsPanel actions={shared()} canPriority members={MEMBERS} />)
    await screen.findByRole('link', { name: 'Acme' })
    expect(intelligenceService.getCompanyPriority).not.toHaveBeenCalled()
    await userEvent.click(screen.getByText('Why?'))
    expect(await screen.findByText('Renewal: close date passed 10 days ago')).toBeInTheDocument()
    expect(screen.getByText('Live evaluation')).toBeInTheDocument()
    expect(screen.getByText('expected close date: 2026-11-21')).toBeInTheDocument()
    expect(intelligenceService.getCompanyPriority).toHaveBeenCalledTimes(1)
  })

  it('shows an error with a working retry, and an empty state', async () => {
    vi.mocked(crmService.listCompanies)
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValueOnce(pageOf([]))
    renderWithAuth(<PriorityAccountsPanel actions={shared()} canPriority members={MEMBERS} />)
    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('No companies yet')).toBeInTheDocument()
  })

  it('while loading, reserves eight priority-row placeholders (the number of rows shown)', () => {
    vi.mocked(crmService.listCompanies).mockReturnValue(new Promise(() => undefined))
    renderWithAuth(<PriorityAccountsPanel actions={shared()} canPriority members={MEMBERS} />)
    const loading = screen.getByRole('status', { name: 'Loading priority accounts…' })
    expect(within(loading).getAllByTestId('priority-row-placeholder')).toHaveLength(8)
    expect(crmService.listCompanies).toHaveBeenCalledTimes(1)
  })
})
