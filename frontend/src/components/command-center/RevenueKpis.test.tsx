import { render, screen, within } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { formatExactMoney } from '../../lib/labels'
import { currencyRow } from '../../test/revenueFixtures'
import { RevenueKpis } from './RevenueKpis'

function card(label: string): HTMLElement {
  const heading = screen.getByRole('heading', { name: label })
  const article = heading.closest('article')
  if (!article) throw new Error(`no card for ${label}`)
  return article
}

describe('RevenueKpis', () => {
  it('shows exact amounts of ONE currency only', () => {
    render(<RevenueKpis row={currencyRow('EUR')} periodLabel="Last 90 days" />)
    expect(screen.getByRole('region', { name: 'Revenue KPIs in EUR' })).toBeInTheDocument()
    expect(within(card('Open pipeline')).getByText(formatExactMoney('3007.40', 'EUR'))).toBeInTheDocument()
    expect(within(card('Weighted pipeline')).getByText(formatExactMoney('500.10', 'EUR'))).toBeInTheDocument()
    expect(within(card('Won')).getByText(formatExactMoney('1200.00', 'EUR'))).toBeInTheDocument()
    expect(within(card('Won')).getByText(`Lost: ${formatExactMoney('9500.00', 'EUR')} (1 deal)`)).toBeInTheDocument()
    // Nothing in another currency is rendered.
    expect(screen.queryByText(/US\$|\$/)).not.toBeInTheDocument()
  })

  it('labels open / weighted as of today and won / win rate with the period', () => {
    render(<RevenueKpis row={currencyRow('USD')} periodLabel="Year to date" />)
    expect(within(card('Open pipeline')).getByText('6 open deals · 1 without amount · as of today')).toBeInTheDocument()
    expect(within(card('Weighted pipeline')).getByText(/as of today$/)).toBeInTheDocument()
    expect(
      within(card('Weighted pipeline')).getByText('Excluded: 2 without probability, 1 without amount'),
    ).toBeInTheDocument()
    expect(within(card('Won')).getByText('3 deals · Year to date')).toBeInTheDocument()
    expect(within(card('Win rate')).getByText('75%')).toBeInTheDocument()
    expect(within(card('Win rate')).getByText('3 won of 4 deals closed · Year to date')).toBeInTheDocument()
    expect(within(card('Win rate')).getByText('By number of deals, not amount')).toBeInTheDocument()
    expect(within(card('Open pipeline')).queryByText(/Year to date/)).not.toBeInTheDocument()
  })

  it('shows — for the win rate when no deal closed', () => {
    const row = currencyRow('USD', {
      won: { count: 0, amount: '0.00', without_amount: 0, without_close_date: 0 },
      lost: { count: 0, amount: '0.00', without_amount: 0, without_close_date: 0 },
    })
    render(<RevenueKpis row={row} periodLabel="Last 90 days" />)
    expect(within(card('Win rate')).getByText('—')).toBeInTheDocument()
    expect(within(card('Win rate')).getByText('No won or lost deals · Last 90 days')).toBeInTheDocument()
  })

  it('has no exclusion footer when every open deal counts', () => {
    const row = currencyRow('USD', {
      weighted_open: { amount: '1.00', included_count: 6, excluded_missing_probability: 0, excluded_missing_amount: 0 },
    })
    render(<RevenueKpis row={row} periodLabel="All time" />)
    expect(within(card('Weighted pipeline')).queryByText(/Excluded/)).not.toBeInTheDocument()
  })
})
