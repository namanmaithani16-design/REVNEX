import { render, screen } from '@testing-library/react'
import { MemoryRouter, Route, Routes } from 'react-router'
import { describe, expect, it } from 'vitest'

import { AuthContext, type AuthContextValue } from '../../app/authContext'
import { makeAuth, membership } from '../../test/renderWithAuth'
import { RedirectIfAuthenticated, RequireAuth, RequireOrganization } from './RouteGuards'

function renderAt(path: string, auth: AuthContextValue) {
  render(
    <AuthContext value={auth}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route element={<RedirectIfAuthenticated />}>
            <Route path="/login" element={<p>Login page</p>} />
          </Route>
          <Route element={<RequireAuth />}>
            <Route path="/onboarding" element={<p>Onboarding page</p>} />
            <Route element={<RequireOrganization />}>
              <Route path="/" element={<p>Dashboard</p>} />
              <Route path="/companies" element={<p>Companies page</p>} />
            </Route>
          </Route>
        </Routes>
      </MemoryRouter>
    </AuthContext>,
  )
}

describe('route guards', () => {
  it('sends anonymous visitors to the login page', () => {
    renderAt('/companies', makeAuth({ status: 'anonymous', user: null, memberships: [] }))
    expect(screen.getByText('Login page')).toBeInTheDocument()
    expect(screen.queryByText('Companies page')).not.toBeInTheDocument()
  })

  it('shows a loading state while the session is being restored', () => {
    renderAt('/companies', makeAuth({ status: 'loading' }))
    expect(screen.getByRole('status')).toHaveTextContent('Loading REVNEX')
    expect(screen.queryByText('Companies page')).not.toBeInTheDocument()
    expect(screen.queryByText('Login page')).not.toBeInTheDocument()
  })

  it('lets signed-in members with an organization through', () => {
    renderAt('/companies', makeAuth())
    expect(screen.getByText('Companies page')).toBeInTheDocument()
  })

  it('sends users without an active organization to onboarding', () => {
    const invited = membership({ status: 'invited' })
    renderAt('/companies', makeAuth({ memberships: [invited], activeOrganization: null }))
    expect(screen.getByText('Onboarding page')).toBeInTheDocument()
  })

  it('redirects signed-in users away from the login page', () => {
    renderAt('/login', makeAuth())
    expect(screen.getByText('Dashboard')).toBeInTheDocument()
  })
})
