import { screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AxiosError, AxiosHeaders } from 'axios'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import * as engagementService from '../../services/engagementService'
import { renderWithAuth } from '../../test/renderWithAuth'
import type { Engagement } from '../../types/api'
import { EngagementPanel } from './EngagementPanel'

vi.mock('../../services/engagementService')

const COVERAGE = {
  counted_touches: 7,
  activities_in_window: 8,
  excluded_scheduled: 0,
  excluded_notes: 1,
  sources: ['manual'],
  confidence: 'normal' as const,
  note: 'Based on activities logged in REVNEX.',
}

function scored(overrides: Partial<Engagement> = {}): Engagement {
  return {
    company_id: 'c1',
    model_version: 'engagement-v1',
    status: 'scored',
    score: 97,
    category: 'high',
    as_of: '2026-11-29T12:00:00Z',
    window_start: '2026-08-31T12:00:00Z',
    last_activity_at: '2026-11-26T12:00:00Z',
    factors: [
      { key: 'volume', points: 40, max_points: 40, explanation: '16.5 weighted interactions (full at 12).', inputs: {} },
      { key: 'recency', points: 30, max_points: 30, explanation: 'Last interaction 3 days ago.', inputs: {} },
      { key: 'consistency', points: 16.7, max_points: 20, explanation: 'Active in 5 of 6 weeks.', inputs: {} },
      { key: 'breadth', points: 10, max_points: 10, explanation: 'Meetings, calls and emails.', inputs: {} },
    ],
    coverage: COVERAGE,
    reason: null,
    parameters: {},
    change: null,
    ...overrides,
  }
}

const INSUFFICIENT: Engagement = scored({
  status: 'insufficient_data',
  score: null,
  category: null,
  factors: [],
  last_activity_at: null,
  coverage: { ...COVERAGE, counted_touches: 0, excluded_notes: 3, excluded_scheduled: 1 },
  reason: '0 counted interactions in the last 90 days (at least 2 needed); 3 notes and 1 scheduled activity not counted.',
})

beforeEach(() => {
  vi.mocked(engagementService.getCompanyEngagement).mockReset()
})

describe('EngagementPanel', () => {
  it('shows the score, category and every factor with its explanation', async () => {
    vi.mocked(engagementService.getCompanyEngagement).mockResolvedValue(scored())
    renderWithAuth(<EngagementPanel companyId="c1" />)
    expect(await screen.findByTestId('engagement-score')).toHaveTextContent('97')
    expect(screen.getByText('High engagement')).toBeInTheDocument()
    expect(screen.getByRole('meter', { name: 'Consistency points' })).toHaveAttribute('aria-valuenow', '16.7')
    expect(screen.getByText('16.7 / 20')).toBeInTheDocument()
    expect(screen.getByText('Active in 5 of 6 weeks.')).toBeInTheDocument()
    expect(screen.getByText('engagement-v1')).toBeInTheDocument()
    expect(screen.getByText(/Based on activities logged in REVNEX\./)).toBeInTheDocument()
    expect(engagementService.getCompanyEngagement).toHaveBeenCalledWith('c1', expect.any(AbortSignal))
  })

  it('never shows a number when there is not enough data', async () => {
    vi.mocked(engagementService.getCompanyEngagement).mockResolvedValue(INSUFFICIENT)
    renderWithAuth(<EngagementPanel companyId="c1" />)
    expect(await screen.findByText('Not enough data to score')).toBeInTheDocument()
    expect(screen.getByText(/at least 2 needed/)).toBeInTheDocument()
    expect(screen.queryByTestId('engagement-score')).not.toBeInTheDocument()
    expect(screen.queryByRole('meter')).not.toBeInTheDocument()
    expect(screen.getByText(/Notes \(3\) and scheduled activities \(1\) are not counted/)).toBeInTheDocument()
  })

  it('explains what changed since the previous result', async () => {
    vi.mocked(engagementService.getCompanyEngagement).mockResolvedValue(
      scored({
        score: 52,
        category: 'medium',
        change: {
          previous_status: 'scored',
          previous_score: 64,
          previous_category: 'medium',
          previous_computed_at: '2026-11-20T08:00:00Z',
          factor_deltas: { recency: -12 },
        },
      }),
    )
    renderWithAuth(<EngagementPanel companyId="c1" />)
    expect(await screen.findByTestId('engagement-change')).toHaveTextContent(/^Down 12 from 64 \(Medium\) on /)
    expect(screen.getByText('(−12)')).toBeInTheDocument()
  })

  it('flags low confidence for a score based on few interactions', async () => {
    vi.mocked(engagementService.getCompanyEngagement).mockResolvedValue(
      scored({ coverage: { ...COVERAGE, counted_touches: 2, confidence: 'low' } }),
    )
    renderWithAuth(<EngagementPanel companyId="c1" />)
    expect(await screen.findByText(/Low confidence: few interactions logged\./)).toBeInTheDocument()
  })

  it('shows an error with a retry', async () => {
    const user = userEvent.setup()
    const failure = new AxiosError('boom', 'ERR_BAD_RESPONSE', undefined, undefined, {
      status: 500,
      statusText: 'Server Error',
      headers: {},
      config: { headers: new AxiosHeaders() },
      data: { error: { code: 'internal_error', message: 'Something went wrong.' } },
    })
    vi.mocked(engagementService.getCompanyEngagement).mockRejectedValueOnce(failure).mockResolvedValue(scored())
    renderWithAuth(<EngagementPanel companyId="c1" />)
    await user.click(await screen.findByRole('button', { name: 'Try again' }))
    expect(await screen.findByTestId('engagement-score')).toHaveTextContent('97')
  })

  it('reloads when the refresh key changes (an activity changed)', async () => {
    vi.mocked(engagementService.getCompanyEngagement).mockResolvedValueOnce(INSUFFICIENT).mockResolvedValue(scored())
    const { rerender } = renderWithAuth(<EngagementPanel companyId="c1" refreshKey={0} />)
    expect(await screen.findByText('Not enough data to score')).toBeInTheDocument()
    expect(engagementService.getCompanyEngagement).toHaveBeenCalledTimes(1)
    rerender(<EngagementPanel companyId="c1" refreshKey={1} />)
    await waitFor(() => {
      expect(screen.getByTestId('engagement-score')).toHaveTextContent('97')
    })
    expect(engagementService.getCompanyEngagement).toHaveBeenCalledTimes(2)
  })
})
