/**
 * Opportunities, read-only (Sprint 4D-2): used to link a buying signal to one
 * of the company's opportunities. Sprint 5.3b: the organization-wide list,
 * e.g. ranked by stored priority for the Revenue Command Center.
 */
import type { OpportunityListItem, OpportunityStatus, Page } from '../types/api'
import { apiClient, requestOptions } from './apiClient'

export async function listCompanyOpportunities(companyId: string, signal?: AbortSignal): Promise<Page<OpportunityListItem>> {
  const { data } = await apiClient.get<Page<OpportunityListItem>>(
    '/opportunities',
    requestOptions(signal, { company_id: companyId, page_size: 100 }),
  )
  return data
}

export interface OpportunityListParams {
  page?: number
  page_size?: number
  /** A whitelisted field, `-field` for descending, or `priority` / `-priority` (stored ranking). */
  sort?: string
  status?: OpportunityStatus
  owner_user_id?: string
}

/** GET /opportunities across the organization (grouped AND orphan deals). */
export async function listOpportunities(
  params: OpportunityListParams,
  signal?: AbortSignal,
): Promise<Page<OpportunityListItem>> {
  const query = Object.fromEntries(
    Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== ''),
  ) as Record<string, string | number>
  const { data } = await apiClient.get<Page<OpportunityListItem>>('/opportunities', requestOptions(signal, query))
  return data
}
