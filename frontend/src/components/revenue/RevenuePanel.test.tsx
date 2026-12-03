import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { useState } from 'react'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { formatExactMoney } from '../../lib/labels'
import { periodDates } from '../../lib/revenuePeriod'
import * as revenueService from '../../services/revenueService'
import { renderWithAuth } from '../../test/renderWithAuth'
import type { CurrencyRevenue, RevenueByCompany, RevenueSummary } from '../../types/api'
import { RevenuePanel } from './RevenuePanel'

vi.mock('../../services/revenueService')

function currency(code: string, overrides: Partial<CurrencyRevenue> = {}): CurrencyRevenue {
  return {
    currency: code,
    open: { count: 6, amount: '3007.40', without_amount: 1 },
    weighted_open: { amount: '500.10', included_count: 3, excluded_missing_probability: 2, excluded_missing_amount: 1 },
    won: { count: 2, amount: '0.30', without_amount: 0, without_close_date: 0 },
    lost: { count: 1, amount: '9500.00', without_amount: 0, without_close_date: 0 },
    ...overrides,
  }
}

const NOTE = 'Amounts are grouped by currency and never added across currencies.'
const NONE = { count: 0, with_amount: 0 }

function summary(overrides: Partial<RevenueSummary> = {}): RevenueSummary {
  return {
    currencies: [
      currency('EUR', {
        open: { count: 1, amount: '500.00', without_amount: 0 },
        weighted_open: { amount: '500.00', included_count: 1, excluded_missing_probability: 0, excluded_missing_amount: 0 },
        won: { count: 0, amount: '0.00', without_amount: 0, without_close_date: 0 },
        lost: { count: 0, amount: '0.00', without_amount: 0, without_close_date: 0 },
      }),
      currency('USD'),
    ],
    unknown_currency: { open: NONE, won: { ...NONE, without_close_date: 0 }, lost: { ...NONE, without_close_date: 0 } },
    period: { closed_from: null, closed_to: null },
    company_id: null,
    totals_note: NOTE,
    ...overrides,
  }
}

const TOP: RevenueByCompany = {
  currency: 'EUR',
  status: 'open',
  period: { closed_from: null, closed_to: null },
  items: [{ company_id: 'c1', company_name: 'Acme', count: 1, amount: '500.00', without_amount: 0 }],
  total: 1,
  page: 1,
  page_size: 5,
  without_company: { count: 0, amount: '0.00' },
}

beforeEach(() => {
  vi.mocked(revenueService.getRevenueSummary).mockReset()
  vi.mocked(revenueService.getRevenueByCompany).mockReset()
})

describe('formatExactMoney', () => {
  it('formats the decimal string exactly, never through a float', () => {
    expect(formatExactMoney('3007.40', 'USD')).toBe('$3,007.40')
    expect(formatExactMoney('9999999999999999.99', 'USD')).toBe('$9,999,999,999,999,999.99')
    expect(formatExactMoney('500.00', 'EUR')).toBe('€500.00')
    expect(formatExactMoney('not-a-number', 'USD')).toBe('not-a-number USD')
  })
})

describe('periodDates', () => {
  it('builds inclusive local calendar dates', () => {
    const today = new Date(2026, 10, 29)
    expect(periodDates('all', today)).toEqual({})
    expect(periodDates('ytd', today)).toEqual({ closed_from: '2026-01-01', closed_to: '2026-11-29' })
    expect(periodDates('90d', today)).toEqual({ closed_from: '2026-09-01', closed_to: '2026-11-29' })
  })
})

describe('RevenuePanel', () => {
  it('shows each currency separately with exact amounts and weighted coverage', async () => {
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(summary())
    renderWithAuth(<RevenuePanel />)
    const usd = await screen.findByRole('region', { name: 'Revenue in USD' })
    expect(within(usd).getByText('$3,007.40')).toBeInTheDocument()
    expect(within(usd).getByText('6 open opportunities · 1 without amount')).toBeInTheDocument()
    expect(within(usd).getByText('$500.10')).toBeInTheDocument()
    expect(
      within(usd).getByText('3 of 6 open included (excluded: 2 without probability, 1 without amount)'),
    ).toBeInTheDocument()
    expect(within(usd).getByText('$0.30')).toBeInTheDocument()
    expect(within(usd).getByText('$9,500.00')).toBeInTheDocument()
    const eur = screen.getByRole('region', { name: 'Revenue in EUR' })
    expect(within(eur).getAllByText('€500.00')).toHaveLength(2)
    // No cross-currency total anywhere (3007.40 + 500.00 would be 3,507.40).
    expect(screen.queryByText(/3,507\.40/)).not.toBeInTheDocument()
    expect(screen.getByText(NOTE)).toBeInTheDocument()
    expect(screen.queryByRole('note')).not.toBeInTheDocument()
  })

  it('reports opportunities without a currency without summing them', async () => {
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(
      summary({
        unknown_currency: {
          open: { count: 12, with_amount: 11 },
          won: { count: 2, with_amount: 2, without_close_date: 1 },
          lost: { count: 0, with_amount: 0, without_close_date: 0 },
        },
      }),
    )
    renderWithAuth(<RevenuePanel />)
    expect(await screen.findByRole('note')).toHaveTextContent(
      '14 opportunities have no currency (12 open, 2 won, 0 lost). They are counted here but never added to any total, and no currency is assumed.',
    )
  })

  it('sends the won/lost period and the company filter', async () => {
    const user = userEvent.setup()
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(summary())
    renderWithAuth(<RevenuePanel companyId="c1" />)
    await screen.findByRole('region', { name: 'Revenue in USD' })
    expect(revenueService.getRevenueSummary).toHaveBeenLastCalledWith({ company_id: 'c1' }, expect.any(AbortSignal))
    await user.selectOptions(screen.getByLabelText('Won / lost period'), 'ytd')
    await waitFor(() => {
      expect(revenueService.getRevenueSummary).toHaveBeenLastCalledWith(
        { ...periodDates('ytd'), company_id: 'c1' },
        expect.any(AbortSignal),
      )
    })
    expect(revenueService.getRevenueByCompany).not.toHaveBeenCalled() // only on the Overview
  })

  it('explains won deals without a close date when a period is selected', async () => {
    const user = userEvent.setup()
    const usd = currency('USD', { won: { count: 1, amount: '400.00', without_amount: 0, without_close_date: 2 } })
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(summary({ currencies: [usd] }))
    renderWithAuth(<RevenuePanel />)
    expect(await screen.findByText('1 won deal · 2 opportunities without close date included')).toBeInTheDocument()
    await user.selectOptions(screen.getByLabelText('Won / lost period'), '90d')
    expect(await screen.findByText('1 won deal · 2 opportunities without close date excluded')).toBeInTheDocument()
  })

  it('lists top companies for one currency at a time', async () => {
    const user = userEvent.setup()
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(summary())
    vi.mocked(revenueService.getRevenueByCompany).mockResolvedValue(TOP)
    renderWithAuth(<RevenuePanel showTopCompanies />)
    expect(await screen.findByRole('link', { name: 'Acme' })).toHaveAttribute('href', '/companies/c1')
    expect(revenueService.getRevenueByCompany).toHaveBeenLastCalledWith(
      { currency: 'EUR', status: 'open', page_size: 5 },
      expect.any(AbortSignal),
    )
    await user.selectOptions(screen.getByLabelText('Currency'), 'USD')
    await waitFor(() => {
      expect(revenueService.getRevenueByCompany).toHaveBeenLastCalledWith(
        { currency: 'USD', status: 'open', page_size: 5 },
        expect.any(AbortSignal),
      )
    })
  })

  it('shows an honest empty state', async () => {
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(summary({ currencies: [] }))
    renderWithAuth(<RevenuePanel showTopCompanies />)
    expect(await screen.findByText(/No opportunities yet/)).toBeInTheDocument()
    expect(revenueService.getRevenueByCompany).not.toHaveBeenCalled()
  })
})

describe('RevenuePanel never shows figures under another selection', () => {
  function pending<T>() {
    let resolve: (value: T) => void = () => undefined
    const promise = new Promise<T>((done) => {
      resolve = done
    })
    return { promise, resolve }
  }

  it('top companies: a currency change never relabels the old amounts', async () => {
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(summary())
    vi.mocked(revenueService.getRevenueByCompany).mockResolvedValue(TOP)
    renderWithAuth(<RevenuePanel showTopCompanies />)
    expect(await screen.findByRole('link', { name: 'Acme' })).toBeInTheDocument()
    const next = pending<RevenueByCompany>()
    vi.mocked(revenueService.getRevenueByCompany).mockReturnValue(next.promise)
    await userEvent.selectOptions(screen.getByLabelText('Currency'), 'USD')
    expect(screen.getByRole('status', { name: 'Loading companies…' })).toBeInTheDocument()
    expect(screen.queryByText(formatExactMoney('500.00', 'USD'))).not.toBeInTheDocument()
    next.resolve({ ...TOP, currency: 'USD', items: [{ company_id: 'c2', company_name: 'Beta', count: 1, amount: '7.00', without_amount: 0 }] })
    expect(await screen.findByRole('link', { name: 'Beta' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Acme' })).not.toBeInTheDocument()
  })

  it('a period change shows no figures until the new period answers (the picker stays)', async () => {
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(summary())
    renderWithAuth(<RevenuePanel />)
    expect(await screen.findByRole('region', { name: 'Revenue in USD' })).toBeInTheDocument()
    const next = pending<RevenueSummary>()
    vi.mocked(revenueService.getRevenueSummary).mockReturnValue(next.promise)
    await userEvent.selectOptions(screen.getByLabelText('Won / lost period'), '90d')
    expect(screen.getByLabelText('Won / lost period')).toHaveValue('90d')
    expect(screen.queryByRole('region', { name: /Revenue in/ })).not.toBeInTheDocument()
    next.resolve(summary())
    expect(await screen.findByRole('region', { name: 'Revenue in USD' })).toBeInTheDocument()
  })

  it('another company shows no figures of the previous one', async () => {
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(summary())
    const { unmount } = renderWithAuth(<CompanySwitcher />)
    expect(await screen.findByRole('region', { name: 'Revenue in USD' })).toBeInTheDocument()
    vi.mocked(revenueService.getRevenueSummary).mockReturnValue(new Promise(() => undefined))
    await userEvent.click(screen.getByRole('button', { name: 'Next company' }))
    expect(screen.queryByRole('region', { name: /Revenue in/ })).not.toBeInTheDocument()
    unmount()
  })
})

function CompanySwitcher() {
  const [id, setId] = useState('c1')
  return (
    <>
      <button
        type="button"
        onClick={() => {
          setId('c2')
        }}
      >
        Next company
      </button>
      <RevenuePanel companyId={id} />
    </>
  )
}
