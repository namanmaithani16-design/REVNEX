import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { MemoryRouter, useLocation } from 'react-router'
import { describe, expect, it } from 'vitest'

import { CommandCenterFilters } from './CommandCenterFilters'

function Location() {
  return <output data-testid="search">{useLocation().search}</output>
}

function setup(currencies: string[], currency: string | null, initial = '/?keep=1') {
  render(
    <MemoryRouter initialEntries={[initial]}>
      <CommandCenterFilters currencies={currencies} currency={currency} />
      <Location />
    </MemoryRouter>,
  )
}

describe('CommandCenterFilters', () => {
  it('offers only the supported currencies, one at a time', () => {
    setup(['USD', 'EUR'], 'USD')
    const select = screen.getByLabelText('Currency')
    expect(select).toHaveValue('USD')
    expect([...select.querySelectorAll('option')].map((o) => o.textContent)).toEqual(['EUR', 'USD'])
  })

  it('writes the chosen currency and period to the URL, keeping other parameters', async () => {
    setup(['USD', 'EUR'], 'USD')
    await userEvent.selectOptions(screen.getByLabelText('Currency'), 'EUR')
    expect(screen.getByTestId('search')).toHaveTextContent('?keep=1&currency=EUR')
    await userEvent.selectOptions(screen.getByLabelText('Won / lost period'), 'ytd')
    expect(screen.getByTestId('search')).toHaveTextContent('?keep=1&currency=EUR&period=ytd')
  })

  it('reads the period from the URL and hides the currency choice without currencies', () => {
    setup([], null, '/?period=all')
    expect(screen.queryByLabelText('Currency')).not.toBeInTheDocument()
    expect(screen.getByLabelText('Won / lost period')).toHaveValue('all')
  })
})
