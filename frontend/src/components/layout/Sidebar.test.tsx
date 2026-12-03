import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

import { NAV_ITEMS } from '../../app/navigation'
import { Sidebar } from './Sidebar'

function renderSidebar(path = '/') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Sidebar open={false} onClose={vi.fn()} triggerRef={{ current: null }} />
    </MemoryRouter>,
  )
}

describe('Sidebar', () => {
  it('renders all thirteen REVNEX sections in order', () => {
    renderSidebar()
    const nav = screen.getByRole('navigation', { name: 'Main navigation' })
    const labels = within(nav)
      .getAllByRole('link')
      .map((link) => link.textContent.replace(/Soon.*$/, '').trim())

    expect(labels).toEqual([
      'Command Center',
      'Companies',
      'Leads & Contacts',
      'Activities', // Sprint 4B
      'Sales Pipeline',
      'Customer 360',
      'Data & Integrations',
      'AI Agents',
      'Automation Workflows',
      'Customer Risk',
      'Renewals',
      'Analytics & Reports',
      'Settings',
    ])
  })

  it('marks only unfinished modules as coming soon', () => {
    renderSidebar()
    const unavailable = NAV_ITEMS.filter((item) => !item.available)
    expect(screen.getAllByText('Soon')).toHaveLength(unavailable.length)
    // Built sections (Sprints 1-3): plain links without a "Soon" badge.
    for (const name of ['Command Center', 'Companies', 'Leads & Contacts', 'Activities', 'Data & Integrations', 'Settings']) {
      expect(screen.getByRole('link', { name: new RegExp(`^${name}$`) })).toBeInTheDocument()
    }
    // Unbuilt sections still say when they arrive.
    expect(screen.getByRole('link', { name: /Sales Pipeline.*coming in Sprint 4/ })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /AI Agents.*coming in Sprint 7/ })).toBeInTheDocument()
  })

  it('highlights the active route', () => {
    renderSidebar('/renewals')
    expect(screen.getByRole('link', { name: /Renewals/ })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('link', { name: /^Command Center$/ })).not.toHaveAttribute('aria-current')
  })
})
