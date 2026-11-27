import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it, vi } from 'vitest'

import { NAV_ITEMS } from '../../app/navigation'
import { Sidebar } from './Sidebar'

function renderSidebar(path = '/') {
  return render(
    <MemoryRouter initialEntries={[path]}>
      <Sidebar open onClose={vi.fn()} />
    </MemoryRouter>,
  )
}

describe('Sidebar', () => {
  it('renders all twelve REVNEX sections in order', () => {
    renderSidebar()
    const nav = screen.getByRole('navigation', { name: 'Main navigation' })
    const labels = within(nav)
      .getAllByRole('link')
      .map((link) => link.textContent.replace(/Soon.*$/, '').trim())

    expect(labels).toEqual([
      'Overview',
      'Companies',
      'Leads & Contacts',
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
    expect(screen.getByRole('link', { name: /^Overview$/ })).toBeInTheDocument()
    expect(screen.getByRole('link', { name: /Companies.*coming in Sprint 3/ })).toBeInTheDocument()
  })

  it('highlights the active route', () => {
    renderSidebar('/renewals')
    expect(screen.getByRole('link', { name: /Renewals/ })).toHaveAttribute('aria-current', 'page')
    expect(screen.getByRole('link', { name: /^Overview$/ })).not.toHaveAttribute('aria-current')
  })
})
