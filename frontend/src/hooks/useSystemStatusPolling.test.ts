import { act, renderHook, waitFor } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as healthService from '../services/healthService'
import type { SystemStatus } from '../types/health'
import { RECHECK_MIN_GAP_MS, useSystemStatusPolling } from './useSystemStatusPolling'

vi.mock('../services/healthService')

const OFFLINE: SystemStatus = { status: 'offline', health: null, readiness: null, checkedAt: new Date() }
const ONLINE: SystemStatus = {
  status: 'online',
  health: { status: 'ok', service: 'REVNEX', version: '0.1.0', timestamp: '2026-11-29T07:00:00Z' },
  readiness: { status: 'ready', checks: { database: 'ok', redis: 'ok' }, timestamp: '2026-11-29T07:00:00Z' },
  checkedAt: new Date(),
}

const HOUR = 60 * 60 * 1000

beforeEach(() => {
  vi.mocked(healthService.getSystemStatus).mockReset()
})

afterEach(() => {
  vi.useRealTimers()
})

describe('useSystemStatusPolling', () => {
  it('checks at once, and again when Refresh is clicked', async () => {
    vi.mocked(healthService.getSystemStatus).mockResolvedValueOnce(OFFLINE).mockResolvedValue(ONLINE)
    const { result } = renderHook(() => useSystemStatusPolling(HOUR))
    await waitFor(() => {
      expect(result.current.systemStatus.status).toBe('offline')
    })
    act(() => {
      result.current.refresh()
    })
    expect(result.current.isRefreshing).toBe(true)
    await waitFor(() => {
      expect(result.current.systemStatus.status).toBe('online')
    })
    expect(result.current.isRefreshing).toBe(false)
  })

  it('re-checks when the user comes back to the window (backend started meanwhile)', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    vi.mocked(healthService.getSystemStatus).mockResolvedValueOnce(OFFLINE).mockResolvedValue(ONLINE)
    const { result } = renderHook(() => useSystemStatusPolling(HOUR))
    await waitFor(() => {
      expect(result.current.systemStatus.status).toBe('offline')
    })
    vi.advanceTimersByTime(RECHECK_MIN_GAP_MS)
    act(() => {
      window.dispatchEvent(new Event('focus'))
    })
    await waitFor(() => {
      expect(result.current.systemStatus.status).toBe('online')
    })
    expect(healthService.getSystemStatus).toHaveBeenCalledTimes(2)
  })

  it('does not re-check on focus right after a check, and stops listening on unmount', async () => {
    vi.mocked(healthService.getSystemStatus).mockResolvedValue(ONLINE)
    const { result, unmount } = renderHook(() => useSystemStatusPolling(HOUR))
    await waitFor(() => {
      expect(result.current.systemStatus.status).toBe('online')
    })
    act(() => {
      window.dispatchEvent(new Event('focus'))
      document.dispatchEvent(new Event('visibilitychange'))
    })
    expect(healthService.getSystemStatus).toHaveBeenCalledTimes(1)
    unmount()
    window.dispatchEvent(new Event('focus'))
    expect(healthService.getSystemStatus).toHaveBeenCalledTimes(1)
  })
})
