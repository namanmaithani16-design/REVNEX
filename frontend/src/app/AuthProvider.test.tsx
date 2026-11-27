import { act, render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AxiosError, AxiosHeaders } from 'axios'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { useAuth } from '../hooks/useAuth'
import * as authService from '../services/authService'
import { getActiveOrganizationId, notifySessionEnded } from '../services/session'
import type { AuthTokenResponse, MeResponse } from '../types/api'
import { membership, TEST_USER } from '../test/renderWithAuth'
import { AuthProvider } from './AuthProvider'

vi.mock('../services/authService')

const TOKENS: AuthTokenResponse = { access_token: 'jwt', token_type: 'bearer', expires_in: 900, user: TEST_USER }
const ME: MeResponse = {
  user: TEST_USER,
  memberships: [
    membership({ organization_id: 'org-a', organization_name: 'Org A' }),
    membership({ organization_id: 'org-b', organization_name: 'Org B', role: 'member', permissions: ['companies:read'] }),
    membership({ organization_id: 'org-c', organization_name: 'Org C', status: 'invited' }),
  ],
}

function Probe() {
  const auth = useAuth()
  return (
    <div>
      <p data-testid="status">{auth.status}</p>
      <p data-testid="ended">{String(auth.sessionEnded)}</p>
      <p data-testid="org">{auth.activeOrganization?.organization_name ?? 'none'}</p>
      <p data-testid="can-create">{String(auth.can('companies:create'))}</p>
      <button type="button" onClick={() => { auth.selectOrganization('org-b') }}>Switch to B</button>
      <button type="button" onClick={() => { auth.selectOrganization('org-c') }}>Switch to C</button>
    </div>
  )
}

function refreshError(code: string) {
  return new AxiosError('Request failed', 'ERR_BAD_REQUEST', undefined, undefined, {
    data: { error: { code, message: 'x' } },
    status: 401,
    statusText: '',
    headers: {},
    config: { headers: new AxiosHeaders() },
  })
}

beforeEach(() => {
  window.localStorage.clear()
})

afterEach(() => {
  vi.resetAllMocks()
})

describe('AuthProvider', () => {
  it('restores the session from the refresh cookie on load', async () => {
    vi.mocked(authService.refreshSession).mockResolvedValue(TOKENS)
    vi.mocked(authService.getMe).mockResolvedValue(ME)
    render(<AuthProvider><Probe /></AuthProvider>)

    expect(screen.getByTestId('status')).toHaveTextContent('loading')
    await waitFor(() => {
      expect(screen.getByTestId('status')).toHaveTextContent('authenticated')
    })
    // First ACTIVE organization is selected; the invitation is skipped.
    expect(screen.getByTestId('org')).toHaveTextContent('Org A')
    expect(getActiveOrganizationId()).toBe('org-a')
  })

  it('becomes anonymous when there is no valid session', async () => {
    vi.mocked(authService.refreshSession).mockRejectedValue(refreshError('refresh_token_missing'))
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => {
      expect(screen.getByTestId('status')).toHaveTextContent('anonymous')
    })
    expect(authService.getMe).not.toHaveBeenCalled()
    // Never signed in on this browser: no "your session ended" message.
    expect(screen.getByTestId('ended')).toHaveTextContent('false')
  })

  it('reports an ended session when the refresh cookie is rejected on load', async () => {
    vi.mocked(authService.refreshSession).mockRejectedValue(refreshError('invalid_refresh_token'))
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => {
      expect(screen.getByTestId('status')).toHaveTextContent('anonymous')
    })
    expect(screen.getByTestId('ended')).toHaveTextContent('true')
  })

  it('remembers the last organization, if still active', async () => {
    window.localStorage.setItem('revnex.activeOrganizationId', 'org-b')
    vi.mocked(authService.refreshSession).mockResolvedValue(TOKENS)
    vi.mocked(authService.getMe).mockResolvedValue(ME)
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => {
      expect(screen.getByTestId('org')).toHaveTextContent('Org B')
    })
  })

  it('switches organizations, updates permissions, and refuses non-active ones', async () => {
    vi.mocked(authService.refreshSession).mockResolvedValue(TOKENS)
    vi.mocked(authService.getMe).mockResolvedValue(ME)
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => {
      expect(screen.getByTestId('org')).toHaveTextContent('Org A')
    })
    expect(screen.getByTestId('can-create')).toHaveTextContent('true')

    await userEvent.click(screen.getByRole('button', { name: 'Switch to B' }))
    expect(screen.getByTestId('org')).toHaveTextContent('Org B')
    expect(screen.getByTestId('can-create')).toHaveTextContent('false') // member role there
    expect(getActiveOrganizationId()).toBe('org-b')

    await userEvent.click(screen.getByRole('button', { name: 'Switch to C' }))
    expect(screen.getByTestId('org')).toHaveTextContent('Org B') // invitation not accepted yet
  })

  it('signs the user out when the API reports the session ended', async () => {
    vi.mocked(authService.refreshSession).mockResolvedValue(TOKENS)
    vi.mocked(authService.getMe).mockResolvedValue(ME)
    render(<AuthProvider><Probe /></AuthProvider>)
    await waitFor(() => {
      expect(screen.getByTestId('status')).toHaveTextContent('authenticated')
    })
    act(() => {
      notifySessionEnded()
    })
    expect(screen.getByTestId('status')).toHaveTextContent('anonymous')
    expect(screen.getByTestId('ended')).toHaveTextContent('true')
  })
})
