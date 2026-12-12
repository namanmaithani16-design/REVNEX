import { Radar } from 'lucide-react'
import { useCallback } from 'react'

import { useApiQuery } from '../../hooks/useApiQuery'
import { useAuth } from '../../hooks/useAuth'
import { useSignalFilters } from '../../hooks/useSignalFilters'
import { LEVELS, SIGNAL_TYPE_OPTIONS, SOURCE_LABEL, STATUS_FILTERS, STATUS_LABEL } from '../../lib/signalLabels'
import {
  COMMAND_CENTER_SIGNALS_PAGE_SIZE,
  DEFAULT_SIGNAL_STATUS,
  isFilteredBeyondDefault,
  type SignalFilters,
} from '../../lib/signalFilters'
import { getErrorStatus } from '../../services/apiClient'
import { listSignals } from '../../services/signalService'
import type { BuyingSignal, Member, Page, SignalLevel, SignalSource, SignalStatusFilter } from '../../types/api'
import { ErrorState } from '../crm/ListStates'
import { Button } from '../ui/Button'
import { EmptyState } from '../ui/EmptyState'
import { SelectField } from '../ui/Field'
import { Pagination } from '../ui/Pagination'
import { Panel } from '../ui/Panel'
import { PanelSkeleton } from './PanelSkeleton'
import { SignalItem } from './SignalItem'

const ALL = ''

export const OWNER_NOTE = "Shows every company's signals; the owner filter of Next actions does not apply here."

function countText(total: number, status: SignalStatusFilter): string {
  const noun = total === 1 ? 'signal' : 'signals'
  return status === 'all' ? `${String(total)} ${noun}` : `${String(total)} ${STATUS_LABEL[status].toLowerCase()} ${noun}`
}

function Filters({ filters, setFilters }: { filters: SignalFilters; setFilters: (changes: Partial<SignalFilters>) => void }) {
  return (
    // A grid, so no single filter wraps onto a row of its own: 1 column on phones,
    // 2 x 2 from sm (tablets), all 4 in one row from lg. Each select fills its cell
    // (the Type select shrinks with it).
    <div data-testid="signal-filters" className="mb-1 grid grid-cols-1 items-end gap-3 sm:grid-cols-2 lg:grid-cols-4">
      <div>
        <SelectField
          label="Status"
          value={filters.status}
          onChange={(value: string) => {
            setFilters({ status: value as SignalStatusFilter })
          }}
          options={STATUS_FILTERS}
        />
      </div>
      <div>
        <SelectField
          label="Type"
          value={filters.type ?? ALL}
          onChange={(value: string) => {
            setFilters({ type: value === ALL ? null : value })
          }}
          options={[{ value: ALL, label: 'All types' }, ...SIGNAL_TYPE_OPTIONS]}
        />
      </div>
      <div>
        <SelectField
          label="Severity"
          value={filters.severity ?? ALL}
          onChange={(value: string) => {
            setFilters({ severity: value === ALL ? null : (value as SignalLevel) })
          }}
          options={[{ value: ALL, label: 'All severities' }, ...LEVELS]}
        />
      </div>
      <div>
        <SelectField
          label="Source"
          value={filters.source ?? ALL}
          onChange={(value: string) => {
            setFilters({ source: value === ALL ? null : (value as SignalSource) })
          }}
          options={[
            { value: ALL, label: 'All sources' },
            ...(Object.keys(SOURCE_LABEL) as SignalSource[]).map((value) => ({ value, label: SOURCE_LABEL[value] })),
          ]}
        />
      </div>
    </div>
  )
}

function ListError({ error, onRetry, onClear }: { error: unknown; onRetry: () => void; onClear: () => void }) {
  const status = getErrorStatus(error)
  if (status === 403) {
    return <EmptyState icon={Radar} title="Not available for your role" description="Buying signals need permission to read signals." />
  }
  if (status === 422) {
    return (
      <div className="space-y-2 text-sm text-amber-200">
        <p>This filter isn't supported by the server.</p>
        <Button variant="secondary" onClick={onClear}>
          Clear filters
        </Button>
      </div>
    )
  }
  return <ErrorState error={error} onRetry={onRetry} />
}

function EmptyList({
  data,
  filtered,
  onFirstPage,
  onClear,
}: {
  data: Page<BuyingSignal>
  filtered: boolean
  onFirstPage: () => void
  onClear: () => void
}) {
  if (data.page > 1) {
    return (
      <div className="space-y-2 text-sm text-slate-400">
        <p>This page is now empty: the list changed since it was opened.</p>
        <Button variant="secondary" onClick={onFirstPage}>
          Go to first page
        </Button>
      </div>
    )
  }
  if (filtered) {
    return (
      <div className="space-y-2">
        <EmptyState icon={Radar} title="No signals match these filters" description="Other filters may still have signals." />
        <Button variant="secondary" onClick={onClear}>
          Clear filters
        </Button>
      </div>
    )
  }
  return (
    <EmptyState
      icon={Radar}
      title="No active buying signals"
      description="Automatic signals are detected from activities and opportunities; manual ones are recorded on a company page."
    />
  )
}

function SignalsPanelBody({ members }: { members: Member[] | null }) {
  const { can } = useAuth()
  const { filters, setFilters } = useSignalFilters()
  const { status, type, severity, source, page } = filters

  const { data, error, isLoading, reload } = useApiQuery(
    useCallback(
      (signal: AbortSignal) =>
        listSignals(
          {
            status,
            page,
            page_size: COMMAND_CENTER_SIGNALS_PAGE_SIZE,
            ...(type ? { signal_type: type } : {}),
            ...(severity ? { severity } : {}),
            ...(source ? { source } : {}),
          },
          signal,
        ),
      [status, type, severity, source, page],
    ),
  )

  const clear = () => {
    setFilters({ status: DEFAULT_SIGNAL_STATUS, type: null, severity: null, source: null })
  }

  // useApiQuery keeps the PREVIOUS answer while a new one loads. Its total and its
  // emptiness belong to the previous filters, so they are shown only once the
  // answer for the current filters has arrived (the list itself is dimmed meanwhile).
  const current = error === null && !isLoading ? data : null

  return (
    <Panel headingLevel={3}
      title="Signals"
      icon={Radar}
      action={
        // Always mounted, so screen readers announce the new count after a filter change.
        <span aria-live="polite" className="text-xs text-slate-400">
          {current ? countText(current.total, status) : ''}
        </span>
      }
    >
      <Filters filters={filters} setFilters={setFilters} />
      <p className="mb-3 text-xs text-slate-400">
        Newest observation first. {OWNER_NOTE} Dismiss, resolve or reactivate a signal on its company page.
      </p>

      {error !== null && <ListError error={error} onRetry={reload} onClear={clear} />}
      {error === null && (!data || (isLoading && data.items.length === 0)) && (
        <PanelSkeleton label="Loading buying signals…" rows={4} />
      )}
      {current?.items.length === 0 && (
        <EmptyList
          data={current}
          filtered={isFilteredBeyondDefault(filters)}
          onFirstPage={() => {
            setFilters({ page: 1 })
          }}
          onClear={clear}
        />
      )}
      {error === null && data && data.items.length > 0 && (
        <div aria-busy={isLoading} className={isLoading ? 'opacity-60 transition-opacity' : undefined}>
          <ul className="divide-y divide-navy-700/70" aria-label="Buying signals list">
            {data.items.map((signal) => (
              <SignalItem key={signal.id} signal={signal} canOpenCompany={can('companies:read')} members={members} />
            ))}
          </ul>
          <div className="-mx-5 -mb-5 mt-2">
            <Pagination
              page={data.page}
              pageSize={COMMAND_CENTER_SIGNALS_PAGE_SIZE}
              total={data.total}
              onPageChange={(next) => {
                setFilters({ page: next })
              }}
            />
          </div>
        </div>
      )}
    </Panel>
  )
}

/**
 * Buying signals of the whole organization (Sprint 5.3d): GET /signals in
 * the API's order (newest observation first), 10 per page, with the status /
 * type / severity / source filters the API supports. Read-only. The caller
 * renders it only with signals:read.
 */
export function SignalsPanel({ members }: { members: Member[] | null }) {
  // `members`: the page's ONE member list (null without members:read), for names in the history.
  return <SignalsPanelBody members={members} />
}
