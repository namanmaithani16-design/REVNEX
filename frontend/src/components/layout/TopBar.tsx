import { Menu } from 'lucide-react'

import { useBackendHealth } from '../../hooks/useBackendHealth'
import { BackendStatusIndicator } from '../BackendStatusIndicator'
import { OrganizationSwitcher } from './OrganizationSwitcher'
import { UserMenu } from './UserMenu'

interface TopBarProps {
  sidebarOpen: boolean
  onMenuClick: () => void
}

export function TopBar({ sidebarOpen, onMenuClick }: TopBarProps) {
  const { systemStatus } = useBackendHealth()
  return (
    <header className="sticky top-0 z-20 flex h-16 items-center gap-3 border-b border-navy-700 bg-navy-950/80 px-4 backdrop-blur sm:px-6">
      <button
        type="button"
        onClick={onMenuClick}
        className="rounded-md p-2 text-slate-400 hover:bg-navy-800 hover:text-white lg:hidden"
        aria-label="Open navigation"
        aria-controls="app-sidebar"
        aria-expanded={sidebarOpen}
      >
        <Menu className="size-5" aria-hidden="true" />
      </button>
      <OrganizationSwitcher />
      <div className="ml-auto flex items-center gap-3">
        <div className="hidden sm:block">
          <BackendStatusIndicator status={systemStatus.status} />
        </div>
        <UserMenu />
      </div>
    </header>
  )
}
