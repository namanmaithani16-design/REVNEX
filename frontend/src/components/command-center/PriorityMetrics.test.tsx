import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import type { PriorityFreshness, StoredCompanyPriority } from '../../types/api'
import { PriorityMetrics } from './PriorityMetrics'

function priority(freshness: PriorityFreshness, overrides: Partial<StoredCompanyPriority> = {}): StoredCompanyPriority {
  const withMetrics = ['current', 'dirty', 'expired'].includes(freshness)
  return {
    freshness,
    refresh_failing: false,
    evaluated_at: withMetrics ? '2026-12-01T00:00:00Z' : null,
    valid_until: withMetrics ? '2026-12-02T00:00:00Z' : null,
    tier: withMetrics ? 'P1' : null,
    urgency: withMetrics ? 'now' : null,
    importance: withMetrics ? 'high' : null,
    confidence: withMetrics ? 'medium' : null,
    engagement_level: withMetrics ? 'medium' : null,
    engagement_score: withMetrics ? 62 : null,
    ...overrides,
  }
}

describe('PriorityMetrics', () => {
  it('shows the stored metrics with an "Up to date" label only when current', () => {
    render(<PriorityMetrics priority={priority('current')} />)
    expect(screen.getByText('P1')).toBeInTheDocument()
    expect(screen.getByText('Urgency now · importance high · confidence medium')).toBeInTheDocument()
    expect(screen.getByText('Engagement medium (62)')).toBeInTheDocument()
    expect(screen.getByText('Up to date')).toBeInTheDocument()
  })

  it.each<[PriorityFreshness, string]>([
    ['dirty', 'Updating'],
    ['expired', 'Out of date'],
  ])('labels %s results: last values, never "Up to date"', (freshness, label) => {
    render(<PriorityMetrics priority={priority(freshness)} />)
    expect(screen.getByText('P1')).toBeInTheDocument()
    expect(screen.getByText(label)).toBeInTheDocument()
    expect(screen.queryByText('Up to date')).not.toBeInTheDocument()
  })

  it.each<[PriorityFreshness, string]>([
    ['pending', 'Not computed yet'],
    ['missing', 'Not computed yet'],
    ['outdated_model', 'Recalculating'],
  ])('shows no tier or metrics for %s results', (freshness, label) => {
    render(<PriorityMetrics priority={priority(freshness)} />)
    expect(screen.getByText(label)).toBeInTheDocument()
    expect(screen.queryByText(/^P[123]$/)).not.toBeInTheDocument()
    expect(screen.queryByText(/Urgency/)).not.toBeInTheDocument()
  })

  it('shows refresh_failing separately from the freshness', () => {
    render(<PriorityMetrics priority={priority('current', { refresh_failing: true })} />)
    expect(screen.getByText('Up to date')).toBeInTheDocument()
    expect(screen.getByText('Refresh failing')).toBeInTheDocument()
  })

  it('omits engagement when none is stored and says when no priority is available', () => {
    const { rerender } = render(
      <PriorityMetrics priority={priority('current', { engagement_level: null, engagement_score: null })} />,
    )
    expect(screen.queryByText(/Engagement/)).not.toBeInTheDocument()
    rerender(<PriorityMetrics priority={null} />)
    expect(screen.getByText('Priority not available')).toBeInTheDocument()
  })
})
