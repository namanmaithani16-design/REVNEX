import { render, screen } from '@testing-library/react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

import type { SystemStatusState } from '../hooks/useSystemStatusPolling'
import { makeAuth } from '../test/renderWithAuth'
import { AuthContext } from './authContext'
import { BackendHealthContext } from './backendHealthContext'
import { routes } from './routes'

// Simulates a page chunk that cannot be fetched (e.g. REVNEX was redeployed
// while the tab was open): loading the Activities page fails with the
// browser's chunk error. (A throwing mock FACTORY would be re-wrapped by
// Vitest, so the error is raised when the lazy route reads the export.)
vi.mock('../pages/activities/ActivitiesPage', () => ({
  get ActivitiesPage(): never {
    throw new TypeError('Failed to fetch dynamically imported module: /assets/ActivitiesPage-old.js')
  },
}))

const HEALTH: SystemStatusState = {
  systemStatus: { status: 'online', health: null, readiness: null, checkedAt: null },
  isRefreshing: false,
  refresh: vi.fn(),
}

describe('lazy chunk failure recovery', () => {
  it('shows the reload screen INSIDE the app layout, so navigation stays usable', async () => {
    const router = createMemoryRouter(routes, { initialEntries: ['/activities'] })
    render(
      <AuthContext value={makeAuth()}>
        <BackendHealthContext value={HEALTH}>
          <RouterProvider router={router} />
        </BackendHealthContext>
      </AuthContext>,
    )
    expect(await screen.findByRole('button', { name: 'Reload' })).toBeInTheDocument()
    expect(screen.getByRole('heading', { name: "This page couldn't load" })).toBeInTheDocument()
    expect(screen.getByRole('navigation', { name: 'Main navigation' })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Back to Command Center' })).toHaveAttribute('href', '/')
  })
})
