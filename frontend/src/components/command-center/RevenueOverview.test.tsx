import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { formatExactMoney } from '../../lib/labels'
import * as revenueService from '../../services/revenueService'
import { renderWithAuth } from '../../test/renderWithAuth'
import { companiesOf, currencyRow, stagesOf, summaryOf } from '../../test/revenueFixtures'
import type { RevenueSummary } from '../../types/api'
import { RevenueOverview } from './RevenueOverview'

vi.mock('../../services/revenueService')

const SUMMARY = summaryOf([currencyRow('EUR', { open: { count: 7, amount: '100.00', without_amount: 0 } })])

/** The summary request stays pending until `resolve` is called. */
function pendingSummary() {
  let resolve: (value: RevenueSummary) => void = () => undefined
  vi.mocked(revenueService.getRevenueSummary).mockReturnValue(
    new Promise<RevenueSummary>((done) => {
      resolve = done
    }),
  )
  return (value: RevenueSummary) => {
    resolve(value)
  }
}

/** A promise settled by the test. */
function deferred<T>() {
  let resolve: (value: T) => void = () => undefined
  let reject: (error: Error) => void = () => undefined
  const promise = new Promise<T>((done, fail) => {
    resolve = done
    reject = fail
  })
  return { promise, resolve, reject }
}

/** The panel <section> that a heading names (Panel renders section > header > heading). */
function panelOf(heading: HTMLElement): HTMLElement {
  const panel = heading.closest('section')
  if (!panel) throw new Error('heading is not inside a panel')
  return panel
}

beforeEach(() => {
  vi.mocked(revenueService.getRevenueByStage).mockResolvedValue(
    stagesOf([{ pipeline: 'Sales', stage: 'Proposal', currency: 'EUR', count: 7, with_amount: 7, amount: '100.00' }]),
  )
  vi.mocked(revenueService.getRevenueByCompany).mockImplementation((filters) => Promise.resolve(companiesOf(filters.currency)))
})

afterEach(() => {
  vi.resetAllMocks()
})

describe('RevenueOverview loading layout (CLS)', () => {
  it('reserves the loaded layout: 4 KPI cards, both panels with row placeholders, the footnote', () => {
    pendingSummary()
    renderWithAuth(<RevenueOverview />)
    const loading = screen.getByRole('status', { name: 'Loading revenue…' })
    expect(within(loading).getAllByTestId('kpi-placeholder')).toHaveLength(4)
    const pipeline = panelOf(within(loading).getByRole('heading', { level: 3, name: 'Open pipeline by stage' }))
    const companies = panelOf(within(loading).getByRole('heading', { level: 3, name: 'Top companies by open pipeline' }))
    expect(within(pipeline).getAllByTestId('stage-placeholder')).toHaveLength(4)
    expect(within(companies).getAllByTestId('company-placeholder')).toHaveLength(5)
    expect(within(loading).getByTestId('footnote-placeholder')).toBeInTheDocument()
    // No numbers or names are shown while loading (nothing that could pass for data).
    expect(loading).not.toHaveTextContent(/\d/)
  })

  it('uses the SAME responsive grids as the loaded content (1 / 2 / 4 KPI columns; 2+1 panel columns)', async () => {
    const resolve = pendingSummary()
    renderWithAuth(<RevenueOverview />)
    const placeholderKpis = screen.getByTestId('kpi-grid-placeholder')
    const loading = screen.getByRole('status', { name: 'Loading revenue…' })
    const placeholderPipeline = panelOf(within(loading).getByRole('heading', { name: 'Open pipeline by stage' }))
    const kpiGridClasses = placeholderKpis.className
    const panelGridClasses = placeholderPipeline.parentElement?.className
    const pipelineClasses = placeholderPipeline.className

    resolve(SUMMARY)
    const kpis = await screen.findByRole('region', { name: 'Revenue KPIs in EUR' })
    expect(kpis.className).toBe(kpiGridClasses)
    expect(within(kpis).getAllByRole('article')).toHaveLength(4) // 4 placeholders -> 4 cards
    const pipeline = panelOf(screen.getByRole('heading', { name: 'Open pipeline by stage' }))
    expect(pipeline.className).toBe(pipelineClasses) // incl. lg:col-span-2
    expect(pipeline.parentElement?.className).toBe(panelGridClasses)
    expect(screen.queryByRole('status', { name: 'Loading revenue…' })).not.toBeInTheDocument()
  })

  it('reserves the currency field without offering a currency before the supported ones are known', async () => {
    const resolve = pendingSummary()
    renderWithAuth(<RevenueOverview />)
    expect(screen.getByTestId('currency-placeholder')).toHaveAttribute('aria-hidden', 'true')
    expect(screen.queryByRole('combobox', { name: 'Currency' })).not.toBeInTheDocument()
    expect(screen.getByRole('combobox', { name: 'Won / lost period' })).toBeInTheDocument()

    resolve(SUMMARY)
    expect(await screen.findByRole('combobox', { name: 'Currency' })).toHaveValue('EUR')
    expect(screen.queryByTestId('currency-placeholder')).not.toBeInTheDocument()
  })

  it('makes no extra request while loading: one summary, the stage / company requests only after it', async () => {
    const resolve = pendingSummary()
    renderWithAuth(<RevenueOverview />)
    expect(revenueService.getRevenueSummary).toHaveBeenCalledTimes(1)
    expect(revenueService.getRevenueByStage).not.toHaveBeenCalled()
    expect(revenueService.getRevenueByCompany).not.toHaveBeenCalled()

    resolve(SUMMARY)
    await screen.findByText('Sales · Proposal')
    await waitFor(() => {
      expect(revenueService.getRevenueByCompany).toHaveBeenCalledTimes(1)
    })
    expect(revenueService.getRevenueSummary).toHaveBeenCalledTimes(1)
    expect(revenueService.getRevenueByStage).toHaveBeenCalledTimes(1)
  })

  it('keeps the error state (retry) and the empty state, without placeholders', async () => {
    vi.mocked(revenueService.getRevenueSummary).mockRejectedValueOnce(new Error('down'))
    const { unmount } = renderWithAuth(<RevenueOverview />)
    expect(await screen.findByRole('button', { name: 'Try again' })).toBeInTheDocument()
    expect(screen.queryByTestId('kpi-placeholder')).not.toBeInTheDocument()
    expect(screen.queryByTestId('currency-placeholder')).not.toBeInTheDocument()
    unmount()

    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(summaryOf([], 0))
    renderWithAuth(<RevenueOverview />)
    expect(await screen.findByText('No opportunities with a currency yet')).toBeInTheDocument()
    expect(screen.queryByTestId('kpi-placeholder')).not.toBeInTheDocument()
    expect(screen.queryByTestId('currency-placeholder')).not.toBeInTheDocument()
    expect(screen.queryByRole('combobox', { name: 'Currency' })).not.toBeInTheDocument()
  })

  it('responsive contract: KPI cards 1 / 2 (sm) / 4 (lg); panels 2 equal (md), then 2/3 + 1/3 (lg)', async () => {
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(SUMMARY)
    renderWithAuth(<RevenueOverview />)
    const kpis = await screen.findByRole('region', { name: 'Revenue KPIs in EUR' })
    expect(kpis).toHaveClass('grid', 'grid-cols-1', 'sm:grid-cols-2', 'lg:grid-cols-4')
    expect(kpis).not.toHaveClass('xl:grid-cols-4') // tablets (1024-1279) have the full width since the drawer change
    const pipeline = panelOf(await screen.findByRole('heading', { name: 'Open pipeline by stage' }))
    const companies = panelOf(screen.getByRole('heading', { name: 'Top companies by open pipeline' }))
    expect(pipeline.parentElement).toBe(companies.parentElement)
    // grid-cols-1 = minmax(0, 1fr): without it a long name widens the page on phones.
    expect(pipeline.parentElement).toHaveClass('grid', 'grid-cols-1', 'md:grid-cols-2', 'lg:grid-cols-3')
    expect(pipeline).toHaveClass('lg:col-span-2') // 2/3 from lg only: equal halves on tablets
    expect(pipeline).not.toHaveClass('md:col-span-2')
  })
})

describe('RevenueOverview never shows figures under another selection', () => {
  const WON_90D = '111111.00'
  const WON_YTD = '222222.00'
  const withWon = (amount: string) =>
    summaryOf([
      currencyRow('USD', { open: { count: 9, amount: '9000.00', without_amount: 0 }, won: { count: 3, amount, without_amount: 0, without_close_date: 0 } }),
      currencyRow('EUR', { open: { count: 1, amount: '500.00', without_amount: 0 } }),
    ])
  const money = (amount: string) => formatExactMoney(amount, 'USD')

  async function renderLoaded() {
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(withWon(WON_90D))
    renderWithAuth(<RevenueOverview />)
    expect(await screen.findByText(money(WON_90D))).toBeInTheDocument()
    await screen.findByRole('link', { name: 'Acme' })
  }

  it('period change: placeholders (no figures) until the new period answers', async () => {
    await renderLoaded()
    const next = deferred<RevenueSummary>()
    vi.mocked(revenueService.getRevenueSummary).mockReturnValue(next.promise)
    await userEvent.selectOptions(screen.getByLabelText('Won / lost period'), 'ytd')

    expect(screen.getByRole('status', { name: 'Loading revenue figures…' })).toBeInTheDocument()
    expect(screen.getAllByTestId('kpi-placeholder')).toHaveLength(4)
    expect(screen.queryByText(money(WON_90D))).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: /Revenue KPIs/ })).not.toBeInTheDocument()
    expect(screen.queryByText(/Year to date/, { selector: 'article *' })).not.toBeInTheDocument()

    next.resolve(withWon(WON_YTD))
    expect(await screen.findByText(money(WON_YTD))).toBeInTheDocument()
    expect(screen.getByText('3 deals · Year to date')).toBeInTheDocument()
    expect(screen.queryByTestId('kpi-placeholder')).not.toBeInTheDocument()
  })

  it('period change that FAILS: an error with retry, never the previous figures', async () => {
    await renderLoaded()
    const next = deferred<RevenueSummary>()
    vi.mocked(revenueService.getRevenueSummary).mockReturnValue(next.promise)
    await userEvent.selectOptions(screen.getByLabelText('Won / lost period'), 'ytd')
    next.reject(new Error('down'))

    const retry = await screen.findByRole('button', { name: 'Try again' })
    expect(screen.queryByText(money(WON_90D))).not.toBeInTheDocument()
    expect(screen.queryByRole('region', { name: /Revenue KPIs/ })).not.toBeInTheDocument()
    expect(screen.queryByTestId('kpi-placeholder')).not.toBeInTheDocument()

    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(withWon(WON_YTD))
    await userEvent.click(retry)
    expect(await screen.findByText(money(WON_YTD))).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Try again' })).not.toBeInTheDocument()
  })

  it('quick period changes: a late answer for the earlier period is ignored', async () => {
    await renderLoaded()
    const ytd = deferred<RevenueSummary>()
    const all = deferred<RevenueSummary>()
    vi.mocked(revenueService.getRevenueSummary).mockReturnValueOnce(ytd.promise).mockReturnValueOnce(all.promise)
    await userEvent.selectOptions(screen.getByLabelText('Won / lost period'), 'ytd')
    await userEvent.selectOptions(screen.getByLabelText('Won / lost period'), 'all')
    ytd.resolve(withWon(WON_YTD))
    await Promise.resolve()
    expect(screen.queryByText(money(WON_YTD))).not.toBeInTheDocument()
    all.resolve(withWon('333333.00'))
    expect(await screen.findByText(money('333333.00'))).toBeInTheDocument()
    expect(screen.queryByText(money(WON_YTD))).not.toBeInTheDocument()
  })

  it('a period change keeps the period-independent panels without requesting them again', async () => {
    await renderLoaded()
    vi.mocked(revenueService.getRevenueSummary).mockResolvedValue(withWon(WON_YTD))
    await userEvent.selectOptions(screen.getByLabelText('Won / lost period'), 'ytd')
    expect(await screen.findByText(money(WON_YTD))).toBeInTheDocument()
    expect(revenueService.getRevenueByStage).toHaveBeenCalledTimes(1)
    expect(revenueService.getRevenueByCompany).toHaveBeenCalledTimes(1)
  })

  it('currency change: both panels show placeholders, never the old currency or a false "no pipeline"', async () => {
    await renderLoaded()
    expect(screen.getByText(formatExactMoney('2000.00', 'USD'))).toBeInTheDocument()
    const stages = deferred<ReturnType<typeof stagesOf>>()
    const companies = deferred<ReturnType<typeof companiesOf>>()
    vi.mocked(revenueService.getRevenueByStage).mockReturnValue(stages.promise)
    vi.mocked(revenueService.getRevenueByCompany).mockReturnValue(companies.promise)
    await userEvent.selectOptions(screen.getByLabelText('Currency'), 'EUR')

    expect(screen.getByRole('status', { name: 'Loading companies…' })).toBeInTheDocument()
    expect(screen.getByRole('status', { name: 'Loading pipeline by stage…' })).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Acme' })).not.toBeInTheDocument()
    expect(screen.queryByText(formatExactMoney('2000.00', 'EUR'))).not.toBeInTheDocument() // dollars relabelled as euros
    expect(screen.queryByText(/No open EUR pipeline/)).not.toBeInTheDocument()

    companies.resolve(companiesOf('EUR'))
    stages.resolve(stagesOf([]))
    expect(await screen.findByText(formatExactMoney('2000.00', 'EUR'))).toBeInTheDocument()
    expect(await screen.findByText('No open EUR pipeline')).toBeInTheDocument() // now it is the answer
  })

  it('currency change that FAILS: each panel shows its own error, no old amounts', async () => {
    await renderLoaded()
    vi.mocked(revenueService.getRevenueByStage).mockRejectedValue(new Error('down'))
    vi.mocked(revenueService.getRevenueByCompany).mockRejectedValue(new Error('down'))
    await userEvent.selectOptions(screen.getByLabelText('Currency'), 'EUR')
    expect(await screen.findAllByRole('button', { name: 'Try again' })).toHaveLength(2)
    expect(screen.queryByRole('link', { name: 'Acme' })).not.toBeInTheDocument()
    expect(screen.queryByText(/No open EUR pipeline/)).not.toBeInTheDocument()
    expect(screen.getByRole('region', { name: 'Revenue KPIs in EUR' })).toBeInTheDocument() // KPIs are unaffected
  })
})
