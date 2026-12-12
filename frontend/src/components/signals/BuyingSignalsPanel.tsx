import { Plus, Radar } from 'lucide-react'
import { useCallback, useState } from 'react'

import { useToast } from '../../app/toastContext'
import { useApiQuery } from '../../hooks/useApiQuery'
import { useAuth } from '../../hooks/useAuth'
import { useMembers } from '../../hooks/useMembers'
import { formatDate, memberName } from '../../lib/labels'
import {
  ACTION_LABEL,
  ACTIONS_FROM,
  evidenceSummary,
  SEVERITY_TONE,
  STATUS_FILTERS,
  STATUS_LABEL,
  STATUS_TONE,
  safeHttpUrl,
  signalTypeLabel,
} from '../../lib/signalLabels'
import { getErrorMessage } from '../../services/apiClient'
import { changeSignalStatus, listCompanySignals, SIGNALS_PAGE_SIZE } from '../../services/signalService'
import type { BuyingSignal, SignalAction, SignalStatusFilter } from '../../types/api'
import { ErrorState } from '../crm/ListStates'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { ConfirmDialog } from '../ui/ConfirmDialog'
import { EmptyState } from '../ui/EmptyState'
import { SelectField, TextAreaField } from '../ui/Field'
import { Pagination } from '../ui/Pagination'
import { LoadingBlock } from '../ui/Spinner'
import { SignalForm } from './SignalForm'
import { SignalHistory } from './SignalHistory'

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

  const { data, error, isLoading, reload } = useApiQuery(
    useCallback(
      (signal: AbortSignal) => listCompanySignals(companyId, { status, page }, signal),
      [companyId, status, page],
    ),
  )

  const failed = error !== null
  const showList = !failed && data !== null && data.items.length > 0
  const showPagination = !failed && data !== null && data.total > SIGNALS_PAGE_SIZE

  // The list shrank under the current page (e.g. its last signal was dismissed):
  // go to the last page that still exists. Only from a completed, successful
  // answer for the CURRENT page (never from a previous one while loading, never
  // after an error), and only ever to a smaller page, so this cannot loop: the
  // new page starts a request, and isLoading stays true until it answers.
  if (!failed && !isLoading && data !== null && data.items.length === 0 && page > 1) {
    const lastPage = Math.max(1, Math.ceil(data.total / SIGNALS_PAGE_SIZE))
    if (lastPage < page) setPage(lastPage)
  }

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

      {/* useApiQuery keeps the PREVIOUS answer while a new one loads and after a
          failure. Nothing is shown next to an error; while loading, the previous
          list is dimmed (aria-busy) and an empty state is never shown, because
          both belong to the previous filter or page. */}
      {failed && <ErrorState error={error} onRetry={reload} />}
      {!failed && (!data || (isLoading && data.items.length === 0)) && <LoadingBlock label="Loading buying signals…" />}
      {!failed && !isLoading && data?.total === 0 && (
        <EmptyState
          icon={Radar}
          title={status === 'active' ? 'No active buying signals' : `No ${status === 'all' ? '' : `${status} `}signals`}
          description="Record evidence that this company may be ready to buy, such as a confirmed budget or a new champion."
        />
      )}
      {(showList || showPagination) && (
        <div aria-busy={isLoading} className={isLoading ? 'space-y-4 opacity-60 transition-opacity' : 'space-y-4'}>
          {showList && (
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
          {showPagination && (
            <Pagination page={page} pageSize={SIGNALS_PAGE_SIZE} total={data.total} onPageChange={setPage} />
          )}
        </div>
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
