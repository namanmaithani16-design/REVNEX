import { render, screen } from '@testing-library/react'
import { Banknote } from 'lucide-react'
import { describe, expect, it } from 'vitest'

import { StatCard } from './StatCard'

describe('StatCard', () => {
  it('formats numeric values with thousands separators (existing usage unchanged)', () => {
    render(<StatCard label="Companies" value={12345} icon={Banknote} hint="Accounts" />)
    expect(screen.getByText('12,345')).toBeInTheDocument()
    expect(screen.getByText('Accounts')).toBeInTheDocument()
  })

  it('shows a preformatted string value exactly as given', () => {
    render(<StatCard label="Open pipeline" value="$1,234.50" icon={Banknote} hint="USD, as of today" />)
    expect(screen.getByText('$1,234.50')).toBeInTheDocument()
  })

  it('renders an optional footer, and none by default', () => {
    const { rerender } = render(<StatCard label="Won" value={1} icon={Banknote} hint="h" />)
    expect(screen.queryByText('Last 90 days')).not.toBeInTheDocument()
    rerender(<StatCard label="Won" value={1} icon={Banknote} hint="h" footer="Last 90 days" />)
    expect(screen.getByText('Last 90 days')).toBeInTheDocument()
  })
})
