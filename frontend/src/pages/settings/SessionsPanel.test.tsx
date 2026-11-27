import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { describeDevice } from '../../lib/labels'
import * as authService from '../../services/authService'
import { renderWithAuth } from '../../test/renderWithAuth'
import type { AuthSessionInfo } from '../../types/api'
import { SessionsPanel } from './SessionsPanel'

vi.mock('../../services/authService')

afterEach(() => {
  vi.resetAllMocks()
})

const CHROME_WINDOWS =
  'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36'
const SAFARI_IPHONE =
  'Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Mobile/15E148 Safari/604.1'

function session(overrides: Partial<AuthSessionInfo>): AuthSessionInfo {
  return {
    id: 's1',
    created_at: '2026-11-27T10:00:00Z',
    last_used_at: '2026-11-28T09:00:00Z',
    expires_at: '2026-12-27T10:00:00Z',
    user_agent: CHROME_WINDOWS,
    current: false,
    ...overrides,
  }
}

describe('describeDevice', () => {
  it('names common browsers and systems', () => {
    expect(describeDevice(CHROME_WINDOWS)).toBe('Chrome on Windows')
    expect(describeDevice(SAFARI_IPHONE)).toBe('Safari on iOS')
    expect(describeDevice(null)).toBe('Unknown device')
    expect(describeDevice('curl/8.0')).toBe('Other client')
  })
})

describe('SessionsPanel', () => {
  it('lists devices and marks the current one', async () => {
    vi.mocked(authService.listSessions).mockResolvedValue([
      session({ id: 'here', current: true }),
      session({ id: 'phone', user_agent: SAFARI_IPHONE }),
    ])
    renderWithAuth(<SessionsPanel />)
    expect(await screen.findByText('Safari on iOS')).toBeInTheDocument()
    expect(screen.getByText('This device')).toBeInTheDocument()
    // Only the other device can be signed out from here.
    expect(screen.getAllByRole('button', { name: 'Sign out' })).toHaveLength(1)
    expect(screen.getByRole('button', { name: 'Sign out all other devices' })).toBeInTheDocument()
  })

  it('signs out another device after confirmation and reloads the list', async () => {
    const user = userEvent.setup()
    vi.mocked(authService.listSessions)
      .mockResolvedValueOnce([session({ id: 'here', current: true }), session({ id: 'phone', user_agent: SAFARI_IPHONE })])
      .mockResolvedValueOnce([session({ id: 'here', current: true })])
    vi.mocked(authService.revokeSession).mockResolvedValue()
    renderWithAuth(<SessionsPanel />)

    await user.click(await screen.findByRole('button', { name: 'Sign out' }))
    const dialog = screen.getByRole('dialog')
    expect(within(dialog).getByText('Sign out this device?')).toBeInTheDocument()
    await user.click(within(dialog).getByRole('button', { name: 'Sign out' }))

    expect(authService.revokeSession).toHaveBeenCalledWith('phone')
    await waitFor(() => {
      expect(screen.queryByText('Safari on iOS')).not.toBeInTheDocument()
    })
    expect(screen.queryByRole('button', { name: 'Sign out all other devices' })).not.toBeInTheDocument()
  })

  it('shows an error with a retry when the list cannot be loaded', async () => {
    vi.mocked(authService.listSessions).mockRejectedValue(new Error('Network Error'))
    renderWithAuth(<SessionsPanel />)
    expect(await screen.findByRole('button', { name: /try again/i })).toBeInTheDocument()
  })
})
