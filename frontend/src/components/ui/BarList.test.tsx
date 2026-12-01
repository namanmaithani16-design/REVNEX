import { render, screen, within } from '@testing-library/react'
import { MemoryRouter } from 'react-router'
import { describe, expect, it } from 'vitest'

import { BarList } from './BarList'

function widths(): string[] {
  return screen.getAllByTestId('bar').map((bar) => bar.style.width)
}

describe('BarList', () => {
  it('lists every item with its text value and proportional bars', () => {
    render(
      <BarList
        label="Open pipeline by stage in USD"
        empty="none"
        items={[
          { key: 'a', label: 'Discovery', value: 400, display: '$400.00' },
          { key: 'b', label: 'Proposal', value: 100, display: '$100.00' },
          { key: 'c', label: 'Closing', value: 0, display: '$0.00' },
        ]}
      />,
    )
    const list = screen.getByRole('list', { name: 'Open pipeline by stage in USD' })
    expect(within(list).getAllByRole('listitem')).toHaveLength(3)
    expect(screen.getByText('$400.00')).toBeInTheDocument()
    expect(widths()).toEqual(['100%', '25%', '0%'])
  })

  it('gives a tiny non-zero value a visible sliver', () => {
    render(
      <BarList
        label="x"
        empty="none"
        items={[
          { key: 'a', label: 'Big', value: 10000, display: '10000' },
          { key: 'b', label: 'Tiny', value: 1, display: '1' },
        ]}
      />,
    )
    expect(widths()).toEqual(['100%', '2%'])
  })

  it('renders no bars when every value is zero (no division by zero)', () => {
    render(<BarList label="x" empty="none" items={[{ key: 'a', label: 'A', value: 0, display: '0' }]} />)
    expect(widths()).toEqual(['0%'])
  })

  it('renders the empty content when there are no items', () => {
    render(<BarList label="x" empty={<p>No open pipeline.</p>} items={[]} />)
    expect(screen.getByText('No open pipeline.')).toBeInTheDocument()
    expect(screen.queryByRole('list')).not.toBeInTheDocument()
  })

  it('links items that have an href', () => {
    render(
      <MemoryRouter>
        <BarList
          label="x"
          empty="none"
          items={[{ key: 'a', label: 'Acme', value: 5, display: '5', href: '/companies/1' }]}
        />
      </MemoryRouter>,
    )
    expect(screen.getByRole('link', { name: /Acme/ })).toHaveAttribute('href', '/companies/1')
  })
})
