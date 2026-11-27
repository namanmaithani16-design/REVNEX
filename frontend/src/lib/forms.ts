/**
 * Form helpers. Client-side checks mirror the backend rules so users get
 * instant feedback, but the API remains the authority and its 422 details
 * are mapped back onto the fields (see apiFieldErrors).
 */
import { getApiError } from '../services/apiClient'

/** Per-field error messages; undefined means "no error". */
export type FieldErrors<K extends string = string> = Partial<Record<K, string | undefined>>

export const PASSWORD_MIN_LENGTH = 10

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/
const URL = /^https?:\/\/[^\s/$.?#][^\s]*$/i
const DOMAIN = /^(?:https?:\/\/)?(?:www\.)?([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}\/?$/i
const PHONE = /^\+?[0-9 ()\-.]{5,50}$/

export function checkEmail(value: string, { required = true } = {}): string | undefined {
  const trimmed = value.trim()
  if (!trimmed) return required ? 'Email is required.' : undefined
  return EMAIL.test(trimmed) ? undefined : 'Enter a valid email address.'
}

export function checkPassword(value: string): string | undefined {
  if (value.length < PASSWORD_MIN_LENGTH) {
    return `Use at least ${PASSWORD_MIN_LENGTH} characters.`
  }
  if (value.length > 128) return 'Use at most 128 characters.'
  if (new Set(value).size < 4) return 'Too simple: use a longer phrase with varied characters.'
  return undefined
}

export function checkRequired(value: string, label: string): string | undefined {
  return value.trim() ? undefined : `${label} is required.`
}

export function checkUrl(value: string): string | undefined {
  if (!value.trim()) return undefined
  return URL.test(value.trim()) ? undefined : 'Enter a full URL starting with http:// or https://.'
}

export function checkDomain(value: string): string | undefined {
  if (!value.trim()) return undefined
  return DOMAIN.test(value.trim()) ? undefined : 'Enter a domain such as acme.com.'
}

export function checkPhone(value: string): string | undefined {
  if (!value.trim()) return undefined
  return PHONE.test(value.trim()) ? undefined : 'Use digits, spaces and + ( ) - . only.'
}

export function checkCountry(value: string): string | undefined {
  if (!value.trim()) return undefined
  return /^[A-Za-z]{2}$/.test(value.trim()) ? undefined : 'Use a two-letter code, e.g. US or IN.'
}

export function checkNonNegativeInteger(value: string, label: string): string | undefined {
  if (!value.trim()) return undefined
  return /^\d+$/.test(value.trim()) ? undefined : `${label} must be a whole number of 0 or more.`
}

export function checkMoney(value: string): string | undefined {
  if (!value.trim()) return undefined
  return /^\d{1,16}(\.\d{1,2})?$/.test(value.trim())
    ? undefined
    : 'Use a positive amount with at most 2 decimals, e.g. 1250000.50.'
}

export function hasErrors(errors: FieldErrors): boolean {
  return Object.values(errors).some(Boolean)
}

/** Empty string -> null, so optional fields are cleared rather than sent as "". */
export function optional(value: string): string | null {
  const trimmed = value.trim()
  return trimmed ? trimmed : null
}

interface ValidationDetail {
  loc?: unknown[]
  msg?: string
}

/** Map the API's 422 ``details`` (e.g. loc ["body", "domain"]) to field errors. */
export function apiFieldErrors(error: unknown): FieldErrors {
  const apiError = getApiError(error)
  const result: FieldErrors = {}
  if (!apiError) return result
  if (Array.isArray(apiError.details)) {
    for (const detail of apiError.details as ValidationDetail[]) {
      const field = detail.loc?.[1]
      if (typeof field === 'string' && detail.msg) {
        result[field] = detail.msg.replace(/^Value error, /, '')
      }
    }
  } else if (
    typeof apiError.details === 'object' &&
    apiError.details !== null &&
    'field' in apiError.details &&
    typeof apiError.details.field === 'string'
  ) {
    result[apiError.details.field] = apiError.message
  }
  return result
}
