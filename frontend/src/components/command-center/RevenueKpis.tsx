import { Banknote, Percent, Scale, Trophy } from 'lucide-react'

import { formatExactMoney, plural } from '../../lib/labels'
import { winRate } from '../../lib/revenueOverview'
import type { CurrencyRevenue } from '../../types/api'
import { StatCard } from '../ui/StatCard'

function deals(count: number): string {
  return plural(count, 'deal')
}

/**
 * The revenue KPIs of ONE currency (never a cross-currency total). Open and
 * weighted pipeline are "as of today"; won, lost and the win rate follow the
 * selected won / lost period (`periodLabel`).
 */
export function RevenueKpis({ row, periodLabel }: { row: CurrencyRevenue; periodLabel: string }) {
  const { currency, open, weighted_open: weighted, won, lost } = row
  const money = (amount: string) => formatExactMoney(amount, currency)
  const excluded = weighted.excluded_missing_probability + weighted.excluded_missing_amount
  const rate = winRate(won.count, lost.count)
  return (
    <section aria-label={`Revenue KPIs in ${currency}`} className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
      <StatCard
        label="Open pipeline"
        value={money(open.amount)}
        icon={Banknote}
        hint={[
          plural(open.count, 'open deal'),
          open.without_amount > 0 ? `${String(open.without_amount)} without amount` : null,
          'as of today',
        ]
          .filter(Boolean)
          .join(' · ')}
      />
      <StatCard
        label="Weighted pipeline"
        value={money(weighted.amount)}
        icon={Scale}
        hint={`Amount × probability of ${deals(weighted.included_count)} · as of today`}
        footer={
          excluded > 0
            ? `Excluded: ${[
                weighted.excluded_missing_probability > 0
                  ? `${String(weighted.excluded_missing_probability)} without probability`
                  : null,
                weighted.excluded_missing_amount > 0 ? `${String(weighted.excluded_missing_amount)} without amount` : null,
              ]
                .filter(Boolean)
                .join(', ')}`
            : undefined
        }
      />
      <StatCard
        label="Won"
        value={money(won.amount)}
        icon={Trophy}
        hint={`${deals(won.count)} · ${periodLabel}`}
        footer={`Lost: ${money(lost.amount)} (${deals(lost.count)})`}
      />
      <StatCard
        label="Win rate"
        value={rate === null ? '—' : `${String(rate)}%`}
        icon={Percent}
        hint={
          rate === null
            ? `No won or lost deals · ${periodLabel}`
            : `${String(won.count)} won of ${deals(won.count + lost.count)} closed · ${periodLabel}`
        }
        footer="By number of deals, not amount"
      />
    </section>
  )
}
