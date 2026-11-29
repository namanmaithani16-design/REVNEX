import { useCallback, useEffect, useState } from 'react'

import { getSystemStatus } from '../services/healthService'
import type { SystemStatus } from '../types/health'

const INITIAL_STATUS: SystemStatus = {
  status: 'checking',
  health: null,
  readiness: null,
  checkedAt: null,
}

export interface SystemStatusState {
  systemStatus: SystemStatus
  isRefreshing: boolean
  refresh: () => void
}

/** Ignore focus/visibility re-checks this soon after the previous check. */
export const RECHECK_MIN_GAP_MS = 2_000

/**
 * Poll the backend health endpoints on an interval, and check again as soon
 * as the user comes back to the tab (focus / visible). Typical case: the page
 * said "API offline", the user starts the backend in a terminal and switches
 * back; without this the badge would stay stale until the next poll.
 */
export function useSystemStatusPolling(intervalMs: number): SystemStatusState {
  const [systemStatus, setSystemStatus] = useState<SystemStatus>(INITIAL_STATUS)
  const [isRefreshing, setIsRefreshing] = useState(false)
  // Bumping this re-runs the effect, which performs an immediate check.
  const [refreshCount, setRefreshCount] = useState(0)

  useEffect(() => {
    const controller = new AbortController()
    let lastCheck = 0

    const check = () => {
      lastCheck = Date.now()
      void getSystemStatus(controller.signal).then((result) => {
        if (!controller.signal.aborted) {
          setSystemStatus(result)
          setIsRefreshing(false)
        }
      })
    }

    const recheck = () => {
      if (document.visibilityState === 'visible' && Date.now() - lastCheck >= RECHECK_MIN_GAP_MS) check()
    }

    check()
    const timer = window.setInterval(check, intervalMs)
    window.addEventListener('focus', recheck)
    document.addEventListener('visibilitychange', recheck)
    return () => {
      window.clearInterval(timer)
      window.removeEventListener('focus', recheck)
      document.removeEventListener('visibilitychange', recheck)
      controller.abort()
    }
  }, [intervalMs, refreshCount])

  const refresh = useCallback(() => {
    setIsRefreshing(true)
    setRefreshCount((count) => count + 1)
  }, [])

  return { systemStatus, isRefreshing, refresh }
}
