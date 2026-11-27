import { useCallback } from 'react'
import { Link } from 'react-router'

import { Alert } from '../../components/ui/Alert'
import { Button } from '../../components/ui/Button'
import { LoadingBlock } from '../../components/ui/Spinner'
import { useApiQuery } from '../../hooks/useApiQuery'
import { AuthCard } from '../../layouts/AuthLayout'
import { formatDateTime } from '../../lib/labels'
import { getErrorMessage, getErrorStatus } from '../../services/apiClient'
import { getDevOutbox } from '../../services/authService'

/** Turn the reset URL in an email body into an in-app link. */
function linkify(body: string) {
  const match = /https?:\/\/\S+\/reset-password#token=\S+/.exec(body)
  if (!match) return <p className="whitespace-pre-wrap">{body}</p>
  const url = new URL(match[0])
  const [before, after] = body.split(match[0])
  return (
    <p className="whitespace-pre-wrap break-words">
      {before}
      <Link to={`/reset-password${url.hash}`} className="font-medium text-blue-400 underline">
        Open reset link
      </Link>
      {after}
    </p>
  )
}

/**
 * Development only. The backend serves /api/v1/dev/outbox only when
 * EMAIL_BACKEND=dev_outbox, which it refuses outside development/test.
 */
export function DevOutboxPage() {
  const fetchOutbox = useCallback((signal: AbortSignal) => getDevOutbox().then((m) => (signal.aborted ? [] : m)), [])
  const { data, error, isLoading, reload } = useApiQuery(fetchOutbox)

  return (
    <AuthCard
      title="Development outbox"
      description="Emails REVNEX would have sent. Real email delivery is not connected."
      footer={
        <Link to="/login" className="font-medium text-blue-400 hover:text-blue-300">
          Back to sign in
        </Link>
      }
    >
      <div className="space-y-3">
        <Button variant="secondary" onClick={reload}>
          Refresh
        </Button>
        {isLoading && !data && <LoadingBlock />}
        {error !== null && (
          <Alert tone="error">
            {getErrorStatus(error) === 404
              ? 'The development outbox is disabled on this server.'
              : getErrorMessage(error)}
          </Alert>
        )}
        {data?.length === 0 && <Alert tone="info">No emails yet.</Alert>}
        {data?.map((message) => (
          <article
            key={`${message.created_at}-${message.subject}`}
            className="rounded-lg border border-navy-700 bg-navy-950/60 p-4 text-sm text-slate-300"
          >
            <p className="font-medium text-white">{message.subject}</p>
            <p className="mb-2 text-xs text-slate-500">
              To {message.to} · {formatDateTime(message.created_at)}
            </p>
            {linkify(message.body)}
          </article>
        ))}
      </div>
    </AuthCard>
  )
}
