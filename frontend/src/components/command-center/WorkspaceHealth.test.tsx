import { render, screen } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { describe, expect, it, vi } from 'vitest'

import type { SystemStatusState } from '../../hooks/useSystemStatusPolling'
import type { BackendStatus } from '../../types/health'
import { WorkspaceHealth } from './WorkspaceHealth'

vi.mock('../IntegrationStatusPanel', () => ({
  IntegrationStatusPanel: () => <p>Integration status panel</p>,
}))

function health(status: BackendStatus): SystemStatusState {
  return {
    systemStatus: { status, health: null, readiness: null, checkedAt: null },
    isRefreshing: false,
    refresh: vi.fn(),
  }
}

describe('WorkspaceHealth', () => {
  it('is collapsed by default but shows the backend status', () => {
    const { container } = render(<WorkspaceHealth health={health('degraded')} showIntegrations />)
    const details = container.querySelector('details')
    expect(details).not.toHaveAttribute('open')
    expect(screen.getByText('Degraded')).toBeInTheDocument()
  })

  it('expands to the system and integration status', async () => {
    const { container } = render(<WorkspaceHealth health={health('online')} showIntegrations />)
    await userEvent.click(screen.getByText('Workspace health'))
    expect(container.querySelector('details')).toHaveAttribute('open')
    expect(screen.getByText('All systems online')).toBeInTheDocument()
    expect(await screen.findByText('Integration status panel')).toBeInTheDocument()
  })

  it('does not mount (or request) the integration status until opened', async () => {
    render(<WorkspaceHealth health={health('online')} showIntegrations />)
    expect(screen.queryByText('Integration status panel')).not.toBeInTheDocument()
    await userEvent.click(screen.getByText('Workspace health'))
    expect(await screen.findByText('Integration status panel')).toBeInTheDocument()
  })

  it('hides integration status without integrations:read', () => {
    const { container } = render(<WorkspaceHealth health={health('offline')} showIntegrations={false} />)
    const summary = container.querySelector('summary')
    expect(summary).toHaveTextContent('API offline') // visible while collapsed
    expect(screen.queryByText('Integration status panel')).not.toBeInTheDocument()
  })

  it('stacks system and integration status below lg (the integration list needs the full width)', async () => {
    const { container } = render(<WorkspaceHealth health={health('online')} showIntegrations />)
    await userEvent.click(screen.getByText('Workspace health'))
    expect(await screen.findByText('Integration status panel')).toBeInTheDocument()
    const body = container.querySelector('details > div')
    expect(body).toHaveClass('grid', 'grid-cols-1', 'lg:grid-cols-2')
    expect(body).not.toHaveClass('md:grid-cols-2') // two columns at 768px made the page scroll sideways
  })
})
