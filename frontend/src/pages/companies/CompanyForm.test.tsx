import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AxiosError, AxiosHeaders } from 'axios'
import { describe, expect, it, vi } from 'vitest'

import { renderWithAuth } from '../../test/renderWithAuth'
import type { Company } from '../../types/api'
import { CompanyForm } from './CompanyForm'

function renderForm(onSubmit = vi.fn(() => Promise.resolve()), company?: Company) {
  renderWithAuth(
    <CompanyForm
      submitLabel="Save"
      cancelTo="/companies"
      onSubmit={onSubmit}
      {...(company ? { company } : {})}
    />,
    { path: '/companies/new' },
  )
  return onSubmit
}

describe('CompanyForm', () => {
  it('requires a name and validates formats before submitting', async () => {
    const onSubmit = renderForm()
    await userEvent.type(screen.getByLabelText(/^Domain/), 'not a domain')
    await userEvent.type(screen.getByLabelText(/^Website/), 'acme.com')
    await userEvent.type(screen.getByLabelText(/^Employees/), '-3')
    await userEvent.type(screen.getByLabelText(/^Annual revenue/), '12.345')
    await userEvent.type(screen.getByLabelText(/^LinkedIn/), 'https://example.com/acme')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    expect(screen.getByText('Name is required.')).toBeInTheDocument()
    expect(screen.getByText('Enter a domain such as acme.com.')).toBeInTheDocument()
    expect(screen.getByText(/full URL starting with http/)).toBeInTheDocument()
    expect(screen.getByText(/whole number of 0 or more/)).toBeInTheDocument()
    expect(screen.getByText(/at most 2 decimals/)).toBeInTheDocument()
    expect(screen.getByText('Must be a linkedin.com URL.')).toBeInTheDocument()
    expect(onSubmit).not.toHaveBeenCalled()
  })

  it('submits cleaned values, sending null for empty optional fields', async () => {
    const onSubmit = renderForm()
    await userEvent.type(screen.getByLabelText(/Company name/), '  Acme  ')
    await userEvent.type(screen.getByLabelText(/^Domain/), 'acme.com')
    await userEvent.type(screen.getByLabelText(/^Employees/), '250')
    await userEvent.type(screen.getByLabelText(/^Annual revenue/), '1250000.50')
    await userEvent.type(screen.getByLabelText(/^Country/), 'us')
    await userEvent.selectOptions(screen.getByLabelText(/Lifecycle stage/), 'customer')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1)
    })
    expect(onSubmit).toHaveBeenCalledWith(
      expect.objectContaining({
        name: 'Acme',
        domain: 'acme.com',
        employee_count: 250,
        annual_revenue: '1250000.50',
        annual_revenue_currency: 'USD',
        country: 'US',
        lifecycle_stage: 'customer',
        website: null,
        industry: null,
        description: null,
      }),
    )
  })

  it('shows API errors such as a duplicate domain', async () => {
    const duplicate = new AxiosError('Conflict', 'ERR_BAD_REQUEST', undefined, undefined, {
      data: { error: { code: 'duplicate_company_domain', message: 'A company with this domain already exists in your organization.' } },
      status: 409,
      statusText: '',
      headers: {},
      config: { headers: new AxiosHeaders() },
    })
    renderForm(vi.fn(() => Promise.reject(duplicate)))
    await userEvent.type(screen.getByLabelText(/Company name/), 'Acme')
    await userEvent.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByRole('alert')).toHaveTextContent('already exists')
    expect(screen.getByRole('button', { name: 'Save' })).toBeEnabled()
  })
})
