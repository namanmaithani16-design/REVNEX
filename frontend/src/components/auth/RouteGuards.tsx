import { Navigate, Outlet, useLocation } from 'react-router'

import { useAuth } from '../../hooks/useAuth'
import { LoadingBlock } from '../ui/Spinner'

/**
 * Route protection is a convenience for users (no flashes of pages they
 * cannot use). It is NOT security: the API checks the token, membership and
 * permission on every request regardless of what the browser shows.
 */

export function RequireAuth() {
  const { status, sessionEnded } = useAuth()
  const location = useLocation()
  if (status === 'loading') return <FullPageLoading />
  if (status === 'anonymous') {
    const from = `${location.pathname}${location.search}`
    return <Navigate to="/login" replace state={{ from, sessionEnded }} />
  }
  return <Outlet />
}

/** Inside RequireAuth: the user must have an active organization selected. */
export function RequireOrganization() {
  const { activeOrganization } = useAuth()
  if (!activeOrganization) return <Navigate to="/onboarding" replace />
  return <Outlet />
}

/** For /login and /register: signed-in users go straight to the app. */
export function RedirectIfAuthenticated() {
  const { status } = useAuth()
  const location = useLocation()
  if (status === 'loading') return <FullPageLoading />
  if (status === 'authenticated') {
    const from = (location.state as { from?: string } | null)?.from
    return <Navigate to={from?.startsWith('/') ? from : '/'} replace />
  }
  return <Outlet />
}

function FullPageLoading() {
  return (
    <div className="grid min-h-screen place-items-center bg-navy-950">
      <LoadingBlock label="Loading REVNEX…" />
    </div>
  )
}
