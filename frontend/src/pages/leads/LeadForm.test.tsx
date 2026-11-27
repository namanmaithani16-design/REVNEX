import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as crmService from '../../services/crmService'
import * as organizationService from '../../services/organizationService'
import { makeAuth, membership, renderWithAuth } from '../../test/renderWithAuth'
import type { Member } from '../../types/api'
import { LeadForm } from './LeadForm'

vi.mock('../../services/crmService')
vi.mock('../../services/organizationService')

const MEMBERS: Member[] = [
  { membership_id: 'm1', user_id: 'user-1', email: 'ada@example.com', first_name: 'Ada', last_name: 'Lovelace', role: 'owner', status: 'active', joined_at: null, created_at: '' },
  { membership_id: 'm2', user_id: 'user-2', email: 'bob@example.com', first_name: 'Bob', last_name: 'Builder', role: 'member', status: 'active', joined_at: null, created_at: '' },
]

beforeEach(() => {
  vi.mocked(organizationService.listMembers).mockResolvedValue(MEMBERS)
  vi.mocked(crmService.listCompanies).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 100 })
})

afterEach(() => {
  vi.resetAllMocks()
})

describe('LeadForm', () => {
  it('requires names and a source', async () => {
    const onSubmit = vi.fn(() => Promise.resolve())
    renderWithAuth(<LeadForm submitLabel="Create lead" cancelTo="/leads" onSubmit={onSubmit} />, { path: '/leads/new' })
    await userEvent.type(screen.getByLabelText(/^Email/), 'not-an-email')
    await userEvent.click(screen.getByRole('button', { name: 'Create lead' }))
    expect(screen.getByText('First name is required.')).toBeInTheDocument()
    expect(screen.getByText('Source is required.')).toBeInTheDocument()
    expect(screen.getByText('Enter a valid email address.')).toBeInTheDocument()
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('creates a lead owned by the current user by default', async () => {
    const onSubmit = vi.fn(() => Promise.resolve())
    renderWithAuth(<LeadForm submitLabel="Create lead" cancelTo="/leads" onSubmit={onSubmit} />, { path: '/leads/new' })
    await userEvent.type(screen.getByLabelText(/First name/), 'Lin')
    await userEvent.type(screen.getByLabelText(/Last name/), 'Clark')
    await userEvent.type(screen.getByLabelText(/^Email/), 'lin@prospect.io')
    await userEvent.selectOptions(screen.getByLabelText(/^Source/), 'linkedin')
    await userEvent.selectOptions(screen.getByLabelText(/^Rating/), 'hot')
    await userEvent.click(screen.getByRole('button', { name: 'Create lead' }))
    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith(
        expect.objectContaining({
          first_name: 'Lin',
          last_name: 'Clark',
          email: 'lin@prospect.io',
          source: 'linkedin',
          rating: 'hot',
          status: 'new',
          owner_user_id: 'user-1',
          company_id: null,
        }),
      )
    })
  })

  it('offers only "converted"-free statuses and hides others as owners for members', async () => {
    const member = membership({ role: 'member', permissions: ['leads:create', 'leads:update_own'] })
    renderWithAuth(<LeadForm submitLabel="Create lead" cancelTo="/leads" onSubmit={vi.fn()} />, {
      path: '/leads/new',
      auth: makeAuth({ memberships: [member] }),
    })
    const status = screen.getByLabelText(/^Status/)
    expect([...status.querySelectorAll('option')].map((o) => o.value)).not.toContain('converted')
    // A Member may only assign leads to themselves (records:assign is a manager permission).
    const owner = screen.getByLabelText(/^Owner/)
    await waitFor(() => {
      expect([...owner.querySelectorAll('option')].map((o) => o.textContent)).toEqual(['Unassigned', 'Ada Lovelace'])
    })
  })
})
