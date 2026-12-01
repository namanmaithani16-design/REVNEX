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
}: {
  /** Supported currencies (from GET /revenue/summary), in display order. */
  currencies: readonly string[]
  /** The currency currently displayed. */
  currency: string | null
}) {
  const { filters, setFilters } = useCommandCenterFilters()
  return (
    <div className="flex flex-wrap items-end gap-3">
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
