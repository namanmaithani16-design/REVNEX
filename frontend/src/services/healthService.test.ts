import { AxiosError, AxiosHeaders, type AxiosResponse } from 'axios'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { apiClient, getErrorMessage } from './apiClient'
import { getSystemStatus } from './healthService'

function ok<T>(data: T, status = 200): AxiosResponse<T> {
  return { data, status, statusText: '', headers: {}, config: { headers: new AxiosHeaders() } }
}

const HEALTH = { status: 'ok', service: 'REVNEX', version: '0.1.0', timestamp: 't' }

afterEach(() => {
  vi.restoreAllMocks()
})

describe('getSystemStatus', () => {
  it('is online when health and readiness both succeed', async () => {
    const get = vi
      .spyOn(apiClient, 'get')
      .mockResolvedValueOnce(ok(HEALTH))
      .mockResolvedValueOnce(ok({ status: 'ready', checks: { database: 'ok' }, timestamp: 't' }))

    const result = await getSystemStatus()

    expect(result.status).toBe('online')
    expect(result.health?.version).toBe('0.1.0')
    expect(get).toHaveBeenNthCalledWith(1, '/health', {})
  })

  it('is degraded when readiness reports 503 not_ready', async () => {
    vi.spyOn(apiClient, 'get')
      .mockResolvedValueOnce(ok(HEALTH))
      .mockResolvedValueOnce(
        ok({ status: 'not_ready', checks: { database: 'unavailable' }, timestamp: 't' }, 503),
      )

    const result = await getSystemStatus()

    expect(result.status).toBe('degraded')
    expect(result.readiness?.checks.database).toBe('unavailable')
  })

  it('is offline when the API cannot be reached', async () => {
    const get = vi
      .spyOn(apiClient, 'get')
      .mockRejectedValueOnce(new AxiosError('Network Error', 'ERR_NETWORK'))

    const result = await getSystemStatus()

    expect(result).toMatchObject({ status: 'offline', health: null, readiness: null })
    expect(get).toHaveBeenCalledTimes(1)
  })
})

describe('getErrorMessage', () => {
  it('prefers the API error envelope message', () => {
    const error = new AxiosError('Request failed', 'ERR_BAD_REQUEST', undefined, undefined, {
      ...ok({ error: { code: 'not_found', message: 'Company not found.' } }, 404),
    })
    expect(getErrorMessage(error)).toBe('Company not found.')
  })

  it('reports network failures without leaking internals', () => {
    expect(getErrorMessage(new AxiosError('connect ECONNREFUSED 10.0.0.5:8000'))).toBe(
      'The REVNEX API could not be reached.',
    )
  })
})
