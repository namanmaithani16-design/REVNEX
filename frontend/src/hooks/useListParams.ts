import { useCallback } from 'react'
import { useSearchParams } from 'react-router'

/**
 * List state (page, search, filters) lives in the URL query string, so it
 * survives reloads and the browser back button, and can be shared as a link.
 */
export function useListParams<K extends string>(keys: readonly K[]) {
  const [searchParams, setSearchParams] = useSearchParams()

  const values = Object.fromEntries(keys.map((key) => [key, searchParams.get(key) ?? ''])) as Record<
    K,
    string
  >
  const page = Math.max(1, Number(searchParams.get('page') ?? '1') || 1)

  const setValue = useCallback(
    (key: K, value: string) => {
      setSearchParams(
        (current) => {
          const next = new URLSearchParams(current)
          if (value) next.set(key, value)
          else next.delete(key)
          next.delete('page') // a new filter starts at page 1
          return next
        },
        { replace: true },
      )
    },
    [setSearchParams],
  )

  const setPage = useCallback(
    (nextPage: number) => {
      setSearchParams((current) => {
        const next = new URLSearchParams(current)
        if (nextPage > 1) next.set('page', String(nextPage))
        else next.delete('page')
        return next
      })
    },
    [setSearchParams],
  )

  return { values, page, setValue, setPage, queryString: searchParams.toString() }
}
