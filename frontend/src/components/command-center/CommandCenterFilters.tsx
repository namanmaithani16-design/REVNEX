import { useCommandCenterFilters } from '../../hooks/useCommandCenterFilters'
import { PERIOD_OPTIONS } from '../../lib/revenuePeriod'
import { SelectField } from '../ui/Field'

/**
 * Currency and won / lost period for the revenue overview, kept in the URL.
 * Only the organization's own currencies are offered (from the revenue API),
 * one at a time: amounts are never combined across currencies.
 */
export function CommandCenterFilters({
  currencies,
  currency,
  loading = false,
}: {
  /** Supported currencies (from GET /revenue/summary), in display order. */
  currencies: readonly string[]
  /** The currency currently displayed. */
  currency: string | null
  /** The revenue summary is still loading: the currency field's space is reserved (CLS). */
  loading?: boolean
}) {
  const { filters, setFilters } = useCommandCenterFilters()
  return (
    <div className="flex flex-wrap items-end gap-3">
      {loading && currency === null && (
        // Same size as the currency field (label + 38px control) but NOT a control:
        // no currency is offered before the supported ones are known.
        <div aria-hidden="true" data-testid="currency-placeholder" className="w-28">
          <div className="mb-1.5 h-5 text-sm font-medium text-slate-300">Currency</div>
          <div className="h-[38px] animate-pulse rounded-lg border border-navy-600 bg-navy-950/60" />
        </div>
      )}
      {currency !== null && currencies.length > 0 && (
        <div className="w-28">
          <SelectField
            label="Currency"
            value={currency}
            onChange={(value: string) => {
              setFilters({ currency: value })
            }}
            options={[...currencies].sort().map((code) => ({ value: code, label: code }))}
          />
        </div>
      )}
      <div className="w-44">
        <SelectField
          label="Won / lost period"
          value={filters.period}
          onChange={(value: string) => {
            setFilters({ period: value as (typeof filters)['period'] })
          }}
          options={PERIOD_OPTIONS}
        />
      </div>
    </div>
  )
}
