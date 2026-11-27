import type {
  AuthSessionInfo,
  AuthTokenResponse,
  ForgotPasswordResponse,
  MeResponse,
  MessageResponse,
  OutboxMessage,
  RegisterInput,
} from '../types/api'
import { apiClient, CSRF_HEADERS, refreshAccessToken } from './apiClient'
import { setAccessToken } from './session'

export async function register(input: RegisterInput): Promise<AuthTokenResponse> {
  const { data } = await apiClient.post<AuthTokenResponse>('/auth/register', input)
  setAccessToken(data.access_token)
  return data
}

export async function login(email: string, password: string): Promise<AuthTokenResponse> {
  const { data } = await apiClient.post<AuthTokenResponse>('/auth/login', { email, password })
  setAccessToken(data.access_token)
  return data
}

/** Restore a session after a page load using the HttpOnly refresh cookie. */
export async function refreshSession(): Promise<AuthTokenResponse> {
  return refreshAccessToken()
}

export async function logout(): Promise<void> {
  try {
    await apiClient.post('/auth/logout', null, { headers: CSRF_HEADERS })
  } finally {
    setAccessToken(null)
  }
}

export async function getMe(): Promise<MeResponse> {
  const { data } = await apiClient.get<MeResponse>('/auth/me')
  return data
}

export async function forgotPassword(email: string): Promise<ForgotPasswordResponse> {
  const { data } = await apiClient.post<ForgotPasswordResponse>('/auth/forgot-password', { email })
  return data
}

export async function resetPassword(token: string, newPassword: string): Promise<MessageResponse> {
  const { data } = await apiClient.post<MessageResponse>('/auth/reset-password', {
    token,
    new_password: newPassword,
  })
  return data
}

export async function changePassword(
  currentPassword: string,
  newPassword: string,
): Promise<MessageResponse> {
  const { data } = await apiClient.post<MessageResponse>('/auth/change-password', {
    current_password: currentPassword,
    new_password: newPassword,
  })
  return data
}

/** The user's active sessions (signed-in devices). */
export async function listSessions(signal?: AbortSignal): Promise<AuthSessionInfo[]> {
  const { data } = await apiClient.get<AuthSessionInfo[]>('/auth/sessions', signal ? { signal } : {})
  return data
}

/** Sign out one device; its tokens stop working immediately. */
export async function revokeSession(sessionId: string): Promise<void> {
  await apiClient.delete(`/auth/sessions/${encodeURIComponent(sessionId)}`)
}

/** Sign out every device except this one. Returns how many were signed out. */
export async function revokeOtherSessions(): Promise<number> {
  const { data } = await apiClient.post<{ revoked: number }>('/auth/sessions/revoke-others')
  return data.revoked
}

/** Development only: emails captured by the backend's dev outbox. */
export async function getDevOutbox(): Promise<OutboxMessage[]> {
  const { data } = await apiClient.get<OutboxMessage[]>('/dev/outbox')
  return data
}
