import { useCallback, useEffect, useState } from 'react'

export interface ApiQuery<T> {
  data: T | null
  error: unknown
  /** True while the current request (or a reload) is running. */
  isLoading: boolean
  reload: () => void
}

interface Settled<T> {
  fetcher: (signal: AbortSignal) => Promise<T>
  version: number
  data: T | null
  error: unknown
}

/**
 * Run ``fetcher`` and re-run it whenever it changes (wrap it in useCallback
 * with the values it depends on) or when ``reload()`` is called. In-flight
 * requests are aborted when the inputs change or the component unmounts.
 *
 * Loading is derived (not stored): the query is loading until a result for
 * the CURRENT fetcher/version has arrived. The previous data stays visible
 * meanwhile, so lists do not flash empty while paging.
 */
export function useApiQuery<T>(fetcher: (signal: AbortSignal) => Promise<T>): ApiQuery<T> {
  const [version, setVersion] = useState(0)
  const [settled, setSettled] = useState<Settled<T> | null>(null)

  useEffect(() => {
    const controller = new AbortController()
    fetcher(controller.signal).then(
      (data) => {
        if (!controller.signal.aborted) setSettled({ fetcher, version, data, error: null })
      },
      (error: unknown) => {
        if (!controller.signal.aborted) {
          setSettled((previous) => ({ fetcher, version, data: previous?.data ?? null, error }))
        }
      },
    )
    return () => {
      controller.abort()
    }
  }, [fetcher, version])

  const reload = useCallback(() => {
    setVersion((current) => current + 1)
  }, [])

  const isCurrent = settled?.fetcher === fetcher && settled.version === version
  return {
    data: settled?.data ?? null,
    error: isCurrent ? settled.error : null,
    isLoading: !isCurrent,
    reload,
  }
}
