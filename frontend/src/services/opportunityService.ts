/**
 * Opportunities, read-only (Sprint 4D-2): used to link a buying signal to one
 * of the company's opportunities. Opportunity screens come in a later sprint.
 */
import type { OpportunityListItem, Page } from '../types/api'
import { apiClient, requestOptions } from './apiClient'

export async function listCompanyOpportunities(companyId: string, signal?: AbortSignal): Promise<Page<OpportunityListItem>> {
  const { data } = await apiClient.get<Page<OpportunityListItem>>(
    '/opportunities',
    requestOptions(signal, { company_id: companyId, page_size: 100 }),
  )
  return data
}
