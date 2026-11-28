/**
 * Activities API (Sprint 4B). One list endpoint serves every timeline:
 * organization-wide, or filtered by company / contact / lead / opportunity.
 * Always paginated on the server: the full history is never loaded at once.
 */
import type { Activity, ActivityDirection, ActivityType, Page } from '../types/api'
import { apiClient, requestOptions } from './apiClient'

export interface ActivityFilters {
  page?: number
  page_size?: number
  q?: string | undefined
  activity_type?: ActivityType | '' | undefined
  owner_user_id?: string | undefined
  company_id?: string | undefined
  contact_id?: string | undefined
  lead_id?: string | undefined
  opportunity_id?: string | undefined
  /** ISO 8601 with timezone. */
  occurred_from?: string | undefined
  occurred_to?: string | undefined
}

export interface ActivityInput {
  activity_type?: ActivityType | undefined
  title?: string
  description?: string | null
  occurred_at?: string
  direction?: ActivityDirection | null
  duration_minutes?: number | null
  owner_user_id?: string | null | undefined
  company_id?: string | null | undefined
  contact_id?: string | null | undefined
  lead_id?: string | null | undefined
  opportunity_id?: string | null | undefined
}

function cleanParams(params: object): Record<string, string | number> {
  return Object.fromEntries(
    Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== ''),
  )
}

export async function listActivities(filters: ActivityFilters, signal?: AbortSignal): Promise<Page<Activity>> {
  const { data } = await apiClient.get<Page<Activity>>('/activities', requestOptions(signal, cleanParams(filters)))
  return data
}

export async function createActivity(input: ActivityInput): Promise<Activity> {
  const { data } = await apiClient.post<Activity>('/activities', input)
  return data
}

export async function updateActivity(id: string, input: ActivityInput): Promise<Activity> {
  const { data } = await apiClient.patch<Activity>(`/activities/${encodeURIComponent(id)}`, input)
  return data
}

export async function deleteActivity(id: string): Promise<void> {
  await apiClient.delete(`/activities/${encodeURIComponent(id)}`)
}
