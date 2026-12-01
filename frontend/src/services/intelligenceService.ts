/**
 * Priority intelligence (Sprint 4E): the LIVE detail endpoints, evaluated on
 * request with reasons, evidence and suggested actions. Stored priorities for
 * lists arrive on the company / opportunity list items (`priority`).
 *
 * Next actions (Sprint 5.2): the suggestions the priority worker STORED,
 * ranked across the organization (read-only; nothing is computed on request).
 *
 * All endpoints need read access to companies, opportunities AND signals
 * (403 otherwise); the opportunity endpoint answers 409 for won / lost deals.
 * Errors are thrown as-is (use getApiError / getErrorMessage), like every service.
 */
import type { CompanyPriority, NextActionsPage, OpportunityPriority } from '../types/api'
import { apiClient, requestOptions } from './apiClient'

export async function getCompanyPriority(companyId: string, signal?: AbortSignal): Promise<CompanyPriority> {
  const { data } = await apiClient.get<CompanyPriority>(
    `/intelligence/companies/${encodeURIComponent(companyId)}`,
    requestOptions(signal),
  )
  return data
}

export async function getOpportunityPriority(
  opportunityId: string,
  signal?: AbortSignal,
): Promise<OpportunityPriority> {
  const { data } = await apiClient.get<OpportunityPriority>(
    `/intelligence/opportunities/${encodeURIComponent(opportunityId)}`,
    requestOptions(signal),
  )
  return data
}

export interface NextActionsParams {
  page?: number
  page_size?: number
  /** Company owner (company actions) / opportunity owner (orphan deals). */
  owner_user_id?: string
  /** Action codes; sent as repeated `code=` parameters (the API answers 422 for unknown codes). */
  code?: readonly string[]
}

/**
 * The query string for GET /intelligence/actions. A URLSearchParams is used
 * because axios would otherwise send arrays as `code[]=...`, which the API
 * does not read; empty values are not sent.
 */
export function nextActionsQuery(params: NextActionsParams): URLSearchParams {
  const query = new URLSearchParams()
  if (params.page !== undefined) query.set('page', String(params.page))
  if (params.page_size !== undefined) query.set('page_size', String(params.page_size))
  if (params.owner_user_id) query.set('owner_user_id', params.owner_user_id)
  for (const code of params.code ?? []) {
    if (code) query.append('code', code)
  }
  return query
}

export async function getNextActions(
  params: NextActionsParams = {},
  signal?: AbortSignal,
): Promise<NextActionsPage> {
  const { data } = await apiClient.get<NextActionsPage>('/intelligence/actions', {
    params: nextActionsQuery(params),
    ...(signal ? { signal } : {}),
  })
  return data
}
