import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import * as intelligenceService from '../../services/intelligenceService'
import { PriorityWhy } from './PriorityWhy'

vi.mock('../../services/intelligenceService')

afterEach(() => {
  vi.resetAllMocks()
})

describe('PriorityWhy', () => {
  it('fetches nothing until opened, then aborts the live request when closed', async () => {
    let seen: AbortSignal | undefined
    vi.mocked(intelligenceService.getOpportunityPriority).mockImplementation((_id, signal) => {
      seen = signal
      return new Promise(() => undefined) // still evaluating
    })
    render(<PriorityWhy kind="opportunity" id="o1" name="Renewal" />)
    expect(intelligenceService.getOpportunityPriority).not.toHaveBeenCalled()

    const summary = screen.getByText('Why?')
    await userEvent.click(summary)
    expect(await screen.findByRole('status', { name: 'Evaluating now…' })).toBeInTheDocument()
    expect(intelligenceService.getOpportunityPriority).toHaveBeenCalledWith('o1', expect.any(AbortSignal))
    expect(seen?.aborted).toBe(false)

    await userEvent.click(summary) // close
    expect(seen?.aborted).toBe(true)
  })

  it('uses the company endpoint for accounts and offers a retry on errors', async () => {
    vi.mocked(intelligenceService.getCompanyPriority).mockRejectedValueOnce(new Error('down'))
    render(<PriorityWhy kind="company" id="c1" name="Acme" />)
    await userEvent.click(screen.getByText('Why?'))
    expect(await screen.findByRole('button', { name: 'Try again' })).toBeInTheDocument()
    expect(intelligenceService.getCompanyPriority).toHaveBeenCalledWith('c1', expect.any(AbortSignal))
    expect(intelligenceService.getOpportunityPriority).not.toHaveBeenCalled()
  })
})
