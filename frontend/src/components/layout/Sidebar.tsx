import { X } from 'lucide-react'
import { useRef, type RefObject } from 'react'
import { NavLink } from 'react-router'

import { appConfig } from '../../app/config'
import { NAV_GROUPS } from '../../app/navigation'
import { useModalDrawer } from '../../hooks/useModalDrawer'

interface SidebarProps {
  open: boolean
  /** Must be stable (useCallback). */
  onClose: () => void
  /** The menu button: focus returns to it when the drawer closes. */
  triggerRef: RefObject<HTMLElement | null>
}

function BrandMark() {
  return (
    <div className="flex items-center gap-3">
      <span
        aria-hidden="true"
        className="grid size-9 place-items-center rounded-lg bg-gradient-to-br from-blue-500 to-violet-500 text-sm font-bold text-white shadow-md shadow-violet-900/40"
      >
        R
      </span>
      <div className="leading-tight">
        <p className="text-base font-bold tracking-wide text-white">{appConfig.appName}</p>
        <p className="text-[11px] text-slate-400">Revenue Intelligence</p>
      </div>
    </div>
  )
}

/**
 * The main navigation: permanent from xl (1280px), a MODAL drawer below.
 * `open` only ever applies to the drawer. Closed, the drawer is `invisible`
 * below xl, so its links cannot be reached with Tab or a screen reader.
 */
export function Sidebar({ open, onClose, triggerRef }: SidebarProps) {
  const drawerRef = useRef<HTMLElement>(null)
  useModalDrawer({ open, onClose, drawerRef, triggerRef })
  return (
    <>
      {/* Drawer overlay (below xl = 1280px: phones, tablets, small laptops) */}
      <div
        aria-hidden="true"
        data-testid="drawer-backdrop"
        onClick={onClose}
        className={`fixed inset-0 z-30 bg-black/60 backdrop-blur-sm transition-opacity xl:hidden ${
          open ? 'opacity-100' : 'pointer-events-none opacity-0'
        }`}
      />
      <aside
        ref={drawerRef}
        id="app-sidebar"
        {...(open ? { role: 'dialog', 'aria-modal': true, 'aria-label': 'Navigation menu' } : {})}
        // Closing keeps the drawer visible until it has slid out; opening shows it at
        // once (a hidden element cannot receive focus).
        className={`fixed inset-y-0 left-0 z-40 flex w-64 flex-col border-r border-navy-700 bg-navy-900 xl:visible xl:translate-x-0 ${
          open
            ? 'visible translate-x-0 transition-transform'
            : 'invisible -translate-x-full transition-[translate,visibility]'
        }`}
      >
        <div className="flex h-16 items-center justify-between border-b border-navy-700 px-5">
          <BrandMark />
          <button
            type="button"
            onClick={onClose}
            className="rounded-md p-1.5 text-slate-400 hover:bg-navy-800 hover:text-white xl:hidden"
            aria-label="Close navigation"
          >
            <X className="size-5" aria-hidden="true" />
          </button>
        </div>

        <nav aria-label="Main navigation" className="flex-1 overflow-y-auto px-3 py-4 [scrollbar-color:var(--color-navy-600)_transparent] [scrollbar-width:thin]">
          {NAV_GROUPS.map((group) => (
            <div key={group.label} className="mb-5">
              <p className="px-3 pb-2 text-[11px] font-semibold tracking-wider text-slate-500 uppercase">
                {group.label}
              </p>
              <ul className="space-y-0.5">
                {group.items.map((item) => (
                  <li key={item.key}>
                    <NavLink
                      to={item.path}
                      end={item.path === '/'}
                      onClick={onClose}
                      className={({ isActive }) =>
                        `group flex items-center gap-3 rounded-lg px-3 py-2 text-sm transition-colors ${
                          isActive
                            ? 'bg-gradient-to-r from-blue-500/15 to-violet-500/10 font-medium text-white ring-1 ring-inset ring-blue-500/20'
                            : 'text-slate-400 hover:bg-navy-800 hover:text-slate-100'
                        }`
                      }
                    >
                      <item.icon aria-hidden="true" className="size-4 shrink-0" />
                      <span className="flex-1 truncate">{item.label}</span>
                      {!item.available && (
                        <span className="rounded bg-navy-800 px-1.5 py-0.5 text-[10px] font-medium text-slate-500 ring-1 ring-inset ring-navy-600">
                          Soon
                          <span className="sr-only"> (coming in Sprint {item.plannedSprint})</span>
                        </span>
                      )}
                    </NavLink>
                  </li>
                ))}
              </ul>
            </div>
          ))}
        </nav>

        <div className="border-t border-navy-700 px-5 py-4 text-[11px] leading-relaxed text-slate-500">
          {appConfig.tagline}
        </div>
      </aside>
    </>
  )
}
