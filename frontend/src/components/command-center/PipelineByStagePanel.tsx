import { Layers } from 'lucide-react'
import { useCallback } from 'react'

import { useApiQuery } from '../../hooks/useApiQuery'
import { formatExactMoney, plural } from '../../lib/labels'
import { stageLabel } from '../../lib/revenueOverview'
import { getRevenueByStage } from '../../services/revenueService'
import { ErrorState } from '../crm/ListStates'
import { BarList } from '../ui/BarList'
import { EmptyState } from '../ui/EmptyState'
import { Panel } from '../ui/Panel'
import { StageListSkeleton } from './LayoutSkeletons'

/** Open pipeline by pipeline / stage label, for ONE currency (GET /revenue/by-stage). */
export function PipelineByStagePanel({ currency }: { currency: string }) {
  return (
    <Panel headingLevel={3} title="Open pipeline by stage" icon={Layers} className="lg:col-span-2">
      {/* Keyed by currency: another currency starts from placeholders, never from the
          previous currency's answer (which would read "No open … pipeline"). */}
      <StageList key={currency} currency={currency} />
    </Panel>
  )
}

function StageList({ currency }: { currency: string }) {
  const { data, error, reload } = useApiQuery(
    useCallback((signal: AbortSignal) => getRevenueByStage(currency, signal), [currency]),
  )
  return (
    <>
      {error !== null && <ErrorState error={error} onRetry={reload} />}
      {error === null && !data && <StageListSkeleton />}
      {data && (
        <>
          <BarList
            label={`Open pipeline by stage in ${currency}`}
            empty={
              <EmptyState
                icon={Layers}
                title={`No open ${currency} pipeline`}
                description="Open opportunities in this currency are grouped here by stage."
              />
            }
            items={data.items
              .filter((row) => row.currency === currency)
              .map((row) => ({
                key: `${row.pipeline ?? ''}|${row.stage ?? ''}`,
                label: stageLabel(row),
                // Bar length only; the exact amount is always shown as text.
                value: row.amount === null ? 0 : Number(row.amount),
                display:
                  row.with_amount > 0 && row.amount !== null
                    ? [
                        formatExactMoney(row.amount, currency),
                        plural(row.count, 'deal'),
                        row.with_amount < row.count ? `${String(row.count - row.with_amount)} without amount` : null,
                      ]
                        .filter(Boolean)
                        .join(' · ')
                    : `${plural(row.count, 'deal')}, no amount`,
              }))}
          />
          {data.truncated && (
            <p role="note" className="mt-3 text-xs text-amber-200">
              Only the largest stages are listed; the KPIs above include every open deal.
            </p>
          )}
          <p className="mt-3 text-xs text-slate-400">Stage labels are shown as stored; they have no order.</p>
        </>
      )}
    </>
  )
}
