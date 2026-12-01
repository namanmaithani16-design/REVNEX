/**
 * Buying-signal filters of the Command Center (Sprint 5.3d), kept in the URL
 * next to the revenue and Next Actions filters (never touched here).
 *
 * Each maps 1:1 to a GET /signals parameter; nothing is filtered in the
 * browser. The API has no owner, confidence or date filter, and no sort
 * option (always newest observation first).
 */
import type { SignalLevel, SignalSource, SignalStatusFilter } from '../types/api'
import { LEVELS, SIGNAL_TYPE_OPTIONS, STATUS_FILTERS } from './signalLabels'

export const SIGNALS_STATUS_PARAM = 'signals_status'
export const SIGNALS_TYPE_PARAM = 'signals_type'
export const SIGNALS_SEVERITY_PARAM = 'signals_severity'
export const SIGNALS_SOURCE_PARAM = 'signals_source'
export const SIGNALS_PAGE_PARAM = 'signals_page'
export const SIGNALS_PARAMS = [
  SIGNALS_STATUS_PARAM,
  SIGNALS_TYPE_PARAM,
  SIGNALS_SEVERITY_PARAM,
  SIGNALS_SOURCE_PARAM,
  SIGNALS_PAGE_PARAM,
] as const

export const COMMAND_CENTER_SIGNALS_PAGE_SIZE = 10
export const DEFAULT_SIGNAL_STATUS: SignalStatusFilter = 'active'
/** The API's own page bound. */
const MAX_PAGE = 100_000

const STATUSES = new Set<string>(STATUS_FILTERS.map((option) => option.value))
const TYPES = new Set<string>(SIGNAL_TYPE_OPTIONS.map((option) => option.value))
const SEVERITIES = new Set<string>(LEVELS.map((option) => option.value))
const SOURCES = new Set<string>(['manual', 'derived'])

export interface SignalFilters {
  status: SignalStatusFilter
  /** null = every type. */
  type: string | null
  severity: SignalLevel | null
  source: SignalSource | null
  page: number
}

function parseStatus(value: string | null): SignalStatusFilter {
  return value !== null && STATUSES.has(value) ? (value as SignalStatusFilter) : DEFAULT_SIGNAL_STATUS
}

function parseType(value: string | null): string | null {
  return value !== null && TYPES.has(value) ? value : null
}

function parseSeverity(value: string | null): SignalLevel | null {
  return value !== null && SEVERITIES.has(value) ? (value as SignalLevel) : null
}

function parseSource(value: string | null): SignalSource | null {
  return value !== null && SOURCES.has(value) ? (value as SignalSource) : null
}

function parsePage(value: string | null): number {
  const page = Number(value)
  return Number.isInteger(page) && page >= 1 && page <= MAX_PAGE ? page : 1
}

export function parseSignalFilters(params: URLSearchParams): SignalFilters {
  return {
    status: parseStatus(params.get(SIGNALS_STATUS_PARAM)),
    type: parseType(params.get(SIGNALS_TYPE_PARAM)),
    severity: parseSeverity(params.get(SIGNALS_SEVERITY_PARAM)),
    source: parseSource(params.get(SIGNALS_SOURCE_PARAM)),
    page: parsePage(params.get(SIGNALS_PAGE_PARAM)),
  }
}

function setOrDelete(params: URLSearchParams, name: string, value: string | null) {
  if (value === null) params.delete(name)
  else params.set(name, value)
}

/**
 * Writes the changes into a copy of `params`. Defaults are removed; any
 * filter change goes back to page 1 (unless a page is given too).
 */
export function writeSignalFilters(params: URLSearchParams, changes: Partial<SignalFilters>): URLSearchParams {
  const next = new URLSearchParams(params)
  if ('status' in changes) {
    const status = parseStatus(changes.status ?? null)
    setOrDelete(next, SIGNALS_STATUS_PARAM, status === DEFAULT_SIGNAL_STATUS ? null : status)
  }
  if ('type' in changes) setOrDelete(next, SIGNALS_TYPE_PARAM, parseType(changes.type ?? null))
  if ('severity' in changes) setOrDelete(next, SIGNALS_SEVERITY_PARAM, parseSeverity(changes.severity ?? null))
  if ('source' in changes) setOrDelete(next, SIGNALS_SOURCE_PARAM, parseSource(changes.source ?? null))
  const filterChanged = 'status' in changes || 'type' in changes || 'severity' in changes || 'source' in changes
  const page = 'page' in changes ? parsePage(String(changes.page)) : filterChanged ? 1 : null
  if (page !== null) setOrDelete(next, SIGNALS_PAGE_PARAM, page === 1 ? null : String(page))
  return next
}

/** True when a filter other than the default "active" status is set (page excluded). */
export function isFilteredBeyondDefault(filters: SignalFilters): boolean {
  return filters.status !== DEFAULT_SIGNAL_STATUS || filters.type !== null || filters.severity !== null || filters.source !== null
}

/** Removes every signal parameter (organization switch). */
export function clearSignalFilters(params: URLSearchParams): URLSearchParams {
  const next = new URLSearchParams(params)
  for (const name of SIGNALS_PARAMS) next.delete(name)
  return next
}

export function hasSignalFilters(params: URLSearchParams): boolean {
  return SIGNALS_PARAMS.some((name) => params.has(name))
}
