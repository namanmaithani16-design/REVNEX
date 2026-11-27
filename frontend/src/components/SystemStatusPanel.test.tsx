import { render, screen, within } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import type { SystemStatus } from '../types/health'
import { SystemStatusPanel } from './SystemStatusPanel'

const health = {
  status: 'ok' as const,
  service: 'REVNEX',
  version: '0.1.0',
  timestamp: '2026-11-26T00:00:00Z',
}

function renderPanel(systemStatus: SystemStatus) {
  render(<SystemStatusPanel systemStatus={systemStatus} isRefreshing={false} onRefresh={vi.fn()} />)
}

/** The badge text shown next to a label such as "PostgreSQL" or "Redis". */
function rowValue(label: string): string {
  const row = screen.getByText(label, { selector: 'dt' }).parentElement
  if (!row) throw new Error(`Row "${label}" not found`)
  return within(row).getByRole('definition').textContent
}

describe('SystemStatusPanel', () => {
  it('shows online API with PostgreSQL and Redis connected', () => {
    renderPanel({
      status: 'online',
      health,
      readiness: {
        status: 'ready',
        checks: { database: 'ok', redis: 'ok' },
        timestamp: health.timestamp,
      },
      checkedAt: new Date(),
    })
    expect(screen.getByRole('status')).toHaveTextContent('API online')
    expect(rowValue('PostgreSQL')).toBe('Connected')
    expect(rowValue('Redis')).toBe('Connected')
    expect(rowValue('API version')).toBe('0.1.0')
  })

  it('reports Redis as not configured when the backend does not use it', () => {
    renderPanel({
      status: 'online',
      health,
      readiness: { status: 'ready', checks: { database: 'ok' }, timestamp: health.timestamp },
      checkedAt: new Date(),
    })
    expect(rowValue('Redis')).toBe('Not configured')
  })

  it('names exactly the failing dependency when degraded', () => {
    renderPanel({
      status: 'degraded',
      health,
      readiness: {
        status: 'not_ready',
        checks: { database: 'ok', redis: 'unavailable' },
        timestamp: health.timestamp,
      },
      checkedAt: new Date(),
    })
    expect(screen.getByRole('status')).toHaveTextContent('API degraded')
    expect(rowValue('PostgreSQL')).toBe('Connected')
    expect(rowValue('Redis')).toBe('Unavailable')
    expect(screen.getByText(/not ready: Redis unavailable/)).toBeInTheDocument()
    expect(screen.queryByText(/PostgreSQL unavailable/)).not.toBeInTheDocument()
  })

  it('explains how to fix an offline API', () => {
    renderPanel({ status: 'offline', health: null, readiness: null, checkedAt: new Date() })
    expect(screen.getByRole('status')).toHaveTextContent('API offline')
    expect(rowValue('PostgreSQL')).toBe('Unknown')
    expect(rowValue('Redis')).toBe('Unknown')
    expect(screen.getByText(/could not be reached/)).toBeInTheDocument()
  })
})
