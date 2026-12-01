import { screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { formatExactMoney } from '../../lib/labels'
import * as revenueService from '../../services/revenueService'
import { companiesOf } from '../../test/revenueFixtures'
import { renderWithAuth } from '../../test/renderWithAuth'
import { TopCompaniesPanel } from './TopCompaniesPanel'

vi.mock('../../services/revenueService')

afterEach(() => {
  vi.resetAllMocks()
})

describe('TopCompaniesPanel', () => {
  it('lists the top companies by OPEN pipeline in one currency, never period-filtered', async () => {
    vi.mocked(revenueService.getRevenueByCompany).mockResolvedValue(companiesOf('USD'))
    renderWithAuth(<TopCompaniesPanel currency="USD" />)
    expect(await screen.findByRole('link', { name: 'Acme' })).toHaveAttribute('href', '/companies/c1')
    expect(screen.getByText(formatExactMoney('2000.00', 'USD'))).toBeInTheDocument()
    expect(revenueService.getRevenueByCompany).toHaveBeenCalledWith(
      { currency: 'USD', status: 'open', page_size: 5 },
      expect.any(AbortSignal),
    )
  })

  it('offers a working retry after an error (regression: there was no retry)', async () => {
    vi.mocked(revenueService.getRevenueByCompany)
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce(companiesOf('USD'))
    renderWithAuth(<TopCompaniesPanel currency="USD" />)
    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }))
    expect(await screen.findByRole('link', { name: 'Acme' })).toBeInTheDocument()
    expect(revenueService.getRevenueByCompany).toHaveBeenCalledTimes(2)
  })
})
