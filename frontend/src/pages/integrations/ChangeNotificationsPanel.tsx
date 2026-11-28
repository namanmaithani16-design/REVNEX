import { BellRing } from 'lucide-react'
import { useId, useState } from 'react'

import { Alert } from '../../components/ui/Alert'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { Panel } from '../../components/ui/Panel'
import { formatDateTime } from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import { createWebhookEndpoint, disableWebhookEndpoint } from '../../services/integrationService'
import type { IntegrationConnection } from '../../types/api'

interface Props {
  connection: IntegrationConnection
  canManage: boolean
  onChanged: () => void
}

/**
 * Salesforce change notifications (Outbound Messages). REVNEX keeps only a
 * hash of the URL's secret, so the URL is shown exactly once, right after it
 * is created, and lives only in this component's memory.
 */
export function ChangeNotificationsPanel({ connection, canManage, onChanged }: Props) {
  const [shownUrl, setShownUrl] = useState<string | null>(null)
  const [busy, setBusy] = useState<'create' | 'disable' | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [copied, setCopied] = useState(false)
  const [confirmDisable, setConfirmDisable] = useState(false)
  const urlFieldId = useId()
  const live = connection.status !== 'disconnected'
  const configured = connection.webhook_endpoint_configured

  async function create() {
    setBusy('create')
    setError(null)
    setCopied(false)
    try {
      const created = await createWebhookEndpoint(connection.id)
      setShownUrl(created.url)
      onChanged()
    } catch (caught) {
      setError(getErrorMessage(caught))
    } finally {
      setBusy(null)
    }
  }

  async function disable() {
    setBusy('disable')
    setError(null)
    try {
      await disableWebhookEndpoint(connection.id)
      setShownUrl(null)
      setConfirmDisable(false)
      onChanged()
    } catch (caught) {
      setError(getErrorMessage(caught))
      setConfirmDisable(false)
    } finally {
      setBusy(null)
    }
  }

  async function copy(url: string) {
    try {
      await navigator.clipboard.writeText(url)
      setCopied(true)
    } catch {
      setCopied(false) // clipboard blocked: the field can still be selected by hand
    }
  }

  return (
    <Panel
      title="Change notifications"
      icon={BellRing}
      action={
        <Badge tone={configured ? 'success' : 'neutral'}>{configured ? 'URL active' : 'Off'}</Badge>
      }
    >
      <p className="text-sm text-slate-400">
        Salesforce can notify REVNEX when records change (an <strong>Outbound Message</strong> from a
        Flow). Each notification triggers a normal incremental sync; REVNEX never imports data from
        the notification itself. Without it, changes arrive with scheduled or manual syncs.
      </p>
      {configured && !shownUrl && (
        <p className="mt-3 text-sm text-slate-400">
          Active since {formatDateTime(connection.webhook_endpoint_created_at)}. The URL cannot be shown
          again; create a new one to replace it.
        </p>
      )}
      {error && (
        <div className="mt-4">
          <Alert tone="error">{error}</Alert>
        </div>
      )}
      {shownUrl && (
        <div className="mt-4 space-y-3">
          <Alert tone="info">
            Copy this URL now into the Outbound Message&apos;s <em>Endpoint URL</em> in Salesforce. It
            contains a secret and will not be shown again. The previous URL (if any) no longer works.
          </Alert>
          <div>
            <label htmlFor={urlFieldId} className="mb-1.5 block text-sm font-medium text-slate-300">
              Endpoint URL
            </label>
            <input
              id={urlFieldId}
              value={shownUrl}
              readOnly
              onFocus={(event) => {
                event.currentTarget.select()
              }}
              className="w-full rounded-lg border border-navy-600 bg-navy-950 px-3 py-2 font-mono text-xs text-slate-100 focus:border-blue-500 focus:outline-none"
            />
          </div>
          <Button variant="secondary" onClick={() => void copy(shownUrl)}>
            {copied ? 'Copied' : 'Copy URL'}
          </Button>
        </div>
      )}
      {canManage && live && (
        <div className="mt-4 flex flex-wrap gap-2">
          <Button loading={busy === 'create'} onClick={() => void create()}>
            {configured ? 'Replace URL' : 'Create notification URL'}
          </Button>
          {configured && (
            <Button
              variant="secondary"
              onClick={() => {
                setConfirmDisable(true)
              }}
            >
              Turn off
            </Button>
          )}
        </div>
      )}
      <ConfirmDialog
        open={confirmDisable}
        title="Turn off change notifications?"
        confirmLabel="Turn off"
        busy={busy === 'disable'}
        onConfirm={() => void disable()}
        onCancel={() => {
          setConfirmDisable(false)
        }}
      >
        REVNEX will refuse notifications sent to the current URL. Scheduled and manual syncs keep
        working. Remove or deactivate the Outbound Message in Salesforce too, or it will keep retrying.
      </ConfirmDialog>
    </Panel>
  )
}
