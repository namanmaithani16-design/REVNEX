/** Mirrors backend/app/schemas/system.py. */

export interface HealthResponse {
  status: 'ok'
  service: string
  version: string
  timestamp: string
}

export type CheckStatus = 'ok' | 'unavailable'

export interface ReadinessResponse {
  status: 'ready' | 'not_ready'
  checks: Record<string, CheckStatus>
  timestamp: string
}

/**
 * - checking: first check has not finished yet
 * - online:   API alive and all dependencies ready
 * - degraded: API alive but a dependency (e.g. the database) is unavailable
 * - offline:  API could not be reached at all
 */
export type BackendStatus = 'checking' | 'online' | 'degraded' | 'offline'

export interface SystemStatus {
  status: BackendStatus
  health: HealthResponse | null
  readiness: ReadinessResponse | null
  checkedAt: Date | null
}
