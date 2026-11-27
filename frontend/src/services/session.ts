/**
 * In-memory session state used by the API client.
 *
 * - The ACCESS token lives only in this module's memory: never localStorage,
 *   so a malicious script cannot read a stored copy, and it disappears when
 *   the tab closes. After a page reload the app gets a new one with the
 *   HttpOnly refresh cookie (see authService.refreshSession).
 * - The REFRESH token is never visible to JavaScript at all.
 * - The selected organization id is not a secret; it is remembered in
 *   localStorage only as a convenience. The server re-checks membership on
 *   every request.
 */

let accessToken: string | null = null
let activeOrganizationId: string | null = null
const sessionEndedListeners = new Set<() => void>()

const ORG_STORAGE_KEY = 'revnex.activeOrganizationId'

export function getAccessToken(): string | null {
  return accessToken
}

export function setAccessToken(token: string | null): void {
  accessToken = token
}

export function getActiveOrganizationId(): string | null {
  return activeOrganizationId
}

export function setActiveOrganizationId(organizationId: string | null): void {
  activeOrganizationId = organizationId
  try {
    if (organizationId) window.localStorage.setItem(ORG_STORAGE_KEY, organizationId)
    else window.localStorage.removeItem(ORG_STORAGE_KEY)
  } catch {
    // Storage may be unavailable (private mode); the choice then lasts for this tab only.
  }
}

export function getRememberedOrganizationId(): string | null {
  try {
    return window.localStorage.getItem(ORG_STORAGE_KEY)
  } catch {
    return null
  }
}

/** Called by the API client when the session can no longer be refreshed. */
export function notifySessionEnded(): void {
  accessToken = null
  sessionEndedListeners.forEach((listener) => {
    listener()
  })
}

export function onSessionEnded(listener: () => void): () => void {
  sessionEndedListeners.add(listener)
  return () => {
    sessionEndedListeners.delete(listener)
  }
}
