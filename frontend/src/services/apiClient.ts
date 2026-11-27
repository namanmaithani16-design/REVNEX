import axios, { AxiosHeaders, isAxiosError, type InternalAxiosRequestConfig } from 'axios'

import { appConfig } from '../app/config'
import type { AuthTokenResponse } from '../types/api'
import {
  getAccessToken,
  getActiveOrganizationId,
  notifySessionEnded,
  setAccessToken,
} from './session'

/** Custom header the backend requires on cookie-based auth calls (CSRF defence). */
export const CSRF_HEADERS = { 'X-Requested-With': 'revnex-web' } as const

const baseURL = `${appConfig.apiBaseUrl}${appConfig.apiV1Prefix}`

/** Single, shared HTTP client for the REVNEX API (v1). */
export const apiClient = axios.create({
  baseURL,
  timeout: 10_000,
  headers: { Accept: 'application/json' },
  // Send the HttpOnly refresh cookie to the API (needed when the API is on
  // another origin, e.g. localhost:8000 in development).
  withCredentials: true,
})

/** Request options with an AbortSignal only when one is given. */
export function requestOptions(
  signal?: AbortSignal,
  params?: Record<string, string | number>,
): { signal?: AbortSignal; params?: Record<string, string | number> } {
  return { ...(signal ? { signal } : {}), ...(params ? { params } : {}) }
}

/** Shape of every error body returned by the REVNEX API. */
export interface ApiErrorBody {
  error: {
    code: string
    message: string
    request_id?: string
    details?: unknown
  }
}

function isApiErrorBody(value: unknown): value is ApiErrorBody {
  if (typeof value !== 'object' || value === null || !('error' in value)) return false
  const { error } = value
  return typeof error === 'object' && error !== null && 'message' in error
}

/** The API error envelope of a failed request, if there is one. */
export function getApiError(error: unknown): ApiErrorBody['error'] | null {
  if (isAxiosError(error) && isApiErrorBody(error.response?.data)) return error.response.data.error
  return null
}

export function getErrorStatus(error: unknown): number | null {
  return isAxiosError(error) ? (error.response?.status ?? null) : null
}

/** Turn any thrown value into a short, user-safe message. */
export function getErrorMessage(error: unknown): string {
  if (isAxiosError(error)) {
    if (isApiErrorBody(error.response?.data)) return error.response.data.error.message
    if (!error.response) return 'The REVNEX API could not be reached.'
    return `Request failed with status ${error.response.status}.`
  }
  return 'An unexpected error occurred.'
}

// --- token refresh ----------------------------------------------------------------

let inFlightRefresh: Promise<AuthTokenResponse> | null = null

async function postRefresh(): Promise<AuthTokenResponse> {
  // A bare axios call (not apiClient) so the response interceptor below never
  // tries to refresh the refresh request itself.
  const response = await axios.post<AuthTokenResponse>(`${baseURL}/auth/refresh`, null, {
    withCredentials: true,
    headers: { ...CSRF_HEADERS, Accept: 'application/json' },
    timeout: 10_000,
  })
  setAccessToken(response.data.access_token)
  return response.data
}

/**
 * Exchange the refresh cookie for a new access token.
 *
 * Refresh tokens are single-use, so two refreshes must never race with the
 * same cookie (the server would treat the second as token theft and end the
 * session). Within a tab, concurrent callers share one in-flight promise;
 * across tabs, the Web Locks API runs refreshes one after another so each
 * tab sends the newest cookie.
 */
export function refreshAccessToken(): Promise<AuthTokenResponse> {
  if (!inFlightRefresh) {
    const run = 'locks' in navigator
      ? navigator.locks.request('revnex-auth-refresh', postRefresh)
      : postRefresh()
    inFlightRefresh = run.finally(() => {
      inFlightRefresh = null
    })
  }
  return inFlightRefresh
}

const RETRYABLE_AUTH_CODES = new Set(['token_expired', 'invalid_token', 'not_authenticated'])

interface RetriableConfig extends InternalAxiosRequestConfig {
  _revnexRetried?: boolean
}

apiClient.interceptors.request.use((config) => {
  const headers = AxiosHeaders.from(config.headers)
  const token = getAccessToken()
  if (token && !headers.has('Authorization')) headers.set('Authorization', `Bearer ${token}`)
  const organizationId = getActiveOrganizationId()
  if (organizationId && !headers.has('X-Organization-ID')) {
    headers.set('X-Organization-ID', organizationId)
  }
  config.headers = headers
  return config
})

apiClient.interceptors.response.use(undefined, async (error: unknown) => {
  if (!isAxiosError(error) || !error.config || error.response?.status !== 401) throw error
  const config = error.config as RetriableConfig
  const code = getApiError(error)?.code ?? ''
  const isAuthEndpoint = (config.url ?? '').startsWith('/auth/')
  if (config._revnexRetried || isAuthEndpoint || !RETRYABLE_AUTH_CODES.has(code)) {
    if (code === 'session_revoked' || code === 'account_disabled') notifySessionEnded()
    throw error
  }
  let refreshed: AuthTokenResponse
  try {
    refreshed = await refreshAccessToken()
  } catch {
    notifySessionEnded()
    throw error
  }
  config._revnexRetried = true
  const headers = AxiosHeaders.from(config.headers)
  headers.set('Authorization', `Bearer ${refreshed.access_token}`)
  config.headers = headers
  return apiClient.request(config)
})
