import axios, { AxiosError, AxiosHeaders, type AxiosAdapter, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { apiClient } from './apiClient'
import { onSessionEnded, setAccessToken, setActiveOrganizationId } from './session'

function respond(config: InternalAxiosRequestConfig, status: number, data: unknown): AxiosResponse {
  return { data, status, statusText: '', headers: {}, config }
}

function reject(config: InternalAxiosRequestConfig, status: number, code: string): never {
  const response = respond(config, status, { error: { code, message: code } })
  throw new AxiosError('failed', 'ERR_BAD_REQUEST', config, undefined, response)
}

const seen: { url: string | undefined; auth: unknown; org: unknown }[] = []
const originalAdapter = apiClient.defaults.adapter

beforeEach(() => {
  seen.length = 0
  setAccessToken('expired-token')
  setActiveOrganizationId('org-1')
})

afterEach(() => {
  if (originalAdapter) apiClient.defaults.adapter = originalAdapter
  vi.restoreAllMocks()
  setAccessToken(null)
  setActiveOrganizationId(null)
})

/** Fake API: rejects the expired token, accepts the refreshed one. */
const adapter: AxiosAdapter = (config) => {
  const headers = AxiosHeaders.from(config.headers)
  seen.push({ url: config.url, auth: headers.get('Authorization'), org: headers.get('X-Organization-ID') })
  if (headers.get('Authorization') === 'Bearer fresh-token') {
    return Promise.resolve(respond(config, 200, { ok: true }))
  }
  return Promise.resolve().then(() => reject(config, 401, 'token_expired'))
}

function mockRefresh(outcome: 'ok' | 'fail') {
  return vi.spyOn(axios, 'post').mockImplementation(() =>
    outcome === 'ok'
      ? Promise.resolve({ data: { access_token: 'fresh-token', token_type: 'bearer', expires_in: 900 } })
      : Promise.reject(new AxiosError('refresh failed')),
  )
}

describe('apiClient', () => {
  it('attaches the access token and selected organization', async () => {
    setAccessToken('fresh-token')
    apiClient.defaults.adapter = adapter
    await apiClient.get('/companies')
    expect(seen[0]).toEqual({ url: '/companies', auth: 'Bearer fresh-token', org: 'org-1' })
  })

  it('refreshes once on an expired token and retries the request', async () => {
    apiClient.defaults.adapter = adapter
    const refresh = mockRefresh('ok')

    const response = await apiClient.get('/companies')

    expect(response.data).toEqual({ ok: true })
    expect(refresh).toHaveBeenCalledTimes(1)
    const [url, , config] = refresh.mock.calls[0] ?? []
    expect(url).toMatch(/\/auth\/refresh$/)
    expect(config).toMatchObject({ withCredentials: true, headers: { 'X-Requested-With': 'revnex-web' } })
    expect(seen.map((s) => s.auth)).toEqual(['Bearer expired-token', 'Bearer fresh-token'])
  })

  it('shares one refresh between concurrent requests', async () => {
    apiClient.defaults.adapter = adapter
    const refresh = mockRefresh('ok')
    await Promise.all([apiClient.get('/companies'), apiClient.get('/leads'), apiClient.get('/contacts')])
    // Refresh tokens are single-use: three parallel refreshes would look like token theft.
    expect(refresh).toHaveBeenCalledTimes(1)
  })

  it('ends the session when the refresh fails', async () => {
    apiClient.defaults.adapter = adapter
    mockRefresh('fail')
    const ended = vi.fn()
    const unsubscribe = onSessionEnded(ended)

    await expect(apiClient.get('/companies')).rejects.toBeInstanceOf(AxiosError)

    expect(ended).toHaveBeenCalledTimes(1)
    unsubscribe()
  })

  it('does not try to refresh for 403 permission errors', async () => {
    apiClient.defaults.adapter = (config) => Promise.resolve().then(() => reject(config, 403, 'permission_denied'))
    const refresh = mockRefresh('ok')
    await expect(apiClient.delete('/companies/1')).rejects.toBeInstanceOf(AxiosError)
    expect(refresh).not.toHaveBeenCalled()
  })
})
