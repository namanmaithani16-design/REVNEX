import { NavLink } from 'react-router'

const TABS = [
  { to: '/leads', label: 'Leads', end: true },
  { to: '/leads/contacts', label: 'Contacts', end: false },
] as const

export function LeadsContactsTabs() {
  return (
    <nav aria-label="Leads and contacts" className="mb-6 flex gap-1 border-b border-navy-700">
      {TABS.map((tab) => (
        <NavLink
          key={tab.to}
          to={tab.to}
          end={tab.end}
          className={({ isActive }) =>
            `-mb-px border-b-2 px-4 py-2 text-sm font-medium ${
              isActive
                ? 'border-blue-400 text-white'
                : 'border-transparent text-slate-400 hover:text-slate-200'
            }`
          }
        >
          {tab.label}
        </NavLink>
      ))}
    </nav>
  )
}
