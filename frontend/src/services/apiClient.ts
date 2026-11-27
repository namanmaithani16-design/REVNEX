import axios, { isAxiosError } from 'axios'

import { appConfig } from '../app/config'

/** Single, shared HTTP client for the REVNEX API (v1). */
export const apiClient = axios.create({
  baseURL: `${appConfig.apiBaseUrl}${appConfig.apiV1Prefix}`,
  timeout: 10_000,
  headers: { Accept: 'application/json' },
})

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

/** Turn any thrown value into a short, user-safe message. */
export function getErrorMessage(error: unknown): string {
  if (isAxiosError(error)) {
    if (isApiErrorBody(error.response?.data)) return error.response.data.error.message
    if (!error.response) return 'The REVNEX API could not be reached.'
    return `Request failed with status ${error.response.status}.`
  }
  return 'An unexpected error occurred.'
}
