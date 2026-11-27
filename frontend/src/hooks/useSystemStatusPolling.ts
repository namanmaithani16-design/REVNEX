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

/** Poll the backend health endpoints on an interval. */
export function useSystemStatusPolling(intervalMs: number): SystemStatusState {
  const [systemStatus, setSystemStatus] = useState<SystemStatus>(INITIAL_STATUS)
  const [isRefreshing, setIsRefreshing] = useState(false)
  // Bumping this re-runs the effect, which performs an immediate check.
  const [refreshCount, setRefreshCount] = useState(0)

  useEffect(() => {
    const controller = new AbortController()

    const check = () => {
      void getSystemStatus(controller.signal).then((result) => {
        if (!controller.signal.aborted) {
          setSystemStatus(result)
          setIsRefreshing(false)
        }
      })
    }

    check()
    const timer = window.setInterval(check, intervalMs)
    return () => {
      window.clearInterval(timer)
      controller.abort()
    }
  }, [intervalMs, refreshCount])

  const refresh = useCallback(() => {
    setIsRefreshing(true)
    setRefreshCount((count) => count + 1)
  }, [])

  return { systemStatus, isRefreshing, refresh }
}
