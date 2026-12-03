import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { formatExactMoney } from '../../lib/labels'
import * as revenueService from '../../services/revenueService'
import { stagesOf } from '../../test/revenueFixtures'
import { renderWithAuth } from '../../test/renderWithAuth'
import { PipelineByStagePanel } from './PipelineByStagePanel'

vi.mock('../../services/revenueService')

afterEach(() => {
  vi.resetAllMocks()
})

describe('PipelineByStagePanel', () => {
  it('lists the stages of the ONE currency with exact amounts and counts', async () => {
    vi.mocked(revenueService.getRevenueByStage).mockResolvedValue(
      stagesOf([
        { pipeline: 'Sales', stage: 'Proposal', currency: 'EUR', count: 2, with_amount: 2, amount: '4000.00' },
        { pipeline: null, stage: null, currency: 'EUR', count: 1, with_amount: 0, amount: null },
      ]),
    )
    renderWithAuth(<PipelineByStagePanel currency="EUR" />)
    expect(await screen.findByText('Sales · Proposal')).toBeInTheDocument()
    expect(screen.getByText(`${formatExactMoney('4000.00', 'EUR')} · 2 deals`)).toBeInTheDocument()
    expect(screen.getByText('No pipeline · No stage')).toBeInTheDocument()
    expect(screen.getByText('1 deal, no amount')).toBeInTheDocument()
    expect(screen.getByRole('list', { name: 'Open pipeline by stage in EUR' })).toBeInTheDocument()
    expect(revenueService.getRevenueByStage).toHaveBeenCalledWith('EUR', expect.any(AbortSignal))
  })

  it('says how many deals of a stage have no amount (the amount covers only the others)', async () => {
    vi.mocked(revenueService.getRevenueByStage).mockResolvedValue(
      stagesOf([{ pipeline: 'Sales', stage: 'Demo', currency: 'USD', count: 3, with_amount: 2, amount: '500.00' }]),
    )
    renderWithAuth(<PipelineByStagePanel currency="USD" />)
    expect(
      await screen.findByText(`${formatExactMoney('500.00', 'USD')} · 3 deals · 1 without amount`),
    ).toBeInTheDocument()
  })

  it('says when the list is truncated', async () => {
    vi.mocked(revenueService.getRevenueByStage).mockResolvedValue(
      stagesOf([{ pipeline: 'S', stage: 'A', currency: 'USD', count: 1, with_amount: 1, amount: '1.00' }], true),
    )
    renderWithAuth(<PipelineByStagePanel currency="USD" />)
    expect(await screen.findByText(/Only the largest stages are listed/)).toBeInTheDocument()
  })

  it('shows an empty state without open pipeline', async () => {
    vi.mocked(revenueService.getRevenueByStage).mockResolvedValue(stagesOf([]))
    renderWithAuth(<PipelineByStagePanel currency="USD" />)
    expect(await screen.findByText('No open USD pipeline')).toBeInTheDocument()
  })

  it('shows an error with a working retry', async () => {
    vi.mocked(revenueService.getRevenueByStage)
      .mockRejectedValueOnce(new Error('boom'))
      .mockResolvedValueOnce(stagesOf([]))
    renderWithAuth(<PipelineByStagePanel currency="USD" />)
    await userEvent.click(await screen.findByRole('button', { name: /try again|retry/i }))
    await waitFor(() => {
      expect(screen.getByText('No open USD pipeline')).toBeInTheDocument()
    })
    expect(revenueService.getRevenueByStage).toHaveBeenCalledTimes(2)
  })

  it('while loading, reserves stage-row placeholders inside the panel, then shows the stages', async () => {
    let resolve: (value: ReturnType<typeof stagesOf>) => void = () => undefined
    vi.mocked(revenueService.getRevenueByStage).mockReturnValue(
      new Promise((done) => {
        resolve = done
      }),
    )
    renderWithAuth(<PipelineByStagePanel currency="EUR" />)
    const loading = screen.getByRole('status', { name: 'Loading pipeline by stage…' })
    expect(within(loading).getAllByTestId('stage-placeholder')).toHaveLength(4)
    expect(screen.getByRole('heading', { name: 'Open pipeline by stage' })).toBeInTheDocument()

    resolve(stagesOf([{ pipeline: 'Sales', stage: 'Proposal', currency: 'EUR', count: 2, with_amount: 2, amount: '4000.00' }]))
    expect(await screen.findByText('Sales · Proposal')).toBeInTheDocument()
    expect(screen.queryByRole('status', { name: 'Loading pipeline by stage…' })).not.toBeInTheDocument()
    expect(revenueService.getRevenueByStage).toHaveBeenCalledTimes(1)
  })
})
