import { useCallback, useMemo } from 'react'
import { useSearchParams } from 'react-router'

import {
  parseCommandCenterFilters,
  writeCommandCenterFilters,
  type CommandCenterFilters,
} from '../lib/commandCenterFilters'

/**
 * Revenue Command Center filters in the URL (shareable, survive reloads), in
 * the same style as `useListParams`: changes replace the history entry and
 * other query parameters are kept.
 */
export function useCommandCenterFilters() {
  const [searchParams, setSearchParams] = useSearchParams()
  const filters = useMemo(() => parseCommandCenterFilters(searchParams), [searchParams])

  const setFilters = useCallback(
    (changes: Partial<CommandCenterFilters>) => {
      setSearchParams((current) => writeCommandCenterFilters(current, changes), { replace: true })
    },
    [setSearchParams],
  )

  return { filters, setFilters }
}
