/**
 * Companies, contacts, leads and the dashboard summary.
 *
 * Every call is scoped to the selected organization: the API client adds the
 * X-Organization-ID header automatically.
 */
import type {
  Company,
  CompanyListItem,
  CompanyLifecycleStage,
  Contact,
  ContactLifecycleStage,
  DashboardSummary,
  Lead,
  LeadConvertInput,
  LeadConvertResponse,
  LeadRating,
  LeadSource,
  LeadStatus,
  Page,
} from '../types/api'
import { apiClient, requestOptions } from './apiClient'

/** Drop empty filter values so they are not sent as `?q=`. */
function cleanParams(params: object): Record<string, string | number> {
  return Object.fromEntries(
    Object.entries(params).filter(
      ([, value]) => value !== undefined && value !== null && value !== '',
    ),
  )
}

export interface ListParams {
  page?: number
  page_size?: number
  q?: string
  /** A whitelisted field, `-field` for descending; companies and opportunities also accept `priority` / `-priority` (stored ranking, Sprint 4E-3b.3). */
  sort?: string
}

// --- companies -----------------------------------------------------------------------

export interface CompanyFilters extends ListParams {
  industry?: string
  country?: string
  lifecycle_stage?: CompanyLifecycleStage | ''
}

export type CompanyInput = Partial<
  Omit<Company, 'id' | 'organization_id' | 'created_by_user_id' | 'created_at' | 'updated_at'>
>

export async function listCompanies(
  filters: CompanyFilters,
  signal?: AbortSignal,
): Promise<Page<CompanyListItem>> {
  const { data } = await apiClient.get<Page<CompanyListItem>>('/companies', requestOptions(signal, cleanParams(filters)))
  return data
}

export async function getCompany(id: string, signal?: AbortSignal): Promise<Company> {
  const { data } = await apiClient.get<Company>(`/companies/${id}`, requestOptions(signal))
  return data
}

export async function createCompany(input: CompanyInput): Promise<Company> {
  const { data } = await apiClient.post<Company>('/companies', input)
  return data
}

export async function updateCompany(id: string, input: CompanyInput): Promise<Company> {
  const { data } = await apiClient.patch<Company>(`/companies/${id}`, input)
  return data
}

export async function deleteCompany(id: string): Promise<void> {
  await apiClient.delete(`/companies/${id}`)
}

// --- contacts ------------------------------------------------------------------------

export interface ContactFilters extends ListParams {
  company_id?: string
  owner_user_id?: string
  lifecycle_stage?: ContactLifecycleStage | ''
}

export type ContactInput = Partial<
  Omit<Contact, 'id' | 'organization_id' | 'created_by_user_id' | 'created_at' | 'updated_at'>
>

export async function listContacts(
  filters: ContactFilters,
  signal?: AbortSignal,
): Promise<Page<Contact>> {
  const { data } = await apiClient.get<Page<Contact>>('/contacts', requestOptions(signal, cleanParams(filters)))
  return data
}

export async function getContact(id: string, signal?: AbortSignal): Promise<Contact> {
  const { data } = await apiClient.get<Contact>(`/contacts/${id}`, requestOptions(signal))
  return data
}

export async function createContact(input: ContactInput): Promise<Contact> {
  const { data } = await apiClient.post<Contact>('/contacts', input)
  return data
}

export async function updateContact(id: string, input: ContactInput): Promise<Contact> {
  const { data } = await apiClient.patch<Contact>(`/contacts/${id}`, input)
  return data
}

export async function deleteContact(id: string): Promise<void> {
  await apiClient.delete(`/contacts/${id}`)
}

// --- leads ---------------------------------------------------------------------------

export interface LeadFilters extends ListParams {
  status?: LeadStatus | ''
  source?: LeadSource | ''
  rating?: LeadRating | ''
  owner_user_id?: string
  company_id?: string
}

export type LeadInput = Partial<
  Omit<
    Lead,
    | 'id'
    | 'organization_id'
    | 'created_by_user_id'
    | 'converted_at'
    | 'converted_by_user_id'
    | 'created_at'
    | 'updated_at'
  >
>

export async function listLeads(filters: LeadFilters, signal?: AbortSignal): Promise<Page<Lead>> {
  const { data } = await apiClient.get<Page<Lead>>('/leads', requestOptions(signal, cleanParams(filters)))
  return data
}

export async function getLead(id: string, signal?: AbortSignal): Promise<Lead> {
  const { data } = await apiClient.get<Lead>(`/leads/${id}`, requestOptions(signal))
  return data
}

export async function createLead(input: LeadInput): Promise<Lead> {
  const { data } = await apiClient.post<Lead>('/leads', input)
  return data
}

export async function updateLead(id: string, input: LeadInput): Promise<Lead> {
  const { data } = await apiClient.patch<Lead>(`/leads/${id}`, input)
  return data
}

export async function deleteLead(id: string): Promise<void> {
  await apiClient.delete(`/leads/${id}`)
}

export async function convertLead(
  id: string,
  input: LeadConvertInput,
): Promise<LeadConvertResponse> {
  const { data } = await apiClient.post<LeadConvertResponse>(`/leads/${id}/convert`, input)
  return data
}

// --- dashboard -----------------------------------------------------------------------

export async function getDashboardSummary(signal?: AbortSignal): Promise<DashboardSummary> {
  const { data } = await apiClient.get<DashboardSummary>('/dashboard/summary', requestOptions(signal))
  return data
}
