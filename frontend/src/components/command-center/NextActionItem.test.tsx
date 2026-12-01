import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import * as intelligenceService from '../../services/intelligenceService'
import { nextAction } from '../../test/priorityFixtures'
import { renderWithAuth } from '../../test/renderWithAuth'
import type { NextAction } from '../../types/api'
import { NextActionItem } from './NextActionItem'

vi.mock('../../services/intelligenceService')

afterEach(() => {
  vi.resetAllMocks()
})

function renderItem(action: NextAction) {
  return renderWithAuth(
    <ul>
      <NextActionItem action={action} />
    </ul>,
  )
}

const DEAL_ACTION = nextAction('update_close_date', 'opportunity', 'o1', 'Update the expected close date of Renewal', 'current', {
  company_name: 'Acme',
  opportunity_name: 'Renewal',
  reason: 'The close date (2026-11-21) passed 10 days ago while the deal is still open',
  evidence: [
    { type: 'opportunity', id: 'o1', field: 'expected_close_date', value: '2026-11-21' },
    { type: 'signal', id: 's1', field: null, value: null },
  ],
})

describe('NextActionItem', () => {
  it('shows the stored suggestion exactly: category, text, reason, records, tier, urgency, source', () => {
    renderItem(DEAL_ACTION)
    expect(screen.getByText('Deal hygiene')).toBeInTheDocument()
    expect(screen.getByText('Update the expected close date of Renewal')).toBeInTheDocument()
    expect(screen.getByText(/passed 10 days ago/)).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Acme' })).toHaveAttribute('href', '/companies/c1')
    expect(screen.getByText('Renewal')).toBeInTheDocument() // the deal: text, there is no deal page
    expect(screen.getByText('P1')).toBeInTheDocument()
    expect(screen.getByText('Act now')).toBeInTheDocument()
    expect(screen.getByText('· From account priority')).toBeInTheDocument()
    expect(screen.getByText('Up to date')).toBeInTheDocument()
    // A suggestion only: nothing to complete, dismiss or execute.
    expect(screen.queryByRole('button')).not.toBeInTheDocument()
    expect(screen.queryByRole('checkbox')).not.toBeInTheDocument()
  })

  it('lists the evidence as returned (field: value, or only the record type)', async () => {
    renderItem(DEAL_ACTION)
    await userEvent.click(screen.getByText('Evidence (2)'))
    const evidence = screen.getByRole('list', { name: /Evidence for/ })
    expect(within(evidence).getByText('expected close date: 2026-11-21')).toBeInTheDocument()
    expect(within(evidence).getByText('signal record')).toBeInTheDocument()
  })

  it('labels stale sources and a failing refresh separately', () => {
    renderItem(
      nextAction('schedule_meeting', 'company', 'c1', 'Schedule a meeting', 'expired', {
        source: {
          type: 'company',
          tier: 'P2',
          urgency: 'soon',
          freshness: 'expired',
          refresh_failing: true,
          evaluated_at: '2026-11-29T00:00:00Z',
          valid_until: '2026-11-30T00:00:00Z',
        },
      }),
    )
    expect(screen.getByText('Engagement')).toBeInTheDocument()
    expect(screen.getByText('Out of date')).toBeInTheDocument()
    expect(screen.getByText('Refresh failing')).toBeInTheDocument()
    expect(screen.queryByText('Up to date')).not.toBeInTheDocument()
    expect(screen.queryByText(/Evidence/)).not.toBeInTheDocument() // none returned, none shown
  })

  it('shows a deal without a company with no link, and explains it live from the deal', async () => {
    vi.mocked(intelligenceService.getOpportunityPriority).mockReturnValue(new Promise(() => undefined))
    renderItem(
      nextAction('link_company', 'opportunity', 'o9', 'Link Loose deal to a company', 'dirty', {
        company_id: null,
        opportunity_name: 'Loose deal',
        source: {
          type: 'opportunity',
          tier: 'P3',
          urgency: 'later',
          freshness: 'dirty',
          refresh_failing: false,
          evaluated_at: '2026-12-01T00:00:00Z',
          valid_until: '2026-12-02T00:00:00Z',
        },
      }),
    )
    expect(screen.getByText('Orphan · no company')).toBeInTheDocument()
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
    expect(screen.getByText('· From deal priority')).toBeInTheDocument()
    expect(screen.getByText('Updating')).toBeInTheDocument()
    expect(intelligenceService.getOpportunityPriority).not.toHaveBeenCalled()
    await userEvent.click(screen.getByText('Why? (live)'))
    expect(intelligenceService.getOpportunityPriority).toHaveBeenCalledWith('o9', expect.any(AbortSignal))
  })

  it('explains a company-sourced action live from its COMPANY, and names an unnamed company honestly', async () => {
    vi.mocked(intelligenceService.getCompanyPriority).mockReturnValue(new Promise(() => undefined))
    renderItem(nextAction('update_close_date', 'opportunity', 'o1', 'Update the close date', 'current', { company_name: null }))
    expect(screen.getByRole('link', { name: 'View company' })).toHaveAttribute('href', '/companies/c1')
    await userEvent.click(screen.getByText('Why? (live)'))
    expect(intelligenceService.getCompanyPriority).toHaveBeenCalledWith('c1', expect.any(AbortSignal))
    expect(intelligenceService.getOpportunityPriority).not.toHaveBeenCalled()
  })

  it('labels a category this build does not know as "Other"', () => {
    renderItem({ ...DEAL_ACTION, category: 'future_category' as NextAction['category'] })
    expect(screen.getByText('Other')).toBeInTheDocument()
  })
})
