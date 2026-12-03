import { useState } from 'react'
import { Link } from 'react-router'

import { formatDate } from '../../lib/labels'
import {
  evidenceSummary,
  SEVERITY_TONE,
  safeHttpUrl,
  signalTypeLabel,
  SOURCE_LABEL,
  STATUS_LABEL,
  STATUS_TONE,
} from '../../lib/signalLabels'
import { TOUCH_TEXT_CONTROL } from '../../lib/touchTargets'
import type { BuyingSignal, Member } from '../../types/api'
import { SignalHistory } from '../signals/SignalHistory'
import { Badge } from '../ui/Badge'

function datesText(signal: BuyingSignal): string {
  return [
    `Observed ${formatDate(signal.observed_at)}`,
    signal.last_observed_at && signal.last_observed_at !== signal.observed_at
      ? `Last seen ${formatDate(signal.last_observed_at)}`
      : null,
    // Expiry as computed by the API (effective_status / is_expired), never in the browser.
    signal.expires_at ? `${signal.is_expired ? 'Expired' : 'Expires'} ${formatDate(signal.expires_at)}` : null,
  ]
    .filter(Boolean)
    .join(' · ')
}

/**
 * One buying signal in the Command Center (Sprint 5.3d), READ-ONLY: exactly
 * the API's fields. Dismiss / resolve / reactivate stay on the company page
 * (the list carries no account owner, so `signals:update_own` cannot be
 * judged here). The history loads only when opened.
 */
export function SignalItem({
  signal,
  canOpenCompany,
  members,
}: {
  signal: BuyingSignal
  /** companies:read: link the company; otherwise its name (from the API) as text. */
  canOpenCompany: boolean
  members: Member[] | null
}) {
  const [showHistory, setShowHistory] = useState(false)
  const typeLabel = signalTypeLabel(signal.signal_type)
  const link = safeHttpUrl(signal.evidence_url)
  const evidence = signal.source === 'derived' ? evidenceSummary(signal.signal_type, signal.evidence) : []
  return (
    <li className="py-4" aria-label={`${typeLabel} signal at ${signal.company_name}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-medium text-slate-100">{typeLabel}</span>
        <Badge tone={SEVERITY_TONE[signal.severity]}>{`${signal.severity} severity`}</Badge>
        <Badge tone="neutral">{`${signal.confidence} confidence`}</Badge>
        <Badge tone={STATUS_TONE[signal.effective_status]}>{STATUS_LABEL[signal.effective_status]}</Badge>
        <Badge tone={signal.source === 'manual' ? 'neutral' : 'info'}>{SOURCE_LABEL[signal.source]}</Badge>
      </div>
      <p className="mt-2 text-sm whitespace-pre-line text-slate-300">{signal.reason}</p>
      {signal.source === 'derived' && (
        <ul aria-label="Evidence" className="mt-1 space-y-0.5 text-xs text-slate-400">
          {evidence.map((line) => (
            <li key={line}>{line}</li>
          ))}
          <li className="text-slate-400">Detected automatically by {signal.model_version ?? 'a rule'} from data in REVNEX</li>
        </ul>
      )}
      <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-xs text-slate-400">
        {canOpenCompany ? (
          <Link to={`/companies/${signal.company_id}`} className="text-slate-300 hover:text-blue-300">
            {signal.company_name}
          </Link>
        ) : (
          <span className="text-slate-300">{signal.company_name}</span>
        )}
        {signal.opportunity_name && (
          <>
            <span aria-hidden="true">›</span>
            <span className="text-slate-300">{signal.opportunity_name}</span>
          </>
        )}
        <span>· {datesText(signal)}</span>
      </div>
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
        <p className="mt-1 text-xs text-slate-400">
          {STATUS_LABEL[signal.status]}: “{signal.status_reason}”
        </p>
      )}
      <button
        type="button"
        className={`mt-2 flex w-fit items-center text-xs text-slate-400 hover:text-slate-200 ${TOUCH_TEXT_CONTROL}`}
        aria-expanded={showHistory}
        onClick={() => {
          setShowHistory(!showHistory)
        }}
      >
        {showHistory ? 'Hide history' : 'Show history'}
      </button>
      {showHistory && <SignalHistory signalId={signal.id} members={members} />}
    </li>
  )
}
