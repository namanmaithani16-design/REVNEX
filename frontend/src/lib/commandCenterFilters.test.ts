import { describe, expect, it } from 'vitest'

import type { RevenueSummary } from '../types/api'
import {
  closedPeriodParams,
  DEFAULT_PERIOD,
  isSupportedCurrency,
  parseCommandCenterFilters,
  parseCurrency,
  parsePeriod,
  resolveCurrency,
  supportedCurrencies,
  writeCommandCenterFilters,
} from './commandCenterFilters'

describe('commandCenterFilters', () => {
  it('accepts only one well-formed three-letter code from the URL (shape check only)', () => {
    expect(parseCurrency('usd')).toBe('USD')
    expect(parseCurrency(' EUR ')).toBe('EUR')
    expect(parseCurrency('USD,EUR')).toBeNull()
    expect(parseCurrency('US')).toBeNull()
    expect(parseCurrency(null)).toBeNull()
  })

  it('falls back to the default period for missing or unknown values', () => {
    expect(parsePeriod('ytd')).toBe('ytd')
    expect(parsePeriod('all')).toBe('all')
    expect(parsePeriod('forever')).toBe(DEFAULT_PERIOD)
    expect(parsePeriod(null)).toBe(DEFAULT_PERIOD)
  })

  it('parses filters from the query string', () => {
    expect(parseCommandCenterFilters(new URLSearchParams('currency=gbp&period=all'))).toEqual({
      currency: 'GBP',
      period: 'all',
    })
  })

  it('writes filters, removing defaults and invalid values, keeping other parameters', () => {
    const base = new URLSearchParams('other=1&currency=USD&period=ytd')
    expect(writeCommandCenterFilters(base, { currency: 'eur' }).toString()).toBe('other=1&currency=EUR&period=ytd')
    expect(writeCommandCenterFilters(base, { currency: null }).toString()).toBe('other=1&period=ytd')
    expect(writeCommandCenterFilters(base, { period: DEFAULT_PERIOD }).toString()).toBe('other=1&currency=USD')
    expect(base.toString()).toBe('other=1&currency=USD&period=ytd')
  })

  it('resolves exactly one currency, never a combination', () => {
    expect(resolveCurrency('EUR', ['USD', 'EUR'])).toBe('EUR')
    expect(resolveCurrency('JPY', ['USD', 'EUR'])).toBe('USD')
    expect(resolveCurrency(null, ['EUR'])).toBe('EUR')
    expect(resolveCurrency('USD', [])).toBeNull()
  })

  describe('supported currencies come from the revenue API', () => {
    // The shape the API returns (types only matter here: currencies of the organization).
    const summary = { currencies: [{ currency: 'EUR' }, { currency: 'USD' }] } as Pick<
      RevenueSummary,
      'currencies'
    >

    it('lists exactly the currencies of the revenue summary, in its order', () => {
      expect(supportedCurrencies(summary)).toEqual(['EUR', 'USD'])
      expect(supportedCurrencies({ currencies: [] })).toEqual([])
    })

    it('rejects an unsupported code such as AAA and accepts supported codes', () => {
      const supported = supportedCurrencies(summary)
      expect(parseCurrency('AAA')).toBe('AAA') // well-formed, so the URL keeps it ...
      expect(isSupportedCurrency('AAA', supported)).toBe(false) // ... but it is not supported
      expect(isSupportedCurrency('USD', supported)).toBe(true)
      expect(isSupportedCurrency('EUR', supported)).toBe(true)
      expect(isSupportedCurrency(null, supported)).toBe(false)
      expect(resolveCurrency('AAA', supported)).toBe('EUR') // falls back to one supported currency
      expect(resolveCurrency('USD', supported)).toBe('USD')
    })

    it('accepts a code the organization really uses even if it is unusual (no static ISO list)', () => {
      expect(resolveCurrency('XAU', supportedCurrencies({ currencies: [{ currency: 'XAU' }] } as Pick<
        RevenueSummary,
        'currencies'
      >))).toBe('XAU')
    })
  })

  it('turns the won/lost period into inclusive closed-date parameters', () => {
    const today = new Date(2026, 11, 1)
    expect(closedPeriodParams('all', today)).toEqual({})
    expect(closedPeriodParams('ytd', today)).toEqual({ closed_from: '2026-01-01', closed_to: '2026-12-01' })
    expect(closedPeriodParams('90d', today)).toEqual({ closed_from: '2026-09-03', closed_to: '2026-12-01' })
  })
})
