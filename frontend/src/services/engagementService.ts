/**
 * Company engagement API (Sprint 4C, engagement-v1). Read-only: the score is
 * computed by the backend from the organization's own activities.
 */
import type { Engagement } from '../types/api'
import { apiClient, requestOptions } from './apiClient'

export async function getCompanyEngagement(companyId: string, signal?: AbortSignal): Promise<Engagement> {
  const { data } = await apiClient.get<Engagement>(
    `/companies/${encodeURIComponent(companyId)}/engagement`,
    requestOptions(signal),
  )
  return data
}
