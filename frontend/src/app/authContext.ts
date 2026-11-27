import { createContext } from 'react'

import type { MembershipSummary, RegisterInput, User } from '../types/api'

export type AuthStatus = 'loading' | 'authenticated' | 'anonymous'

export interface AuthContextValue {
  status: AuthStatus
  /**
   * True when the user was signed out by the server (session expired or was
   * revoked on another device), not by clicking "Sign out". The sign-in page
   * uses it to explain why.
   */
  sessionEnded: boolean
  user: User | null
  /** Every membership, including pending invitations and suspended ones. */
  memberships: MembershipSummary[]
  /** Memberships the user can work in right now. */
  activeMemberships: MembershipSummary[]
  /** The organization selected in the switcher (sent as X-Organization-ID). */
  activeOrganization: MembershipSummary | null
  selectOrganization: (organizationId: string) => void
  /** UI hint only: hides buttons the user cannot use. The API enforces permissions. */
  can: (permission: string) => boolean
  login: (email: string, password: string) => Promise<void>
  register: (input: RegisterInput) => Promise<void>
  logout: () => Promise<void>
  /**
   * Re-load the user and memberships (after creating/joining an organization).
   * ``selectOrganizationId`` switches to that organization if it is active.
   */
  reload: (selectOrganizationId?: string) => Promise<void>
}

export const AuthContext = createContext<AuthContextValue | null>(null)
