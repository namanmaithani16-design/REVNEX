/**
 * Revenue Command Center filters (Sprint 5), kept in the URL query string.
 *
 * * `currency`: ONE currency code. Money is never added across currencies, so
 *   every monetary figure on the dashboard is shown for exactly one currency.
 *   The URL value is only checked for its SHAPE (three letters). Whether a code
 *   is SUPPORTED is decided by the revenue API: the supported codes are exactly
 *   the currencies `GET /revenue/summary` returns for the organization (the
 *   backend validates codes by format only, so no static ISO list is assumed).
 * * `period`: the WON / LOST reporting period (filters actual close dates).
 *   It never applies to the open pipeline, which is always "as of now".
 */
import type { RevenueSummary } from '../types/api'
import { PERIOD_OPTIONS, periodDates, type RevenuePeriodKey } from './revenuePeriod'

export const CURRENCY_PARAM = 'currency'
export const PERIOD_PARAM = 'period'

const CURRENCY_PATTERN = /^[A-Z]{3}$/
const PERIOD_KEYS = new Set<string>(PERIOD_OPTIONS.map((option) => option.value))

export interface CommandCenterFilters {
  /** Requested currency; null = not chosen (the page picks one). */
  currency: string | null
  /** Won / lost reporting period. */
  period: RevenuePeriodKey
}

export const DEFAULT_PERIOD: RevenuePeriodKey = '90d'

/** Explains the scope of the period on screen (open pipeline is never period-filtered). */
export const PERIOD_SCOPE_NOTE = 'Applies to won and lost deals only; open pipeline is always as of today.'

/** Shape check for the URL value only (three letters, upper-cased); NOT a support check. */
export function parseCurrency(value: string | null): string | null {
  const normalized = (value ?? '').trim().toUpperCase()
  return CURRENCY_PATTERN.test(normalized) ? normalized : null
}

export function parsePeriod(value: string | null): RevenuePeriodKey {
  return value !== null && PERIOD_KEYS.has(value) ? (value as RevenuePeriodKey) : DEFAULT_PERIOD
}

export function parseCommandCenterFilters(params: URLSearchParams): CommandCenterFilters {
  return {
    currency: parseCurrency(params.get(CURRENCY_PARAM)),
    period: parsePeriod(params.get(PERIOD_PARAM)),
  }
}

/** Writes the filters into a copy of `params`; defaults / empty values are removed. */
export function writeCommandCenterFilters(
  params: URLSearchParams,
  changes: Partial<CommandCenterFilters>,
): URLSearchParams {
  const next = new URLSearchParams(params)
  if ('currency' in changes) {
    const currency = parseCurrency(changes.currency ?? null)
    if (currency) next.set(CURRENCY_PARAM, currency)
    else next.delete(CURRENCY_PARAM)
  }
  if ('period' in changes) {
    const period = parsePeriod(changes.period ?? null)
    if (period === DEFAULT_PERIOD) next.delete(PERIOD_PARAM)
    else next.set(PERIOD_PARAM, period)
  }
  return next
}

/**
 * The supported currencies: exactly the ones the revenue API reports for the
 * organization (in the API's order). Nothing is added or assumed.
 */
export function supportedCurrencies(summary: Pick<RevenueSummary, 'currencies'>): string[] {
  return summary.currencies.map((row) => row.currency)
}

export function isSupportedCurrency(code: string | null, supported: readonly string[]): code is string {
  return code !== null && supported.includes(code)
}

/**
 * The ONE currency to display: the requested one if it is supported (the
 * organization has data in it), otherwise the first supported one (callers
 * pass them in their preferred order), otherwise null (no monetary data at
 * all). Never a combination.
 */
export function resolveCurrency(requested: string | null, supported: readonly string[]): string | null {
  if (isSupportedCurrency(requested, supported)) return requested
  return supported[0] ?? null
}

/** API parameters for won / lost figures (`closed_from` / `closed_to`, inclusive). */
export function closedPeriodParams(
  period: RevenuePeriodKey,
  today: Date = new Date(),
): { closed_from?: string; closed_to?: string } {
  return periodDates(period, today)
}
