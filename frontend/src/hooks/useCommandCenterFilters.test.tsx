import { act, renderHook } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter, useLocation } from 'react-router'
import { describe, expect, it } from 'vitest'

import { useCommandCenterFilters } from './useCommandCenterFilters'

function setup(initial: string) {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <MemoryRouter initialEntries={[initial]}>{children}</MemoryRouter>
  )
  return renderHook(() => ({ ...useCommandCenterFilters(), location: useLocation() }), { wrapper })
}

describe('useCommandCenterFilters', () => {
  it('reads currency and period from the URL', () => {
    const { result } = setup('/?currency=eur&period=ytd')
    expect(result.current.filters).toEqual({ currency: 'EUR', period: 'ytd' })
  })

  it('defaults when the URL has no filters', () => {
    const { result } = setup('/')
    expect(result.current.filters).toEqual({ currency: null, period: '90d' })
  })

  it('writes changes to the URL and keeps unrelated parameters', () => {
    const { result } = setup('/?tab=x')
    act(() => {
      result.current.setFilters({ currency: 'USD', period: 'all' })
    })
    expect(result.current.filters).toEqual({ currency: 'USD', period: 'all' })
    expect(result.current.location.search).toBe('?tab=x&currency=USD&period=all')
  })
})
