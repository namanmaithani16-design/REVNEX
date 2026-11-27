import { useState } from 'react'
import { Outlet } from 'react-router'

import { Sidebar } from '../components/layout/Sidebar'
import { TopBar } from '../components/layout/TopBar'
import { useAuth } from '../hooks/useAuth'

export function AppLayout() {
  const [sidebarOpen, setSidebarOpen] = useState(false)
  const { activeOrganization } = useAuth()

  return (
    <div className="min-h-screen bg-navy-950 bg-[radial-gradient(ellipse_at_top_right,rgba(99,102,241,0.10),transparent_50%)]">
      <a
        href="#main-content"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-blue-600 focus:px-3 focus:py-2 focus:text-white"
      >
        Skip to content
      </a>
      <Sidebar
        open={sidebarOpen}
        onClose={() => {
          setSidebarOpen(false)
        }}
      />
      <div className="lg:pl-64">
        <TopBar
          sidebarOpen={sidebarOpen}
          onMenuClick={() => {
            setSidebarOpen(true)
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
