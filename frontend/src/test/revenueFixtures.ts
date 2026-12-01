/** Test-only revenue fixtures (never used by production code). */
import type { CurrencyRevenue, PipelineByStage, RevenueByCompany, RevenueSummary } from '../types/api'

export function currencyRow(code: string, overrides: Partial<CurrencyRevenue> = {}): CurrencyRevenue {
  return {
    currency: code,
    open: { count: 6, amount: '3007.40', without_amount: 1 },
    weighted_open: {
      amount: '500.10',
      included_count: 3,
      excluded_missing_probability: 2,
      excluded_missing_amount: 1,
    },
    won: { count: 3, amount: '1200.00', without_amount: 0, without_close_date: 0 },
    lost: { count: 1, amount: '9500.00', without_amount: 0, without_close_date: 0 },
    ...overrides,
  }
}

export function summaryOf(rows: CurrencyRevenue[], unknownOpen = 0): RevenueSummary {
  return {
    currencies: rows,
    unknown_currency: {
      open: { count: unknownOpen, with_amount: 0 },
      won: { count: 0, with_amount: 0, without_close_date: 0 },
      lost: { count: 0, with_amount: 0, without_close_date: 0 },
    },
    period: { closed_from: null, closed_to: null },
    company_id: null,
    totals_note: 'Amounts are grouped by currency and never added across currencies.',
  }
}

export function stagesOf(items: PipelineByStage['items'], truncated = false): PipelineByStage {
  return { items, truncated, totals_note: 'note' }
}

export function companiesOf(currency: string): RevenueByCompany {
  return {
    currency,
    status: 'open',
    period: { closed_from: null, closed_to: null },
    items: [{ company_id: 'c1', company_name: 'Acme', count: 2, amount: '2000.00', without_amount: 0 }],
    total: 1,
    page: 1,
    page_size: 5,
    without_company: { count: 0, amount: '0' },
  }
}
