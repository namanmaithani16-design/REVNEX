import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { FRESHNESS_LABELS } from '../../lib/priorityLabels'
import type { PriorityFreshness } from '../../types/api'
import { FreshnessIndicator } from './FreshnessIndicator'

const STATES: PriorityFreshness[] = ['current', 'dirty', 'expired', 'pending', 'missing', 'outdated_model']

describe('FreshnessIndicator', () => {
  it.each(STATES)('renders the %s state with its label and explanation', (freshness) => {
    render(<FreshnessIndicator priority={{ freshness, refresh_failing: false }} />)
    const { label, description } = FRESHNESS_LABELS[freshness]
    expect(screen.getByText(label)).toBeInTheDocument()
    expect(screen.getByLabelText(`Priority status: ${label}. ${description}`)).toBeInTheDocument()
    expect(screen.queryByText('Refresh failing')).not.toBeInTheDocument()
  })

  it('labels only "current" as up to date', () => {
    expect(STATES.filter((state) => FRESHNESS_LABELS[state].label === 'Up to date')).toEqual(['current'])
  })

  it('allows metrics only for current, dirty and expired', () => {
    expect(STATES.filter((state) => FRESHNESS_LABELS[state].showsMetrics)).toEqual([
      'current',
      'dirty',
      'expired',
    ])
  })

  it('shows refresh_failing separately from the freshness state', () => {
    render(<FreshnessIndicator priority={{ freshness: 'current', refresh_failing: true }} />)
    expect(screen.getByText('Up to date')).toBeInTheDocument()
    expect(screen.getByText('Refresh failing')).toBeInTheDocument()
  })

  it('keeps the accessible labels in compact mode but hides the text', () => {
    render(<FreshnessIndicator priority={{ freshness: 'dirty', refresh_failing: true }} compact />)
    expect(screen.queryByText('Updating')).not.toBeInTheDocument()
    expect(screen.getByLabelText(/^Priority status: Updating\./)).toBeInTheDocument()
    expect(screen.getByLabelText(/^Refresh failing\./)).toBeInTheDocument()
  })

  it('renders nothing for a null priority', () => {
    const { container } = render(<FreshnessIndicator priority={null} />)
    expect(container).toBeEmptyDOMElement()
  })
})
