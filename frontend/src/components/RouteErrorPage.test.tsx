import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createMemoryRouter, Outlet, RouterProvider } from 'react-router'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { isChunkLoadError } from '../lib/chunkErrors'
import { reloadPage } from '../lib/reloadPage'
import { RouteErrorPage } from './RouteErrorPage'

vi.mock('../lib/reloadPage', () => ({ reloadPage: vi.fn() }))

afterEach(() => {
  vi.resetAllMocks()
})

/** A layout that must stay visible around the error (as AppLayout does). */
function Layout() {
  return (
    <div>
      <nav aria-label="Main navigation">Sidebar</nav>
      <Outlet />
    </div>
  )
}

function renderFailingRoute(lazy: () => Promise<never>) {
  const router = createMemoryRouter(
    [
      {
        path: '/',
        element: <Layout />,
        children: [{ errorElement: <RouteErrorPage />, children: [{ path: 'page', lazy }] }],
      },
    ],
    { initialEntries: ['/page'] },
  )
  return render(<RouterProvider router={router} />)
}

describe('RouteErrorPage', () => {
  it('recognizes chunk-load failures of every major browser', () => {
    expect(isChunkLoadError(new TypeError('Failed to fetch dynamically imported module: https://x/assets/a.js'))).toBe(true)
    expect(isChunkLoadError(new TypeError('error loading dynamically imported module: https://x/a.js'))).toBe(true)
    expect(isChunkLoadError(new TypeError('Importing a module script failed.'))).toBe(true)
    expect(isChunkLoadError(new Error('Cannot read properties of undefined'))).toBe(false)
    expect(isChunkLoadError(null)).toBe(false)
  })

  it('offers a reload when a lazy page chunk fails to load', async () => {
    renderFailingRoute(() => Promise.reject(new TypeError('Failed to fetch dynamically imported module: https://x/a.js')))
    expect(await screen.findByRole('heading', { name: "This page couldn't load" })).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Reload' }))
    expect(reloadPage).toHaveBeenCalledTimes(1)
    expect(screen.getByRole('link', { name: 'Back to Command Center' })).toHaveAttribute('href', '/')
    // The error renders INSIDE the layout: navigation stays usable.
    expect(screen.getByRole('navigation', { name: 'Main navigation' })).toBeInTheDocument()
  })

  it('shows a generic message for other errors, never the error details', async () => {
    renderFailingRoute(() => Promise.reject(new Error('secret internal detail 42')))
    expect(await screen.findByRole('heading', { name: 'Something went wrong on this page' })).toBeInTheDocument()
    expect(screen.queryByText(/secret internal detail/)).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Reload' })).toBeInTheDocument()
  })

  it('says "Page not found" for a 404 response, without a reload button', async () => {
    const router = createMemoryRouter(
      [
        {
          path: '/',
          errorElement: <RouteErrorPage />,
          loader: () => {
            // eslint-disable-next-line @typescript-eslint/only-throw-error -- React Router's documented 404 pattern
            throw new Response('', { status: 404 })
          },
          element: <p>never</p>,
        },
      ],
      { initialEntries: ['/'] },
    )
    render(<RouterProvider router={router} />)
    expect(await screen.findByRole('heading', { name: 'Page not found' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Reload' })).not.toBeInTheDocument()
  })
})
