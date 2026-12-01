import { render, screen } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { PanelBoundary } from './PanelBoundary'

function Broken(): never {
  throw new Error('render failure')
}

beforeEach(() => {
  // React reports caught render errors on the console; keep the test output clean.
  vi.spyOn(console, 'error').mockImplementation(() => undefined)
})

afterEach(() => {
  vi.restoreAllMocks()
})

describe('PanelBoundary', () => {
  it('contains a render error to its own panel', () => {
    render(
      <>
        <PanelBoundary title="Broken panel">
          <Broken />
        </PanelBoundary>
        <PanelBoundary title="Healthy panel">
          <p>Still here</p>
        </PanelBoundary>
      </>,
    )
    expect(screen.getByRole('alert')).toHaveTextContent('Broken panel could not be displayed')
    expect(screen.getByText('Still here')).toBeInTheDocument()
  })

  it('renders its children when nothing fails', () => {
    render(
      <PanelBoundary title="Fine">
        <p>Content</p>
      </PanelBoundary>,
    )
    expect(screen.getByText('Content')).toBeInTheDocument()
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})
