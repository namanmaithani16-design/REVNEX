import { render, type RenderResult } from '@testing-library/react'
import type { ReactNode } from 'react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { vi } from 'vitest'

import { AuthContext, type AuthContextValue } from '../app/authContext'
import type { MembershipSummary, User } from '../types/api'

export const TEST_USER: User = {
  id: 'user-1',
  email: 'ada@example.com',
  first_name: 'Ada',
  last_name: 'Lovelace',
  is_active: true,
  is_verified: false,
  created_at: '2026-11-27T00:00:00Z',
  last_login_at: null,
}

export function membership(overrides: Partial<MembershipSummary> = {}): MembershipSummary {
  return {
    membership_id: 'membership-1',
    organization_id: 'org-1',
    organization_name: 'Analytical Engines',
    organization_slug: 'analytical-engines',
    role: 'owner',
    status: 'active',
    permissions: [
      'companies:read',
      'companies:create',
      'companies:update',
      'companies:delete',
      'leads:read',
      'leads:create',
      'leads:update_any',
      'leads:update_own',
      'records:assign',
    ],
    ...overrides,
  }
}

export function makeAuth(overrides: Partial<AuthContextValue> = {}): AuthContextValue {
  const memberships = overrides.memberships ?? [membership()]
  const activeMemberships = memberships.filter((m) => m.status === 'active')
  const activeOrganization =
    overrides.activeOrganization === undefined ? (activeMemberships[0] ?? null) : overrides.activeOrganization
  const permissions = new Set(activeOrganization?.permissions ?? [])
  return {
    status: 'authenticated',
    sessionEnded: false,
    user: TEST_USER,
    memberships,
    activeMemberships,
    activeOrganization,
    selectOrganization: vi.fn(),
    can: (permission: string) => permissions.has(permission),
    login: vi.fn(() => Promise.resolve()),
    register: vi.fn(() => Promise.resolve()),
    logout: vi.fn(() => Promise.resolve()),
    reload: vi.fn(() => Promise.resolve()),
    ...overrides,
  }
}

interface Options {
  auth?: AuthContextValue
  path?: string
  /** Route pattern the element is mounted at (defaults to `path`). */
  route?: string
  /** Extra routes, e.g. to assert where a redirect landed. */
  extraRoutes?: ReactNode
}

export function renderWithAuth(element: ReactNode, options: Options = {}): RenderResult {
  const path = options.path ?? '/'
  return render(
    <AuthContext value={options.auth ?? makeAuth()}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path={options.route ?? path.split('?')[0]} element={element} />
          {options.extraRoutes}
        </Routes>
      </MemoryRouter>
    </AuthContext>,
  )
}
