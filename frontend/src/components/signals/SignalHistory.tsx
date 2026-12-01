import { useCallback } from 'react'

import { useApiQuery } from '../../hooks/useApiQuery'
import { formatDateTime, memberName } from '../../lib/labels'
import { AUTO_RESOLVE_REASON, EVENT_LABEL } from '../../lib/signalLabels'
import { listSignalEvents } from '../../services/signalService'
import type { Member } from '../../types/api'
import { ErrorState } from '../crm/ListStates'
import { LoadingBlock } from '../ui/Spinner'

/**
 * The history of one buying signal (GET /signals/{id}/events, oldest first),
 * loaded when rendered. Used by the company page and, since Sprint 5.3d, the
 * Command Center (both only render it on demand).
 */
export function SignalHistory({ signalId, members }: { signalId: string; members: Member[] | null }) {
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
          {/* Named only when the member list is known (never a guessed "Former member"). */}
          {event.actor_user_id && members !== null ? ` · ${memberName(members, event.actor_user_id)}` : ''}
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
