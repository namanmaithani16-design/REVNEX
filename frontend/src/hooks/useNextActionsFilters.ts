import { useCallback, useMemo } from 'react'
import { useSearchParams } from 'react-router'

import {
  parseNextActionsFilters,
  writeNextActionsFilters,
  type NextActionsFilters,
} from '../lib/nextActionsFilters'

/**
 * Next Actions filters and page in the URL (shareable, survive reloads), like
 * `useCommandCenterFilters`: changes replace the history entry and every
 * other query parameter (the revenue filters) is kept.
 */
export function useNextActionsFilters() {
  const [searchParams, setSearchParams] = useSearchParams()
  const filters = useMemo(() => parseNextActionsFilters(searchParams), [searchParams])

  const setFilters = useCallback(
    (changes: Partial<NextActionsFilters>) => {
      setSearchParams((current) => writeNextActionsFilters(current, changes), { replace: true })
    },
    [setSearchParams],
  )

  return { filters, setFilters }
}
