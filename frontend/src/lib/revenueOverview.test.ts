import { describe, expect, it } from 'vitest'

import { currencyRow, summaryOf } from '../test/revenueFixtures'
import { orderCurrenciesByOpenCount, stageLabel, winRate } from './revenueOverview'

describe('orderCurrenciesByOpenCount', () => {
  it('orders by number of open opportunities, never by amount', () => {
    const summary = summaryOf([
      currencyRow('USD', { open: { count: 2, amount: '9999999.00', without_amount: 0 } }),
      currencyRow('EUR', { open: { count: 5, amount: '10.00', without_amount: 0 } }),
    ])
    expect(orderCurrenciesByOpenCount(summary)).toEqual(['EUR', 'USD'])
  })

  it('breaks ties alphabetically and does not mutate the input', () => {
    const rows = [
      currencyRow('USD', { open: { count: 3, amount: '1', without_amount: 0 } }),
      currencyRow('EUR', { open: { count: 3, amount: '1', without_amount: 0 } }),
      currencyRow('GBP', { open: { count: 0, amount: '0', without_amount: 0 } }),
    ]
    const summary = summaryOf(rows)
    expect(orderCurrenciesByOpenCount(summary)).toEqual(['EUR', 'USD', 'GBP'])
    expect(summary.currencies.map((row) => row.currency)).toEqual(['USD', 'EUR', 'GBP'])
  })

  it('is empty without currencies', () => {
    expect(orderCurrenciesByOpenCount(summaryOf([]))).toEqual([])
  })
})

describe('winRate', () => {
  it('is null when no deal closed', () => {
    expect(winRate(0, 0)).toBeNull()
  })

  it('is the whole-number share of won among closed deals', () => {
    expect(winRate(3, 1)).toBe(75)
    expect(winRate(1, 2)).toBe(33)
    expect(winRate(2, 1)).toBe(67)
    expect(winRate(0, 4)).toBe(0)
    expect(winRate(5, 0)).toBe(100)
  })
})

describe('stageLabel', () => {
  it('names missing labels instead of guessing', () => {
    expect(stageLabel({ pipeline: 'Sales', stage: 'Proposal' })).toBe('Sales · Proposal')
    expect(stageLabel({ pipeline: null, stage: 'Proposal' })).toBe('No pipeline · Proposal')
    expect(stageLabel({ pipeline: 'Sales', stage: null })).toBe('Sales · No stage')
  })
})
