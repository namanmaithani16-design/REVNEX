import { describe, expect, it } from 'vitest'

import {
  clearSignalFilters,
  hasSignalFilters,
  isFilteredBeyondDefault,
  parseSignalFilters,
  writeSignalFilters,
} from './signalFilters'

describe('signal URL filters', () => {
  it('defaults to active, page 1, no other filter', () => {
    const filters = parseSignalFilters(new URLSearchParams(''))
    expect(filters).toEqual({ status: 'active', type: null, severity: null, source: null, page: 1 })
    expect(isFilteredBeyondDefault(filters)).toBe(false)
  })

  it('parses valid values and ignores invalid ones', () => {
    expect(
      parseSignalFilters(
        new URLSearchParams(
          'signals_status=expired&signals_type=meeting_momentum&signals_severity=high&signals_source=derived&signals_page=3',
        ),
      ),
    ).toEqual({ status: 'expired', type: 'meeting_momentum', severity: 'high', source: 'derived', page: 3 })
    expect(
      parseSignalFilters(
        new URLSearchParams('signals_status=gone&signals_type=astrology&signals_severity=extreme&signals_source=x&signals_page=0'),
      ),
    ).toEqual({ status: 'active', type: null, severity: null, source: null, page: 1 })
  })

  it('keeps other parameters, removes defaults and resets the page when a filter changes', () => {
    const start = new URLSearchParams('currency=EUR&actions_category=signals&signals_page=4')
    const filtered = writeSignalFilters(start, { severity: 'high' })
    expect(filtered.get('currency')).toBe('EUR')
    expect(filtered.get('actions_category')).toBe('signals')
    expect(filtered.get('signals_severity')).toBe('high')
    expect(filtered.has('signals_page')).toBe(false)

    const paged = writeSignalFilters(filtered, { page: 2 })
    expect(paged.get('signals_page')).toBe('2')
    const all = writeSignalFilters(paged, { status: 'all' })
    expect(all.get('signals_status')).toBe('all')
    expect(all.has('signals_page')).toBe(false)
    const back = writeSignalFilters(all, { status: 'active', severity: null })
    expect(hasSignalFilters(back)).toBe(false)
    expect(isFilteredBeyondDefault(parseSignalFilters(all))).toBe(true)
  })

  it('clears only the signal parameters', () => {
    const cleared = clearSignalFilters(new URLSearchParams('currency=USD&actions_page=2&signals_type=funding&signals_page=2'))
    expect(cleared.toString()).toBe('currency=USD&actions_page=2')
  })
})
