/**
 * Revenue intelligence API (Sprint 4D-1). Read-only, per currency: the
 * backend never adds different currencies together, and neither does the UI.
 */
import type { PipelineByStage, RevenueByCompany, RevenueSummary } from '../types/api'
import { apiClient, requestOptions } from './apiClient'

export interface RevenueFilters {
  /** YYYY-MM-DD, inclusive; applies to won/lost (actual close date). */
  closed_from?: string | undefined
  closed_to?: string | undefined
  company_id?: string | undefined
}

function params(values: object): Record<string, string | number> {
  return Object.fromEntries(
    Object.entries(values).filter(([, value]) => value !== undefined && value !== null && value !== ''),
  )
}

export async function getRevenueSummary(filters: RevenueFilters, signal?: AbortSignal): Promise<RevenueSummary> {
  const { data } = await apiClient.get<RevenueSummary>('/revenue/summary', requestOptions(signal, params(filters)))
  return data
}

export async function getRevenueByCompany(
  filters: { currency: string; status?: 'open' | 'won' | 'lost'; page_size?: number } & Omit<RevenueFilters, 'company_id'>,
  signal?: AbortSignal,
): Promise<RevenueByCompany> {
  const { data } = await apiClient.get<RevenueByCompany>('/revenue/by-company', requestOptions(signal, params(filters)))
  return data
}

/** Open pipeline grouped by pipeline / stage label, for ONE currency (never mixed). */
export async function getRevenueByStage(currency: string, signal?: AbortSignal): Promise<PipelineByStage> {
  const { data } = await apiClient.get<PipelineByStage>('/revenue/by-stage', requestOptions(signal, { currency }))
  return data
}
