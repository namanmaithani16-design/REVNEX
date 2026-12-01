import { useCallback, useMemo } from 'react'
import { useSearchParams } from 'react-router'

import { parseSignalFilters, writeSignalFilters, type SignalFilters } from '../lib/signalFilters'

/**
 * Command Center buying-signal filters and page in the URL (Sprint 5.3d),
 * like `useNextActionsFilters`: changes replace the history entry and every
 * other query parameter is kept.
 */
export function useSignalFilters() {
  const [searchParams, setSearchParams] = useSearchParams()
  const filters = useMemo(() => parseSignalFilters(searchParams), [searchParams])

  const setFilters = useCallback(
    (changes: Partial<SignalFilters>) => {
      setSearchParams((current) => writeSignalFilters(current, changes), { replace: true })
    },
    [setSearchParams],
  )

  return { filters, setFilters }
}
