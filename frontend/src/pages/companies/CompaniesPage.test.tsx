import { screen } from '@testing-library/react'
import { AxiosError } from 'axios'
import { afterEach, describe, expect, it, vi } from 'vitest'

import * as crmService from '../../services/crmService'
import { makeAuth, membership, renderWithAuth } from '../../test/renderWithAuth'
import type { CompanyListItem } from '../../types/api'
import { CompaniesPage } from './CompaniesPage'

vi.mock('../../services/crmService')

afterEach(() => {
  vi.resetAllMocks()
})

// priority: null = what the API returns without priority access (Sprint 4E-3b.3).
const ACME: CompanyListItem = {
  priority: null,
  id: 'c1',
  organization_id: 'org-1',
  name: 'Acme',
  domain: 'acme.com',
  website: null,
  industry: 'SaaS',
  employee_count: null,
  annual_revenue: null,
  annual_revenue_currency: 'USD',
  country: 'US',
  state: null,
  city: null,
  description: null,
  linkedin_url: null,
  lifecycle_stage: 'customer',
  owner_user_id: null,
  created_by_user_id: 'user-1',
  created_at: '2026-11-27T00:00:00Z',
  updated_at: '2026-11-27T00:00:00Z',
}

describe('CompaniesPage', () => {
  it('shows an honest empty state with a create action', async () => {
    vi.mocked(crmService.listCompanies).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 25 })
    renderWithAuth(<CompaniesPage />, { path: '/companies' })
    expect(await screen.findByText('No companies yet')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Add a company' })).toHaveAttribute('href', '/companies/new')
  })

  it('lists companies from the API', async () => {
    vi.mocked(crmService.listCompanies).mockResolvedValue({ items: [ACME], total: 1, page: 1, page_size: 25 })
    renderWithAuth(<CompaniesPage />, { path: '/companies' })
    expect(await screen.findByRole('link', { name: 'Acme' })).toHaveAttribute('href', '/companies/c1')
    expect(screen.getByText('acme.com')).toBeInTheDocument()
    expect(screen.getByText('Showing 1–1 of 1')).toBeInTheDocument()
    expect(crmService.listCompanies).toHaveBeenCalledWith(
      expect.objectContaining({ page: 1, page_size: 25, sort: 'name' }),
      expect.any(AbortSignal),
    )
  })

  it('passes URL filters to the API and says when nothing matches', async () => {
    vi.mocked(crmService.listCompanies).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 25 })
    renderWithAuth(<CompaniesPage />, { path: '/companies?q=zzz&lifecycle_stage=prospect&page=2' })
    expect(await screen.findByText('No companies match these filters')).toBeInTheDocument()
    expect(crmService.listCompanies).toHaveBeenCalledWith(
      expect.objectContaining({ q: 'zzz', lifecycle_stage: 'prospect', page: 2 }),
      expect.any(AbortSignal),
    )
  })

  it('shows an error state when the API fails', async () => {
    vi.mocked(crmService.listCompanies).mockRejectedValue(new AxiosError('Network Error', 'ERR_NETWORK'))
    renderWithAuth(<CompaniesPage />, { path: '/companies' })
    expect(await screen.findByRole('alert')).toHaveTextContent('The REVNEX API could not be reached.')
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument()
  })

  it('hides the create button from roles without permission', async () => {
    vi.mocked(crmService.listCompanies).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 25 })
    const member = membership({ role: 'member', permissions: ['companies:read'] })
    renderWithAuth(<CompaniesPage />, { path: '/companies', auth: makeAuth({ memberships: [member] }) })
    expect(await screen.findByText('No companies yet')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /New company|Add a company/ })).not.toBeInTheDocument()
  })
})
