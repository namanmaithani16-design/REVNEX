import { MonitorSmartphone } from 'lucide-react'
import { useCallback, useState } from 'react'

import { useToast } from '../../app/toastContext'
import { ErrorState } from '../../components/crm/ListStates'
import { Alert } from '../../components/ui/Alert'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { Panel } from '../../components/ui/Panel'
import { LoadingBlock } from '../../components/ui/Spinner'
import { useApiQuery } from '../../hooks/useApiQuery'
import { describeDevice, formatDateTime } from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import { listSessions, revokeOtherSessions, revokeSession } from '../../services/authService'
import type { AuthSessionInfo } from '../../types/api'

export function SessionsPanel() {
  const { notify } = useToast()
  const fetcher = useCallback((signal: AbortSignal) => listSessions(signal), [])
  const { data, error, isLoading, reload } = useApiQuery(fetcher)
  const [pending, setPending] = useState<AuthSessionInfo | 'others' | null>(null)
  const [busy, setBusy] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)

  const others = data?.filter((session) => !session.current) ?? []

  async function confirm() {
    if (pending === null) return
    setBusy(true)
    setActionError(null)
    try {
      if (pending === 'others') {
        const count = await revokeOtherSessions()
        notify(count === 1 ? 'Signed out 1 other device.' : `Signed out ${String(count)} other devices.`)
      } else {
        await revokeSession(pending.id)
        notify('Device signed out.')
      }
      setPending(null)
      reload()
    } catch (caught) {
      setActionError(getErrorMessage(caught))
    } finally {
      setBusy(false)
    }
  }

  return (
    <Panel
      title="Signed-in devices"
      icon={MonitorSmartphone}
      className="lg:col-span-2"
      action={
        others.length > 0 ? (
          <Button
            variant="secondary"
            onClick={() => {
              setPending('others')
            }}
          >
            Sign out all other devices
          </Button>
        ) : undefined
      }
    >
      {actionError && <Alert tone="error">{actionError}</Alert>}
      {data === null && isLoading && <LoadingBlock label="Loading devices…" />}
      {error !== null && <ErrorState error={error} onRetry={reload} />}
      {data !== null && (
        <ul className="divide-y divide-navy-700/60">
          {data.map((session) => (
            <li key={session.id} className="flex flex-wrap items-center justify-between gap-3 py-3">
              <div className="min-w-0">
                <p className="flex flex-wrap items-center gap-2 text-sm font-medium text-white">
                  {describeDevice(session.user_agent)}
                  {session.current && <Badge tone="success">This device</Badge>}
                </p>
                <p className="mt-0.5 text-xs text-slate-400">
                  Signed in {formatDateTime(session.created_at)} · Last active{' '}
                  {formatDateTime(session.last_used_at)}
                </p>
              </div>
              {!session.current && (
                <Button
                  variant="ghost"
                  onClick={() => {
                    setPending(session)
                  }}
                >
                  Sign out
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
      <ConfirmDialog
        open={pending !== null}
        title={pending === 'others' ? 'Sign out all other devices?' : 'Sign out this device?'}
        confirmLabel="Sign out"
        busy={busy}
        onConfirm={() => void confirm()}
        onCancel={() => {
          setPending(null)
        }}
      >
        {pending === 'others'
          ? 'Every other browser or device signed in to your account will need to sign in again.'
          : 'That browser or device will need to sign in again. Use this if you no longer recognise it.'}
      </ConfirmDialog>
    </Panel>
  )
}
