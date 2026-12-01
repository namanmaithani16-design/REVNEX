/**
 * Buying signals API (Sprint 4D-2). There is no update call on purpose: a
 * signal's facts are immutable; only dismiss / resolve / reactivate exist.
 */
import type {
  BuyingSignal,
  BuyingSignalEvent,
  Page,
  SignalAction,
  SignalLevel,
  SignalSource,
  SignalStatusFilter,
  SignalType,
} from '../types/api'
import { apiClient, requestOptions } from './apiClient'

export const SIGNALS_PAGE_SIZE = 20

export interface SignalInput {
  signal_type: SignalType
  reason: string
  severity: SignalLevel
  confidence: SignalLevel
  /** ISO 8601 with timezone; omitted = now. */
  observed_at?: string | undefined
  evidence_url?: string | null | undefined
  opportunity_id?: string | null | undefined
}

export async function listCompanySignals(
  companyId: string,
  filters: { status: SignalStatusFilter; page: number },
  signal?: AbortSignal,
): Promise<Page<BuyingSignal>> {
  const { data } = await apiClient.get<Page<BuyingSignal>>(
    `/companies/${encodeURIComponent(companyId)}/signals`,
    requestOptions(signal, { status: filters.status, page: filters.page, page_size: SIGNALS_PAGE_SIZE }),
  )
  return data
}

/** GET /signals filters (Sprint 5.3d). Each maps 1:1 to an API parameter; empty values are not sent. */
export interface SignalListParams {
  /** API default: active (not past its expiry). */
  status?: SignalStatusFilter
  /** ONE manual type or automatic rule name (the API answers 422 for others). */
  signal_type?: string
  severity?: SignalLevel
  source?: SignalSource
  company_id?: string
  opportunity_id?: string
  page?: number
  page_size?: number
}

/**
 * The organization's buying signals (GET /signals), newest observation
 * first (the API's fixed order). Needs signals:read only.
 */
export async function listSignals(params: SignalListParams, signal?: AbortSignal): Promise<Page<BuyingSignal>> {
  const query: Record<string, string | number> = {}
  for (const [key, value] of Object.entries(params) as [string, string | number | undefined][]) {
    if (value !== undefined && value !== '') query[key] = value
  }
  const { data } = await apiClient.get<Page<BuyingSignal>>('/signals', requestOptions(signal, query))
  return data
}

export async function createSignal(companyId: string, input: SignalInput): Promise<BuyingSignal> {
  const { data } = await apiClient.post<BuyingSignal>(`/companies/${encodeURIComponent(companyId)}/signals`, input)
  return data
}

export async function changeSignalStatus(
  signalId: string,
  action: SignalAction,
  reason: string | null,
): Promise<BuyingSignal> {
  const { data } = await apiClient.post<BuyingSignal>(
    `/signals/${encodeURIComponent(signalId)}/${action}`,
    reason ? { reason } : {},
  )
  return data
}

export async function listSignalEvents(signalId: string, signal?: AbortSignal): Promise<Page<BuyingSignalEvent>> {
  const { data } = await apiClient.get<Page<BuyingSignalEvent>>(
    `/signals/${encodeURIComponent(signalId)}/events`,
    requestOptions(signal, { page_size: 100 }),
  )
  return data
}
