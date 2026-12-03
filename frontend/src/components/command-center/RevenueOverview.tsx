import { Banknote } from 'lucide-react'
import { useCallback, useMemo } from 'react'

import { useApiQuery } from '../../hooks/useApiQuery'
import { useCommandCenterFilters } from '../../hooks/useCommandCenterFilters'
import { closedPeriodParams, PERIOD_SCOPE_NOTE, resolveCurrency } from '../../lib/commandCenterFilters'
import { orderCurrenciesByOpenCount } from '../../lib/revenueOverview'
import { PERIOD_OPTIONS } from '../../lib/revenuePeriod'
import { getRevenueSummary } from '../../services/revenueService'
import type { RevenueSummary } from '../../types/api'
import { ErrorState } from '../crm/ListStates'
import { Badge } from '../ui/Badge'
import { EmptyState } from '../ui/EmptyState'
import { Panel } from '../ui/Panel'
import { CommandCenterFilters } from './CommandCenterFilters'
import { PanelBoundary } from './PanelBoundary'
import { RevenueKpisLoading, RevenueOverviewSkeleton } from './LayoutSkeletons'
import { PipelineByStagePanel } from './PipelineByStagePanel'
import { RevenueKpis } from './RevenueKpis'
import { TopCompaniesPanel } from './TopCompaniesPanel'

function UnknownCurrencyNote({ summary }: { summary: RevenueSummary }) {
  const { open, won, lost } = summary.unknown_currency
  const total = open.count + won.count + lost.count
  if (total === 0) return null
  return (
    <p role="note" className="text-xs text-amber-200">
      {String(total)} {total === 1 ? 'opportunity has' : 'opportunities have'} no currency ({String(open.count)} open,{' '}
      {String(won.count)} won, {String(lost.count)} lost): counted, but never added to any amount.
    </p>
  )
}

/**
 * Revenue overview of the Command Center (Sprint 5.3a): LIVE, organization-wide
 * figures for ONE currency at a time (GET /revenue/summary, /by-stage,
 * /by-company). Never an amount across currencies.
 */
export function RevenueOverview() {
  const { filters } = useCommandCenterFilters()
  const closed = useMemo(() => closedPeriodParams(filters.period), [filters.period])
  const { data, error, isLoading, reload } = useApiQuery(
    useCallback((signal: AbortSignal) => getRevenueSummary(closed, signal), [closed]),
  )
  // `data` may still be the PREVIOUS period's answer (while loading, or after a
  // failure). It only tells which currencies exist; every figure comes from
  // `current`, so no amount is ever shown under another period's label.
  const current = !isLoading && error === null ? data : null
  const periodLabel = PERIOD_OPTIONS.find((option) => option.value === filters.period)?.label ?? ''

  const ordered = data ? orderCurrenciesByOpenCount(data) : []
  const currency = resolveCurrency(filters.currency, ordered)
  const row = current?.currencies.find((entry) => entry.currency === currency) ?? null

  return (
    <section aria-labelledby="revenue-overview" className="space-y-4">
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div>
          <h2 id="revenue-overview" className="flex items-center gap-2 text-base font-semibold text-white">
            <Banknote aria-hidden="true" className="size-4 text-blue-400" />
            Revenue overview
          </h2>
          <p className="mt-1 flex flex-wrap items-center gap-2 text-xs text-slate-400">
            <Badge tone="info">Organization-wide · live</Badge>
            {currency !== null && <span>All amounts in {currency}; currencies are never combined.</span>}
          </p>
        </div>
        <CommandCenterFilters currencies={ordered} currency={currency} loading={error === null && !data} />
      </div>

      {error !== null && (
        <Panel headingLevel={3} title="Revenue" icon={Banknote}>
          <ErrorState error={error} onRetry={reload} />
        </Panel>
      )}
      {/* Same layout as the loaded overview (KPI cards, both panels, footnote), so the
          sections below do not move when the data arrives (CLS). */}
      {isLoading && currency === null && <RevenueOverviewSkeleton />}
      {isLoading && currency !== null && <RevenueKpisLoading />}
      {current && row === null && (
        <Panel headingLevel={3} title="Revenue" icon={Banknote}>
          <EmptyState
            icon={Banknote}
            title="No opportunities with a currency yet"
            description="Revenue figures appear here once deals with an amount and a currency are added or synced."
          />
          <UnknownCurrencyNote summary={current} />
        </Panel>
      )}
      {current && row !== null && (
        <>
          <PanelBoundary title="Revenue KPIs">
            <RevenueKpis row={row} periodLabel={periodLabel} />
          </PanelBoundary>
          <UnknownCurrencyNote summary={current} />
        </>
      )}
      {/* Open pipeline does not depend on the period: these panels stay (and do not
          request again) while the figures above load or after they failed. */}
      {data && currency !== null && (
        <>
          <div className="grid grid-cols-1 gap-6 md:grid-cols-2 lg:grid-cols-3">
            <PanelBoundary title="Open pipeline by stage">
              <PipelineByStagePanel currency={currency} />
            </PanelBoundary>
            <PanelBoundary title="Top companies">
              <TopCompaniesPanel currency={currency} />
            </PanelBoundary>
          </div>
          <p className="text-xs text-slate-400">
            {PERIOD_SCOPE_NOTE} {data.totals_note}
          </p>
        </>
      )}
    </section>
  )
}
