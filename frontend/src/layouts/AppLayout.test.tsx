import { act, render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { StrictMode, useEffect, useState } from 'react'
import { createMemoryRouter, RouterProvider } from 'react-router'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { AuthContext } from '../app/authContext'
import { BackendHealthContext } from '../app/backendHealthContext'
import { PERMANENT_SIDEBAR_QUERY } from '../hooks/useModalDrawer'
import type { SystemStatusState } from '../hooks/useSystemStatusPolling'
import { makeAuth, membership } from '../test/renderWithAuth'
import type { MembershipSummary } from '../types/api'
import { AppLayout } from './AppLayout'

const HEALTH: SystemStatusState = {
  systemStatus: { status: 'online', health: null, readiness: null, checkedAt: null },
  isRefreshing: false,
  refresh: vi.fn(),
}
const ORG_A = membership({ organization_id: 'org-a', organization_name: 'Org A' })
const ORG_B = membership({ membership_id: 'membership-2', organization_id: 'org-b', organization_name: 'Org B' })

const mounts = { count: 0 }

/** A controllable viewport (jsdom has no matchMedia). */
const viewport = { wide: false, listeners: new Set<() => void>() }

beforeEach(() => {
  viewport.wide = false
  viewport.listeners.clear()
  vi.stubGlobal('matchMedia', (query: string) => ({
    media: query,
    get matches() {
      return viewport.wide
    },
    addEventListener: (_type: string, listener: () => void) => viewport.listeners.add(listener),
    removeEventListener: (_type: string, listener: () => void) => viewport.listeners.delete(listener),
  }))
})

afterEach(() => {
  vi.unstubAllGlobals()
})

/** A page with local state, as every real page has (loaded data, filters). */
function StatefulPage() {
  const [loadedFor] = useState(() => `instance ${String(++mounts.count)}`)
  useEffect(() => undefined, [])
  return <p>{loadedFor}</p>
}

function tree(router: ReturnType<typeof createMemoryRouter>, active: MembershipSummary) {
  return (
    <AuthContext value={makeAuth({ memberships: [ORG_A, ORG_B], activeOrganization: active })}>
      <BackendHealthContext value={HEALTH}>
        <RouterProvider router={router} />
      </BackendHealthContext>
    </AuthContext>
  )
}

describe('AppLayout organization switch (the primary safeguard)', () => {
  it('remounts the page for the new organization, so no previous state or data survives', () => {
    mounts.count = 0
    const router = createMemoryRouter([{ path: '/', element: <AppLayout />, children: [{ index: true, element: <StatefulPage /> }] }])
    const { rerender } = render(tree(router, ORG_A))
    expect(screen.getByText('instance 1')).toBeInTheDocument()

    rerender(tree(router, ORG_A)) // same organization: nothing remounts
    expect(screen.getByText('instance 1')).toBeInTheDocument()

    rerender(tree(router, ORG_B))
    expect(screen.queryByText('instance 1')).not.toBeInTheDocument()
    expect(screen.getByText('instance 2')).toBeInTheDocument()
    expect(screen.getByRole('navigation', { name: 'Main navigation' })).toBeInTheDocument()
  })
})

describe('AppLayout top bar on narrow phones', () => {
  it('the organization picker shrinks; the menu button and the user menu never do', () => {
    const router = createMemoryRouter([{ path: '/', element: <AppLayout />, children: [{ index: true, element: <p>Page</p> }] }])
    render(tree(router, ORG_A))
    const picker = screen.getByRole('combobox', { name: 'Organization' })
    expect(picker).toHaveClass('min-w-0')
    expect(picker.parentElement).toHaveClass('flex', 'min-w-0')
    expect(screen.getByRole('button', { name: 'Open navigation' })).toHaveClass('shrink-0')
    expect(screen.getByRole('button', { name: 'Sign out' }).closest('header > div')).toHaveClass('shrink-0')
    expect(screen.getByRole('option', { name: /Org B/ })).toBeInTheDocument() // still a full picker
  })
})

describe('AppLayout navigation drawer (below 1280px) and permanent sidebar (from 1280px)', () => {
  function renderLayout() {
    const router = createMemoryRouter([{ path: '/', element: <AppLayout />, children: [{ index: true, element: <p>Page</p> }, { path: 'companies', element: <p>Companies page</p> }] }])
    render(tree(router, ORG_A))
    return router
  }

  it('the menu button opens the drawer and the close button closes it', async () => {
    renderLayout()
    const menu = screen.getByRole('button', { name: 'Open navigation' })
    expect(menu).toHaveAttribute('aria-expanded', 'false')
    expect(menu).toHaveAttribute('aria-controls', 'app-sidebar')
    await userEvent.click(menu)
    expect(menu).toHaveAttribute('aria-expanded', 'true')
    await userEvent.click(screen.getByRole('button', { name: 'Close navigation' }))
    expect(menu).toHaveAttribute('aria-expanded', 'false')
  })

  it('choosing a page in the drawer navigates and closes the drawer', async () => {
    const router = renderLayout()
    const menu = screen.getByRole('button', { name: 'Open navigation' })
    await userEvent.click(menu)
    const nav = screen.getByRole('navigation', { name: 'Main navigation' })
    await userEvent.click(within(nav).getByRole('link', { name: 'Companies' }))
    expect(router.state.location.pathname).toBe('/companies')
    expect(screen.getByText('Companies page')).toBeInTheDocument()
    expect(menu).toHaveAttribute('aria-expanded', 'false')
  })

  it('switches between drawer and permanent sidebar at ONE breakpoint (xl = 1280px) everywhere', () => {
    renderLayout()
    // The four pieces must agree, or tablets would get a hidden sidebar without a
    // menu button (or a permanent sidebar overlapping the page).
    const sidebar = document.getElementById('app-sidebar')
    expect(sidebar?.className).toContain('xl:translate-x-0')
    expect(screen.getByRole('button', { name: 'Open navigation' }).className).toContain('xl:hidden')
    expect(screen.getByRole('button', { name: 'Close navigation' }).className).toContain('xl:hidden')
    expect(screen.getByRole('main').parentElement?.className).toContain('xl:pl-64')
    for (const element of [sidebar, screen.getByRole('main').parentElement]) {
      expect(element?.className).not.toMatch(/\blg:(pl-64|translate-x-0|hidden)\b/)
    }
  })
})

describe('AppLayout navigation drawer: modal keyboard behaviour', () => {
  function layoutRouter() {
    return createMemoryRouter(
      [
        {
          path: '/',
          element: <AppLayout />,
          children: [
            { index: true, element: <button type="button">Page button</button> },
            { path: 'companies', element: <p>Companies page</p> },
            // A lazy page whose chunk is still downloading.
            { path: 'settings', lazy: () => new Promise<never>(() => undefined) },
          ],
        },
      ],
      { initialEntries: ['/companies', '/'], initialIndex: 1 },
    )
  }

  async function openDrawer({ strict = false } = {}) {
    const router = layoutRouter()
    const app = tree(router, ORG_A)
    const view = render(strict ? <StrictMode>{app}</StrictMode> : app)
    const menu = screen.getByRole('button', { name: 'Open navigation' })
    await userEvent.click(menu)
    const drawer = screen.getByRole('dialog', { name: 'Navigation menu' })
    const close = within(drawer).getByRole('button', { name: 'Close navigation' })
    const last = within(drawer).getAllByRole('link').at(-1)
    if (!last) throw new Error('no links in the drawer')
    const page = screen.getByRole('main').parentElement
    if (!page) throw new Error('no page wrapper')
    return { router, view, menu, drawer, close, last, page }
  }

  function expectClosed(menu: HTMLElement) {
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(menu).toHaveAttribute('aria-expanded', 'false')
    expect(document.body.style.overflow).toBe('')
    expect(viewport.listeners.size).toBe(0)
  }

  it('opening makes it a labelled modal dialog and moves focus into it', async () => {
    const { menu, drawer, close } = await openDrawer()
    expect(menu).toHaveAttribute('aria-haspopup', 'dialog')
    expect(drawer).toHaveAttribute('aria-modal', 'true')
    expect(close).toHaveFocus()
  })

  it('Tab and Shift+Tab stay inside the drawer, in both directions', async () => {
    const { drawer, close, last } = await openDrawer()
    await userEvent.tab({ shift: true })
    expect(last).toHaveFocus() // first -> last
    await userEvent.tab()
    expect(close).toHaveFocus() // last -> first
    const stops = within(drawer).getAllByRole('link').length + 1
    for (let i = 0; i < stops * 2; i += 1) {
      await userEvent.tab()
      expect(drawer.contains(document.activeElement)).toBe(true)
    }
    expect(close).toHaveFocus() // two full rounds
  })

  it('Tab returns to the drawer when focus was lost (e.g. a click on plain text)', async () => {
    const { close } = await openDrawer()
    close.blur()
    expect(document.body).toHaveFocus()
    await userEvent.tab()
    expect(close).toHaveFocus()
  })

  it('Escape closes it and returns focus to the menu button', async () => {
    const { menu, drawer } = await openDrawer()
    await userEvent.keyboard('{Escape}')
    expectClosed(menu)
    expect(menu).toHaveFocus()
    // Closed: the key listener is gone, so Tab moves on through the page as usual.
    await userEvent.tab()
    expect(menu).not.toHaveFocus()
    expect(drawer.contains(document.activeElement)).toBe(false)
  })

  it('the close button and the backdrop close it and return focus', async () => {
    const { menu, close } = await openDrawer()
    await userEvent.click(close)
    expectClosed(menu)
    expect(menu).toHaveFocus()

    await userEvent.click(menu)
    await userEvent.click(screen.getByTestId('drawer-backdrop'))
    expectClosed(menu)
    expect(menu).toHaveFocus()
  })

  it('choosing a link navigates, closes it and returns focus to the menu button', async () => {
    const { router, menu, drawer } = await openDrawer()
    await userEvent.click(within(drawer).getByRole('link', { name: 'Companies' }))
    expect(router.state.location.pathname).toBe('/companies')
    expect(await screen.findByText('Companies page')).toBeInTheDocument()
    expectClosed(menu)
    expect(menu).toHaveFocus()
  })

  it('choosing a lazy page closes it at once, while the page is still downloading', async () => {
    const { router, menu, drawer } = await openDrawer()
    await userEvent.click(within(drawer).getByRole('link', { name: 'Settings' }))
    expect(router.state.navigation.state).toBe('loading')
    expect(router.state.location.pathname).toBe('/')
    expectClosed(menu)
    expect(menu).toHaveFocus()
  })

  it('the keyboard works on links too, including the link of the current page', async () => {
    const { router, menu, drawer } = await openDrawer()
    within(drawer).getByRole('link', { name: 'Command Center' }).focus()
    await userEvent.keyboard('{Enter}')
    expect(router.state.location.pathname).toBe('/')
    expectClosed(menu)
    expect(menu).toHaveFocus()
  })

  it('the browser back button closes it and returns focus', async () => {
    const { router, menu } = await openDrawer()
    await act(() => router.navigate(-1))
    expect(await screen.findByText('Companies page')).toBeInTheDocument()
    expectClosed(menu)
    expect(menu).toHaveFocus()
  })

  it('makes the page behind inert and stops it scrolling, only while open', async () => {
    const { menu, page } = await openDrawer()
    const skipLink = screen.getByText('Skip to content')
    expect(page).toHaveAttribute('inert')
    expect(page).toContainElement(screen.getByText('Page button'))
    expect(page).toContainElement(menu)
    expect(skipLink).toHaveAttribute('inert')
    expect(document.body.style.overflow).toBe('hidden')
    await userEvent.keyboard('{Escape}')
    expect(page).not.toHaveAttribute('inert')
    expect(skipLink).not.toHaveAttribute('inert')
    expectClosed(menu)
  })

  it('growing to the permanent-sidebar width closes it, so the page is never left inert', async () => {
    const { menu, page } = await openDrawer()
    expect(PERMANENT_SIDEBAR_QUERY).toBe('(min-width: 80rem)') // Tailwind xl = 1280px
    viewport.wide = true
    act(() => {
      for (const listener of [...viewport.listeners]) listener()
    })
    expectClosed(menu)
    expect(page).not.toHaveAttribute('inert')
  })

  it('closed, it is the plain sidebar: no dialog, hidden below xl, visible from xl', async () => {
    const { menu } = await openDrawer()
    await userEvent.keyboard('{Escape}')
    const sidebar = document.getElementById('app-sidebar')
    expect(sidebar).not.toHaveAttribute('role')
    expect(sidebar).not.toHaveAttribute('aria-modal')
    // `invisible` removes the closed drawer's links from the Tab order; xl restores them.
    expect(sidebar).toHaveClass('invisible', 'xl:visible', 'xl:translate-x-0')
    await userEvent.click(menu)
    expect(sidebar).toHaveClass('visible')
    expect(sidebar).not.toHaveClass('invisible')
  })

  it('works under StrictMode (effects run twice) and cleans up when unmounted while open', async () => {
    const { view, menu, close } = await openDrawer({ strict: true })
    expect(close).toHaveFocus()
    await userEvent.keyboard('{Escape}')
    expectClosed(menu)
    expect(menu).toHaveFocus()
    await userEvent.click(menu)
    view.unmount()
    expect(document.body.style.overflow).toBe('')
    expect(viewport.listeners.size).toBe(0)
  })
})
