/**
 * Priority intelligence (Sprint 4E): the LIVE detail endpoints, evaluated on
 * request with reasons, evidence and suggested actions. Stored priorities for
 * lists arrive on the company / opportunity list items (`priority`).
 *
 * Both endpoints need read access to companies, opportunities AND signals
 * (403 otherwise); the opportunity endpoint answers 409 for won / lost deals.
 */
import type { CompanyPriority, OpportunityPriority } from '../types/api'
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
