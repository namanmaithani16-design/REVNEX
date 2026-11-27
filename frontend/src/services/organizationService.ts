import type {
  AuditEvent,
  Member,
  Organization,
  OrganizationMembershipView,
  OrganizationRole,
  Page,
} from '../types/api'
import { apiClient, requestOptions } from './apiClient'

export interface OrganizationInput {
  name: string
  description?: string | null
  website?: string | null
  industry?: string | null
  company_size?: string | null
  country?: string | null
  timezone?: string
}

export async function listMyOrganizations(): Promise<OrganizationMembershipView[]> {
  const { data } = await apiClient.get<OrganizationMembershipView[]>('/organizations')
  return data
}

export async function createOrganization(
  input: OrganizationInput,
): Promise<OrganizationMembershipView> {
  const { data } = await apiClient.post<OrganizationMembershipView>('/organizations', input)
  return data
}

export async function getOrganization(id: string, signal?: AbortSignal): Promise<Organization> {
  const { data } = await apiClient.get<Organization>(`/organizations/${id}`, requestOptions(signal))
  return data
}

export async function updateOrganization(
  id: string,
  input: Partial<OrganizationInput>,
): Promise<Organization> {
  const { data } = await apiClient.patch<Organization>(`/organizations/${id}`, input)
  return data
}

export async function listMembers(organizationId: string, signal?: AbortSignal): Promise<Member[]> {
  const { data } = await apiClient.get<Member[]>(`/organizations/${organizationId}/members`, requestOptions(signal))
  return data
}

export async function inviteMember(
  organizationId: string,
  email: string,
  role: OrganizationRole,
): Promise<Member> {
  const { data } = await apiClient.post<Member>(`/organizations/${organizationId}/members`, {
    email,
    role,
  })
  return data
}

export async function updateMember(
  organizationId: string,
  membershipId: string,
  change: { role?: OrganizationRole; status?: 'active' | 'suspended' },
): Promise<Member> {
  const { data } = await apiClient.patch<Member>(
    `/organizations/${organizationId}/members/${membershipId}`,
    change,
  )
  return data
}

export async function removeMember(organizationId: string, membershipId: string): Promise<void> {
  await apiClient.delete(`/organizations/${organizationId}/members/${membershipId}`)
}

export async function acceptInvitation(organizationId: string): Promise<OrganizationMembershipView> {
  const { data } = await apiClient.post<OrganizationMembershipView>(
    `/organizations/${organizationId}/invitation/accept`,
  )
  return data
}

export async function listAuditEvents(
  organizationId: string,
  pageSize: number,
  signal?: AbortSignal,
): Promise<Page<AuditEvent>> {
  const { data } = await apiClient.get<Page<AuditEvent>>(
    `/organizations/${organizationId}/audit-events`,
    requestOptions(signal, { page_size: pageSize }),
  )
  return data
}
