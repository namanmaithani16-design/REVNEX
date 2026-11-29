import { Plus, Radar } from 'lucide-react'
import { useCallback, useState } from 'react'

import { useToast } from '../../app/toastContext'
import { useApiQuery } from '../../hooks/useApiQuery'
import { useAuth } from '../../hooks/useAuth'
import { useMembers } from '../../hooks/useMembers'
import { formatDate, formatDateTime, memberName } from '../../lib/labels'
import {
  ACTION_LABEL,
  ACTIONS_FROM,
  AUTO_RESOLVE_REASON,
  EVENT_LABEL,
  evidenceSummary,
  SEVERITY_TONE,
  STATUS_FILTERS,
  STATUS_LABEL,
  STATUS_TONE,
  safeHttpUrl,
  signalTypeLabel,
} from '../../lib/signalLabels'
import { getErrorMessage } from '../../services/apiClient'
import { changeSignalStatus, listCompanySignals, listSignalEvents, SIGNALS_PAGE_SIZE } from '../../services/signalService'
import type { BuyingSignal, Member, SignalAction, SignalStatusFilter } from '../../types/api'
import { ErrorState } from '../crm/ListStates'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { ConfirmDialog } from '../ui/ConfirmDialog'
import { EmptyState } from '../ui/EmptyState'
import { SelectField, TextAreaField } from '../ui/Field'
import { Pagination } from '../ui/Pagination'
import { LoadingBlock } from '../ui/Spinner'
import { SignalForm } from './SignalForm'

function SignalHistory({ signalId, members }: { signalId: string; members: Member[] | null }) {
  const { data, error, reload } = useApiQuery(
    useCallback((signal: AbortSignal) => listSignalEvents(signalId, signal), [signalId]),
  )
  if (error !== null) return <ErrorState error={error} onRetry={reload} />
  if (!data) return <LoadingBlock label="Loading history…" />
  return (
    <ol aria-label="Signal history" className="mt-2 space-y-1 border-l border-navy-700 pl-3 text-xs text-slate-400">
      {data.items.map((event) => (
        <li key={event.id}>
          <span className="text-slate-200">{EVENT_LABEL[event.event_type]}</span>
          {' · '}
          {formatDateTime(event.created_at)}
          {event.actor_user_id ? ` · ${memberName(members, event.actor_user_id)}` : ''}
          {event.reason && <span className="block text-slate-500">“{event.reason}”</span>}
          {event.event_type === 'auto_resolved' && typeof event.details.reason_code === 'string' && (
            <span className="block text-slate-500">
              Because {AUTO_RESOLVE_REASON[event.details.reason_code] ?? 'the rule no longer applies'}
            </span>
          )}
        </li>
      ))}
    </ol>
  )
}

interface PendingAction {
  signal: BuyingSignal
  action: SignalAction
}

/**
 * Buying signals of one company (Sprint 4D-2): manual signals with their
 * lifecycle (dismiss / resolve / reactivate) and history. Expired = an active
 * signal past its expiry date, as computed by the API.
 */
export function BuyingSignalsPanel({ companyId, accountOwnerId }: { companyId: string; accountOwnerId: string | null }) {
  const { user, can } = useAuth()
  const { notify } = useToast()
  const members = useMembers()
  const [status, setStatus] = useState<SignalStatusFilter>('active')
  const [page, setPage] = useState(1)
  const [creating, setCreating] = useState(false)
  const [pending, setPending] = useState<PendingAction | null>(null)
  const [reason, setReason] = useState('')
  const [busy, setBusy] = useState(false)
  const [historyOf, setHistoryOf] = useState<string | null>(null)

  const { data, error, reload } = useApiQuery(
    useCallback(
      (signal: AbortSignal) => listCompanySignals(companyId, { status, page }, signal),
      [companyId, status, page],
    ),
  )

  // UI convenience only: the API enforces the same rule.
  const canChange = (signal: BuyingSignal) =>
    can('signals:update_any') ||
    (can('signals:update_own') &&
      user !== null &&
      (signal.created_by_user_id === user.id || (accountOwnerId !== null && accountOwnerId === user.id)))

  async function confirmAction() {
    if (!pending) return
    setBusy(true)
    try {
      await changeSignalStatus(pending.signal.id, pending.action, reason.trim() || null)
      notify(`Signal ${pending.action === 'reactivate' ? 'reactivated' : `${pending.action}ed`}.`)
      setPending(null)
      setReason('')
      reload()
    } catch (caught) {
      notify(getErrorMessage(caught), 'error')
      setPending(null)
      reload()
    } finally {
      setBusy(false)
    }
  }

  return (
    <section aria-label="Buying signals" className="space-y-4">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="w-40">
          <SelectField
            label="Show"
            value={status}
            onChange={(value: string) => {
              setStatus(value as SignalStatusFilter)
              setPage(1)
            }}
            options={STATUS_FILTERS}
          />
        </div>
        {can('signals:create') && !creating && (
          <Button
            onClick={() => {
              setCreating(true)
            }}
          >
            <Plus aria-hidden="true" className="size-4" /> Add signal
          </Button>
        )}
      </div>

      {creating && (
        <div className="rounded-lg border border-navy-700 bg-navy-900/60 p-4">
          <SignalForm
            companyId={companyId}
            onCancel={() => {
              setCreating(false)
            }}
            onSaved={() => {
              setCreating(false)
              notify('Buying signal recorded.')
              setStatus('active')
              setPage(1)
              reload()
            }}
          />
        </div>
      )}

      {error !== null && <ErrorState error={error} onRetry={reload} />}
      {!data && error === null && <LoadingBlock label="Loading buying signals…" />}
      {data?.total === 0 && (
        <EmptyState
          icon={Radar}
          title={status === 'active' ? 'No active buying signals' : `No ${status === 'all' ? '' : `${status} `}signals`}
          description="Record evidence that this company may be ready to buy, such as a confirmed budget or a new champion."
        />
      )}
      {data && data.items.length > 0 && (
        <ul className="divide-y divide-navy-700/60 rounded-lg border border-navy-700">
          {data.items.map((signal) => {
            const link = safeHttpUrl(signal.evidence_url)
            const actions = canChange(signal) ? ACTIONS_FROM[signal.effective_status] : []
            return (
              <li key={signal.id} className="p-4" aria-label={`${signalTypeLabel(signal.signal_type)} signal`}>
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium text-slate-100">{signalTypeLabel(signal.signal_type)}</span>
                    <Badge tone={SEVERITY_TONE[signal.severity]}>{`${signal.severity} severity`}</Badge>
                    <Badge tone="neutral">{`${signal.confidence} confidence`}</Badge>
                    <Badge tone={STATUS_TONE[signal.effective_status]}>{STATUS_LABEL[signal.effective_status]}</Badge>
                    <Badge tone={signal.source === 'manual' ? 'neutral' : 'info'}>
                      {signal.source === 'manual' ? 'Manual' : 'Automatic'}
                    </Badge>
                  </div>
                  <div className="flex shrink-0 gap-1">
                    {actions.map((action) => (
                      <Button
                        key={action}
                        variant="ghost"
                        onClick={() => {
                          setPending({ signal, action })
                          setReason('')
                        }}
                      >
                        {ACTION_LABEL[action]}
                      </Button>
                    ))}
                  </div>
                </div>
                <p className="mt-2 text-sm whitespace-pre-line text-slate-300">{signal.reason}</p>
                {signal.source === 'derived' && (
                  <ul aria-label="Evidence" className="mt-1 space-y-0.5 text-xs text-slate-400">
                    {evidenceSummary(signal.signal_type, signal.evidence).map((line) => (
                      <li key={line}>{line}</li>
                    ))}
                    <li className="text-slate-500">
                      Detected automatically by {signal.model_version ?? 'a rule'} from data in REVNEX
                    </li>
                  </ul>
                )}
                <p className="mt-1 text-xs text-slate-500">
                  {[
                    `Observed ${formatDate(signal.observed_at)}`,
                    signal.last_observed_at && signal.last_observed_at !== signal.observed_at
                      ? `Last seen ${formatDate(signal.last_observed_at)}`
                      : null,
                    signal.expires_at
                      ? `${signal.is_expired ? 'Expired' : 'Expires'} ${formatDate(signal.expires_at)}`
                      : null,
                    signal.opportunity_name ? `Opportunity: ${signal.opportunity_name}` : null,
                    signal.created_by_user_id ? `By ${memberName(members.data, signal.created_by_user_id)}` : null,
                  ]
                    .filter(Boolean)
                    .join(' · ')}
                </p>
                {link && (
                  <a
                    href={link}
                    target="_blank"
                    rel="noreferrer noopener"
                    className="mt-1 inline-block max-w-full truncate text-xs text-blue-400 hover:text-blue-300"
                  >
                    Evidence: {new URL(link).hostname}
                  </a>
                )}
                {signal.status !== 'active' && signal.status_reason && (
                  <p className="mt-1 text-xs text-slate-500">
                    {STATUS_LABEL[signal.status]}: “{signal.status_reason}”
                  </p>
                )}
                <button
                  type="button"
                  className="mt-2 text-xs text-slate-400 hover:text-slate-200"
                  aria-expanded={historyOf === signal.id}
                  onClick={() => {
                    setHistoryOf(historyOf === signal.id ? null : signal.id)
                  }}
                >
                  {historyOf === signal.id ? 'Hide history' : 'Show history'}
                </button>
                {historyOf === signal.id && <SignalHistory signalId={signal.id} members={members.data} />}
              </li>
            )
          })}
        </ul>
      )}
      {data && data.total > SIGNALS_PAGE_SIZE && (
        <Pagination page={page} pageSize={SIGNALS_PAGE_SIZE} total={data.total} onPageChange={setPage} />
      )}

      <ConfirmDialog
        open={pending !== null}
        title={pending ? `${ACTION_LABEL[pending.action]} this signal?` : ''}
        confirmLabel={pending ? ACTION_LABEL[pending.action] : 'Confirm'}
        tone={pending?.action === 'dismiss' ? 'danger' : 'primary'}
        busy={busy}
        onConfirm={() => void confirmAction()}
        onCancel={() => {
          setPending(null)
        }}
      >
        <p className="mb-3">
          {pending?.action === 'reactivate'
            ? 'The signal becomes active again for another 90 days.'
            : 'The signal stays in the history; you can reactivate it later.'}
        </p>
        <TextAreaField label="Reason (optional)" rows={2} maxLength={500} value={reason} onChange={setReason} />
      </ConfirmDialog>
    </section>
  )
}
