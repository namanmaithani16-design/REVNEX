import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react'

import { getApiError } from '../services/apiClient'
import * as authService from '../services/authService'
import {
  getActiveOrganizationId,
  getRememberedOrganizationId,
  onSessionEnded,
  setAccessToken,
  setActiveOrganizationId,
} from '../services/session'
import type { MeResponse, MembershipSummary, RegisterInput, User } from '../types/api'
import { AuthContext, type AuthContextValue, type AuthStatus } from './authContext'

interface AuthState {
  status: AuthStatus
  sessionEnded: boolean
  user: User | null
  memberships: MembershipSummary[]
  activeOrganizationId: string | null
}

const ANONYMOUS: AuthState = {
  status: 'anonymous',
  sessionEnded: false,
  user: null,
  memberships: [],
  activeOrganizationId: null,
}

/** Keep the remembered organization if the user still actively belongs to it. */
function pickOrganization(memberships: MembershipSummary[], preferred: string | null): string | null {
  const active = memberships.filter((m) => m.status === 'active')
  const match = active.find((m) => m.organization_id === preferred)
  return (match ?? active[0])?.organization_id ?? null
}

function stateFromMe(me: MeResponse, preferred: string | null): AuthState {
  const activeOrganizationId = pickOrganization(me.memberships, preferred)
  setActiveOrganizationId(activeOrganizationId)
  return {
    status: 'authenticated',
    sessionEnded: false,
    user: me.user,
    memberships: me.memberships,
    activeOrganizationId,
  }
}

export function AuthProvider({ children }: { children: ReactNode }) {
  const [state, setState] = useState<AuthState>({ ...ANONYMOUS, status: 'loading' })

  // On page load: try to resume the session with the HttpOnly refresh cookie.
  useEffect(() => {
    let cancelled = false
    authService
      .refreshSession()
      .then(() => authService.getMe())
      .then(
        (me) => {
          if (!cancelled) setState(stateFromMe(me, getRememberedOrganizationId()))
        },
        (error: unknown) => {
          setAccessToken(null)
          // A refresh cookie existed but was rejected (expired, revoked or
          // signed out elsewhere): tell the user why they must sign in again.
          const ended = getApiError(error)?.code === 'invalid_refresh_token'
          if (!cancelled) setState({ ...ANONYMOUS, sessionEnded: ended })
        },
      )
    return () => {
      cancelled = true
    }
  }, [])

  // The API client reports when a session can no longer be refreshed.
  useEffect(
    () =>
      onSessionEnded(() => {
        setState({ ...ANONYMOUS, sessionEnded: true })
      }),
    [],
  )

  const reload = useCallback(async (selectOrganizationId?: string) => {
    const me = await authService.getMe()
    setState(stateFromMe(me, selectOrganizationId ?? getActiveOrganizationId()))
  }, [])

  const login = useCallback(async (email: string, password: string) => {
    await authService.login(email, password)
    const me = await authService.getMe()
    setState(stateFromMe(me, getRememberedOrganizationId()))
  }, [])

  const register = useCallback(async (input: RegisterInput) => {
    await authService.register(input)
    const me = await authService.getMe()
    // A new account has exactly one organization: the one just created.
    setState(stateFromMe(me, null))
  }, [])

  const logout = useCallback(async () => {
    try {
      await authService.logout()
    } finally {
      setState(ANONYMOUS)
    }
  }, [])

  const selectOrganization = useCallback(
    (organizationId: string) => {
      const allowed = state.memberships.some(
        (m) => m.organization_id === organizationId && m.status === 'active',
      )
      if (!allowed) return
      setActiveOrganizationId(organizationId)
      setState((current) => ({ ...current, activeOrganizationId: organizationId }))
    },
    [state.memberships],
  )

  const value = useMemo<AuthContextValue>(() => {
    const activeMemberships = state.memberships.filter((m) => m.status === 'active')
    const activeOrganization =
      activeMemberships.find((m) => m.organization_id === state.activeOrganizationId) ?? null
    const permissions = new Set(activeOrganization?.permissions ?? [])
    return {
      status: state.status,
      sessionEnded: state.sessionEnded,
      user: state.user,
      memberships: state.memberships,
      activeMemberships,
      activeOrganization,
      selectOrganization,
      can: (permission: string) => permissions.has(permission),
      login,
      register,
      logout,
      reload,
    }
  }, [state, selectOrganization, login, register, logout, reload])

  return <AuthContext value={value}>{children}</AuthContext>
}
