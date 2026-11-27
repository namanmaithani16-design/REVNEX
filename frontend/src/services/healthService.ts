import type { HealthResponse, ReadinessResponse, SystemStatus } from '../types/health'
import { apiClient } from './apiClient'

/**
 * Ask the backend whether it is alive (/health) and ready (/health/ready).
 * Never throws: an unreachable API is reported as status "offline".
 */
export async function getSystemStatus(signal?: AbortSignal): Promise<SystemStatus> {
  const checkedAt = new Date()

  let health: HealthResponse
  try {
    const response = await apiClient.get<HealthResponse>('/health', signal ? { signal } : {})
    health = response.data
  } catch {
    return { status: 'offline', health: null, readiness: null, checkedAt }
  }

  try {
    // 503 is an expected answer ("alive but not ready"), not a failure.
    const response = await apiClient.get<ReadinessResponse>('/health/ready', {
      ...(signal ? { signal } : {}),
      validateStatus: (code) => code === 200 || code === 503,
    })
    const readiness = response.data
    return {
      status: readiness.status === 'ready' ? 'online' : 'degraded',
      health,
      readiness,
      checkedAt,
    }
  } catch {
    return { status: 'degraded', health, readiness: null, checkedAt }
  }
}
