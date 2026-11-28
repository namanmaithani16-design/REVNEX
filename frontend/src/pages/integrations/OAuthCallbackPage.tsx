import { useEffect, useRef, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import { useToast } from '../../app/toastContext'
import { PageHeader } from '../../components/PageHeader'
import { Alert } from '../../components/ui/Alert'
import { LoadingBlock } from '../../components/ui/Spinner'
import { useAuth } from '../../hooks/useAuth'
import { getErrorMessage } from '../../services/apiClient'
import {
  clearPendingConnect,
  completeConnect,
  peekPendingConnect,
} from '../../services/integrationService'

/**
 * The provider sends the browser back here with ?code=...&state=...
 *
 * This page only forwards them to the REVNEX API (with the user's normal
 * session). The server checks that the state belongs to this user and
 * organization, exchanges the code for tokens and stores them encrypted.
 * Nothing is shown as "connected" until the server confirms it.
 */
export function OAuthCallbackPage() {
  const [params] = useSearchParams()
  const navigate = useNavigate()
  const { notify } = useToast()
  const { activeOrganization, activeMemberships, selectOrganization } = useAuth()
  const [pending] = useState(peekPendingConnect)
  const started = useRef(false)
  const [serverError, setServerError] = useState<string | null>(null)

  const code = params.get('code')
  const state = params.get('state')
  const providerError = params.get('error')

  // Problems we can see without asking the server.
  let problem: string | null = null
  if (providerError) {
    problem = 'The connection was cancelled or refused at the provider. Nothing was connected.'
  } else if (!code || !state || !pending) {
    problem = 'This connection link is incomplete or was already used. Start again from Data & Integrations.'
  } else if (!activeMemberships.some((m) => m.organization_id === pending.organizationId)) {
    problem = 'This connection was started in an organization you can no longer access.'
  }

  useEffect(() => {
    if (started.current || problem !== null || !pending || !code || !state) return
    started.current = true // React StrictMode runs effects twice in development
    clearPendingConnect()
    // Finish in the organization where the flow started (the server verifies it too).
    if (activeOrganization?.organization_id !== pending.organizationId) {
      selectOrganization(pending.organizationId)
    }
    completeConnect(pending.provider, code, state).then(
      (connection) => {
        notify(`${connection.provider_name} connected: ${connection.external_account_name ?? connection.external_account_id}.`)
        void navigate(`/integrations/${connection.id}`, { replace: true })
      },
      (caught: unknown) => {
        setServerError(getErrorMessage(caught))
      },
    )
  }, [problem, pending, code, state, activeOrganization, selectOrganization, navigate, notify])

  const error = problem ?? serverError
  return (
    <>
      <PageHeader title="Connecting…" description="Finishing the secure connection with your CRM." />
      {error ? (
        <div className="max-w-xl space-y-4">
          <Alert tone="error">{error}</Alert>
          <Link to="/integrations" className="text-sm text-blue-400 hover:text-blue-300">
            Back to Data & Integrations
          </Link>
        </div>
      ) : (
        <LoadingBlock label="Verifying the connection with the provider…" />
      )}
    </>
  )
}
