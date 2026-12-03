import { render, screen } from '@testing-library/react'
import { createMemoryRouter, RouterProvider, type RouteObject } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

import type { SystemStatusState } from '../hooks/useSystemStatusPolling'
import { makeAuth } from '../test/renderWithAuth'
import { AuthContext, type AuthContextValue } from './authContext'
import { BackendHealthContext } from './backendHealthContext'
import { routes } from './routes'

const HEALTH: SystemStatusState = {
  systemStatus: { status: 'online', health: null, readiness: null, checkedAt: null },
  isRefreshing: false,
  refresh: vi.fn(),
}

/** Direct navigation (= opening a URL or refreshing it) into the REAL route table. */
function openUrl(path: string, auth: AuthContextValue) {
  const router = createMemoryRouter(routes, { initialEntries: [path] })
  render(
    <AuthContext value={auth}>
      <BackendHealthContext value={HEALTH}>
        <RouterProvider router={router} />
      </BackendHealthContext>
    </AuthContext>,
  )
  return router
}

function allRoutes(list: RouteObject[]): RouteObject[] {
  return list.flatMap((route) => [route, ...allRoutes(route.children ?? [])])
}

describe('routes (Sprint 5.3e code splitting)', () => {
  it('every lazy route loads a page component from its own chunk', async () => {
    const lazy = allRoutes(routes).filter((route) => typeof route.lazy === 'function')
    expect(lazy.length).toBeGreaterThanOrEqual(20)
    for (const route of lazy) {
      const load = route.lazy as () => Promise<{ Component?: unknown }>
      const module = await load()
      expect(typeof module.Component, `route ${route.path ?? '(pathless)'}`).toBe('function')
    }
  })

  it('keeps the landing pages eager (Command Center, Login, OAuth callback, Not Found)', () => {
    const byPath = new Map(allRoutes(routes).map((route) => [route.index ? '(index)' : route.path, route]))
    for (const path of ['(index)', 'login', 'integrations/oauth/callback', '*']) {
      expect(byPath.get(path)?.element, path).toBeTruthy()
      expect(byPath.get(path)?.lazy, path).toBeUndefined()
    }
  })

  it('direct navigation to a lazy page while signed out redirects to the sign-in page', async () => {
    const router = openUrl('/companies', makeAuth({ status: 'anonymous', user: null, memberships: [] }))
    expect(await screen.findByRole('heading', { name: 'Sign in' })).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/login')
  })

  it('direct navigation to a lazy auth page renders it after its chunk loads', async () => {
    const router = openUrl('/forgot-password', makeAuth({ status: 'anonymous', user: null, memberships: [] }))
    expect(await screen.findByRole('heading', { name: 'Reset your password' })).toBeInTheDocument()
    expect(router.state.location.pathname).toBe('/forgot-password')
  })

  it('an unknown URL inside the app shows Not Found within the app layout', async () => {
    openUrl('/no-such-page', makeAuth())
    expect(await screen.findByRole('heading', { name: 'Page not found' })).toBeInTheDocument()
    expect(screen.getByRole('navigation', { name: 'Main navigation' })).toBeInTheDocument()
  })

  it('every route level has an error element (a failed chunk never shows the default error screen)', () => {
    const appLayout = allRoutes(routes).find((route) => route.path === '/')
    expect(appLayout?.children?.[0]?.errorElement).toBeTruthy()
    for (const root of routes) expect(root.errorElement).toBeTruthy()
  })
})
