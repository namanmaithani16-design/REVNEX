import { render, screen } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import type { PriorityTier } from '../../types/api'
import { PriorityBadge } from './PriorityBadge'

describe('PriorityBadge', () => {
  it.each<[PriorityTier, string]>([
    ['P1', 'P1'],
    ['P2', 'P2'],
    ['P3', 'P3'],
    ['none', 'No priority'],
  ])('renders tier %s as "%s" with an accessible description', (tier, text) => {
    render(<PriorityBadge tier={tier} />)
    expect(screen.getByText(text)).toBeInTheDocument()
    expect(screen.getByLabelText(new RegExp(`^Priority ${text}:`))).toBeInTheDocument()
  })
})
