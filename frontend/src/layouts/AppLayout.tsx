import { useCallback, useRef, useState } from 'react'
import { Outlet, useLocation } from 'react-router'

import { Sidebar } from '../components/layout/Sidebar'
import { TopBar } from '../components/layout/TopBar'
import { useAuth } from '../hooks/useAuth'

export function AppLayout() {
  // The drawer is open only for the location it was opened at, so any route
  // change (a link, or the browser's back button) closes it.
  const { key: locationKey } = useLocation()
  const [openedAt, setOpenedAt] = useState<string | null>(null)
  const drawerOpen = openedAt === locationKey
  const closeDrawer = useCallback(() => {
    setOpenedAt(null)
  }, [])
  const menuButtonRef = useRef<HTMLButtonElement>(null)
  const { activeOrganization } = useAuth()

  return (
    <div className="min-h-screen bg-navy-950 bg-[radial-gradient(ellipse_at_top_right,rgba(99,102,241,0.10),transparent_50%)]">
      <a
        href="#main-content"
        inert={drawerOpen}
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-blue-600 focus:px-3 focus:py-2 focus:text-white"
      >
        Skip to content
      </a>
      <Sidebar open={drawerOpen} onClose={closeDrawer} triggerRef={menuButtonRef} />
      {/* Inert behind the modal drawer: no clicks, focus or screen-reader access. */}
      <div className="xl:pl-64" inert={drawerOpen}>
        <TopBar
          sidebarOpen={drawerOpen}
          menuButtonRef={menuButtonRef}
          onMenuClick={() => {
            setOpenedAt(locationKey)
          }}
        />
        {/* Keyed by organization: switching organizations remounts the page,
            so no data from the previous organization stays on screen. */}
        <main
          key={activeOrganization?.organization_id ?? 'none'}
          id="main-content"
          className="mx-auto max-w-7xl px-4 py-8 sm:px-6 lg:px-8"
        >
          <Outlet />
        </main>
      </div>
    </div>
  )
}
