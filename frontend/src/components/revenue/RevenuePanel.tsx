import { useCallback, useState } from 'react'
import { Link } from 'react-router'

import { useApiQuery } from '../../hooks/useApiQuery'
import { formatExactMoney, plural } from '../../lib/labels'
import { PERIOD_OPTIONS, periodDates, type RevenuePeriodKey } from '../../lib/revenuePeriod'
import { getRevenueByCompany, getRevenueSummary } from '../../services/revenueService'
import type { CurrencyRevenue, RevenueSummary } from '../../types/api'
import { ErrorState } from '../crm/ListStates'
import { SelectField } from '../ui/Field'
import { CompanyListSkeleton } from '../command-center/LayoutSkeletons'
import { LoadingBlock } from '../ui/Spinner'

/** "1 opportunity" / "3 open opportunities" (plural() only appends an s). */
function opportunities(count: number, prefix = ''): string {
  return `${String(count)} ${prefix}${count === 1 ? 'opportunity' : 'opportunities'}`
}

function Row({ label, value, detail }: { label: string; value: string; detail?: string | null }) {
  return (
    <div className="flex items-start justify-between gap-3 py-1.5">
      <dt className="text-slate-400">{label}</dt>
      <dd className="text-right">
        <span className="font-medium text-slate-100">{value}</span>
        {detail && <span className="block text-xs text-slate-500">{detail}</span>}
      </dd>
    </div>
  )
}

function CurrencyBlock({ row, periodApplied }: { row: CurrencyRevenue; periodApplied: boolean }) {
  const { currency, open, weighted_open: weighted, won, lost } = row
  const money = (amount: string) => formatExactMoney(amount, currency)
  const excluded = [
    weighted.excluded_missing_probability > 0 ? `${String(weighted.excluded_missing_probability)} without probability` : null,
    weighted.excluded_missing_amount > 0 ? `${String(weighted.excluded_missing_amount)} without amount` : null,
  ].filter(Boolean)
  const noDate = (count: number) =>
    count > 0 ? `${opportunities(count)} without close date ${periodApplied ? 'excluded' : 'included'}` : null
  return (
    <section aria-label={`Revenue in ${currency}`} className="rounded-lg border border-navy-700 p-3">
      <h3 className="mb-1 text-xs font-semibold tracking-wide text-slate-500 uppercase">{currency}</h3>
      <dl className="divide-y divide-navy-700/60 text-sm">
        <Row
          label="Open pipeline"
          value={money(open.amount)}
          detail={[opportunities(open.count, 'open '), open.without_amount > 0 ? `${String(open.without_amount)} without amount` : null]
            .filter(Boolean)
            .join(' · ')}
        />
        <Row
          label="Weighted pipeline"
          value={money(weighted.amount)}
          detail={`${String(weighted.included_count)} of ${String(open.count)} open included${excluded.length > 0 ? ` (excluded: ${excluded.join(', ')})` : ''}`}
        />
        <Row label="Won revenue" value={money(won.amount)} detail={[plural(won.count, 'won deal'), noDate(won.without_close_date)].filter(Boolean).join(' · ')} />
        <Row label="Lost value" value={money(lost.amount)} detail={[plural(lost.count, 'lost deal'), noDate(lost.without_close_date)].filter(Boolean).join(' · ')} />
      </dl>
    </section>
  )
}

function UnknownCurrencyNotice({ summary }: { summary: RevenueSummary }) {
  const { open, won, lost } = summary.unknown_currency
  const total = open.count + won.count + lost.count
  if (total === 0) return null
  return (
    <p role="note" className="rounded-lg bg-amber-500/10 p-3 text-xs leading-relaxed text-amber-200 ring-1 ring-inset ring-amber-500/20">
      {opportunities(total)} {total === 1 ? 'has' : 'have'} no currency ({String(open.count)} open,{' '}
      {String(won.count)} won, {String(lost.count)} lost). They are counted here but never added to any total, and no
      currency is assumed.
    </p>
  )
}

interface TopCompaniesProps {
  currency: string
  filters: { closed_from?: string; closed_to?: string }
}

/**
 * Top companies by pipeline in ONE currency (also used by the Revenue Command
 * Center). Keyed by what it shows: another currency or period starts from
 * placeholders, so an amount is never formatted in another currency.
 */
export function TopCompanies({ currency, filters }: TopCompaniesProps) {
  const key = [currency, filters.closed_from ?? '', filters.closed_to ?? ''].join('|')
  return <TopCompaniesList key={key} currency={currency} filters={filters} />
}

function TopCompaniesList({ currency, filters }: TopCompaniesProps) {
  const { data, error, reload } = useApiQuery(
    useCallback(
      (signal: AbortSignal) => getRevenueByCompany({ currency, status: 'open', page_size: 5, ...filters }, signal),
      [currency, filters],
    ),
  )
  if (error !== null) return <ErrorState error={error} onRetry={reload} />
  // Five row-shaped placeholders, the shape of the loaded list (no layout jump).
  if (!data) return <CompanyListSkeleton />
  if (data.items.length === 0 && data.without_company.count === 0) {
    return <p className="text-sm text-slate-500">No open {currency} pipeline.</p>
  }
  return (
    <div className="text-sm">
      <ol className="space-y-1">
        {data.items.map((row) => (
          <li key={row.company_id} className="flex items-center justify-between gap-2">
            <Link to={`/companies/${row.company_id}`} className="truncate text-slate-200 hover:text-blue-300">
              {row.company_name}
            </Link>
            <span className="shrink-0 text-slate-300">{formatExactMoney(row.amount, currency)}</span>
          </li>
        ))}
      </ol>
      {data.without_company.count > 0 && (
        <p className="mt-2 text-xs text-slate-500">
          Not linked to a company: {opportunities(data.without_company.count)},{' '}
          {formatExactMoney(data.without_company.amount, currency)}
        </p>
      )}
    </div>
  )
}

/**
 * Revenue intelligence (Sprint 4D-1): per-currency open, weighted, won and lost
 * figures from the organization's opportunities. Never a cross-currency total.
 */
export function RevenuePanel({ companyId, showTopCompanies = false }: { companyId?: string; showTopCompanies?: boolean }) {
  const [period, setPeriod] = useState<RevenuePeriodKey>('all')
  const [topCurrency, setTopCurrency] = useState<string | null>(null)
  const [filters, setFilters] = useState(() => periodDates('all'))
  const { data, error, isLoading, reload } = useApiQuery(
    useCallback((signal: AbortSignal) => getRevenueSummary({ ...filters, company_id: companyId }, signal), [filters, companyId]),
  )

  if (error !== null) return <ErrorState error={error} onRetry={reload} />
  if (!data) return <LoadingBlock label="Loading revenue…" />

  const unknownTotal = data.unknown_currency.open.count + data.unknown_currency.won.count + data.unknown_currency.lost.count
  const empty = data.currencies.length === 0 && unknownTotal === 0
  const periodApplied = period !== 'all'
  const currencies = data.currencies.map((row) => row.currency)
  const selected = topCurrency !== null && currencies.includes(topCurrency) ? topCurrency : (currencies[0] ?? null)

  return (
    <div className="space-y-4">
      <div className="w-44">
        <SelectField
          label="Won / lost period"
          value={period}
          onChange={(value: string) => {
            const key = value as RevenuePeriodKey
            setPeriod(key)
            setFilters(periodDates(key))
          }}
          options={PERIOD_OPTIONS}
        />
      </div>
      {/* While another period (or company) loads, `data` is the PREVIOUS answer: show no figures. */}
      {isLoading ? (
        <LoadingBlock label="Loading revenue…" />
      ) : empty ? (
        <p className="text-sm text-slate-500">No opportunities yet. Revenue figures appear here once deals are added or synced.</p>
      ) : (
        <>
          <div className="grid gap-3 sm:grid-cols-2">
            {data.currencies.map((row) => (
              <CurrencyBlock key={row.currency} row={row} periodApplied={periodApplied} />
            ))}
          </div>
          <UnknownCurrencyNotice summary={data} />
          {showTopCompanies && selected !== null && (
            <div>
              <div className="mb-2 flex items-end justify-between gap-3">
                <h3 className="text-xs font-semibold tracking-wide text-slate-500 uppercase">Top companies by open pipeline</h3>
                {currencies.length > 1 && (
                  <div className="w-28">
                    <SelectField
                      label="Currency"
                      value={selected}
                      onChange={setTopCurrency}
                      options={currencies.map((code) => ({ value: code, label: code }))}
                    />
                  </div>
                )}
              </div>
              <TopCompanies currency={selected} filters={filters} />
            </div>
          )}
        </>
      )}
      <p className="text-xs text-slate-500">{data.totals_note}</p>
    </div>
  )
}
