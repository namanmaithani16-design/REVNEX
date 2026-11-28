import { useCallback, useEffect, useRef } from 'react'

import { useApiQuery } from '../../hooks/useApiQuery'
import { formatDate } from '../../lib/labels'
import { getCompanyEngagement } from '../../services/engagementService'
import type { Engagement, EngagementCategory, EngagementFactorKey } from '../../types/api'
import { ErrorState } from '../crm/ListStates'
import { Badge, type BadgeTone } from '../ui/Badge'
import { LoadingBlock } from '../ui/Spinner'

const CATEGORY_LABEL: Record<EngagementCategory, string> = {
  low: 'Low',
  medium: 'Medium',
  high: 'High',
}
const CATEGORY_TONE: Record<EngagementCategory, BadgeTone> = {
  low: 'warning',
  medium: 'info',
  high: 'success',
}
const FACTOR_LABEL: Record<EngagementFactorKey, string> = {
  volume: 'Volume',
  recency: 'Recency',
  consistency: 'Consistency',
  breadth: 'Breadth',
}

function points(value: number): string {
  return Number.isInteger(value) ? String(value) : value.toFixed(1)
}

function signed(value: number): string {
  return `${value > 0 ? '+' : '−'}${points(Math.abs(value))}`
}

function ChangeLine({ engagement }: { engagement: Engagement }) {
  const change = engagement.change
  if (!change) return null
  const since = formatDate(change.previous_computed_at)
  const before =
    change.previous_status === 'insufficient_data' || change.previous_score === null
      ? 'insufficient data'
      : `${String(change.previous_score)}${change.previous_category ? ` (${CATEGORY_LABEL[change.previous_category]})` : ''}`
  let summary = `Previously ${before} on ${since}.`
  if (engagement.score !== null && change.previous_score !== null) {
    const delta = engagement.score - change.previous_score
    summary = `${delta >= 0 ? 'Up' : 'Down'} ${String(Math.abs(delta))} from ${before} on ${since}.`
  }
  return (
    <p className="text-sm text-slate-300" data-testid="engagement-change">
      {summary}
    </p>
  )
}

/**
 * Company engagement (engagement-v1): a deterministic, explainable score from
 * the company's logged calls, meetings and emails. Never shows a number when
 * there is not enough data. ``refreshKey`` reloads it after activity changes.
 */
export function EngagementPanel({ companyId, refreshKey = 0 }: { companyId: string; refreshKey?: number }) {
  const { data, error, reload } = useApiQuery(
    useCallback((signal: AbortSignal) => getCompanyEngagement(companyId, signal), [companyId]),
  )
  // A new refreshKey (an activity was logged, edited or deleted) fetches again,
  // keeping the current result visible meanwhile.
  const seenKey = useRef(refreshKey)
  useEffect(() => {
    if (seenKey.current === refreshKey) return
    seenKey.current = refreshKey
    reload()
  }, [refreshKey, reload])

  if (error !== null) return <ErrorState error={error} onRetry={reload} />
  if (!data) return <LoadingBlock label="Loading engagement…" />

  const coverage = data.coverage
  return (
    <section aria-label="Engagement" className="space-y-4 text-sm">
      {data.status === 'scored' && data.score !== null && data.category !== null ? (
        <div className="flex items-baseline gap-3">
          <span className="text-4xl font-semibold text-slate-100" data-testid="engagement-score">
            {data.score}
          </span>
          <span className="text-slate-500">/ 100</span>
          <Badge tone={CATEGORY_TONE[data.category]}>{CATEGORY_LABEL[data.category]} engagement</Badge>
        </div>
      ) : (
        <div>
          <p className="font-medium text-slate-100">Not enough data to score</p>
          {data.reason && <p className="mt-1 text-slate-400">{data.reason}</p>}
        </div>
      )}

      <ChangeLine engagement={data} />

      {data.factors.length > 0 && (
        <ul className="space-y-3">
          {data.factors.map((factor) => {
            const percent = factor.max_points > 0 ? Math.min(100, (factor.points / factor.max_points) * 100) : 0
            const delta = data.change?.factor_deltas[factor.key]
            return (
              <li key={factor.key}>
                <div className="flex items-center justify-between gap-2">
                  <span className="text-slate-200">{FACTOR_LABEL[factor.key]}</span>
                  <span className="text-xs text-slate-400">
                    {points(factor.points)} / {factor.max_points}
                    {delta !== undefined && <span className="ml-2 text-slate-500">({signed(delta)})</span>}
                  </span>
                </div>
                <div
                  role="meter"
                  aria-label={`${FACTOR_LABEL[factor.key]} points`}
                  aria-valuemin={0}
                  aria-valuemax={factor.max_points}
                  aria-valuenow={factor.points}
                  className="mt-1 h-1.5 overflow-hidden rounded-full bg-navy-800"
                >
                  <div className="h-full rounded-full bg-blue-500" style={{ width: `${String(percent)}%` }} />
                </div>
                <p className="mt-1 text-xs text-slate-400">{factor.explanation}</p>
              </li>
            )
          })}
        </ul>
      )}

      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs text-slate-400">
        <dt>Window</dt>
        <dd className="text-slate-300">
          {formatDate(data.window_start)} – {formatDate(data.as_of)}
        </dd>
        <dt>Last interaction</dt>
        <dd className="text-slate-300">{data.last_activity_at ? formatDate(data.last_activity_at) : 'None'}</dd>
        <dt>Counted interactions</dt>
        <dd className="text-slate-300">{coverage.counted_touches}</dd>
        <dt>Model</dt>
        <dd className="text-slate-300">{data.model_version}</dd>
      </dl>
      <p className="text-xs text-slate-500">
        {coverage.note}
        {data.status === 'scored' && coverage.confidence === 'low' && ' Low confidence: few interactions logged.'}
        {(coverage.excluded_notes > 0 || coverage.excluded_scheduled > 0) &&
          ` Notes (${String(coverage.excluded_notes)}) and scheduled activities (${String(coverage.excluded_scheduled)}) are not counted.`}
      </p>
    </section>
  )
}
