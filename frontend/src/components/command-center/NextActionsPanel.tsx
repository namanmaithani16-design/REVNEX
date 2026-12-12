import { ListChecks } from 'lucide-react'
import { useCallback } from 'react'

import { useApiQuery } from '../../hooks/useApiQuery'
import { useAuth } from '../../hooks/useAuth'
import { useNextActionsFilters } from '../../hooks/useNextActionsFilters'
import { ACTION_CATEGORY_LABELS, ACTION_CATEGORY_ORDER, codesForCategory, isActionCategory } from '../../lib/actionLabels'
import { fullName, plural } from '../../lib/labels'
import { NEXT_ACTIONS_PAGE_SIZE, OWNER_ME, ownerUserId } from '../../lib/nextActionsFilters'
import { getApiError, getErrorStatus } from '../../services/apiClient'
import { getNextActions } from '../../services/intelligenceService'
import type { Member, NextActionsPage } from '../../types/api'
import { ErrorState } from '../crm/ListStates'
import { Button } from '../ui/Button'
import { EmptyState } from '../ui/EmptyState'
import { SelectField } from '../ui/Field'
import { Pagination } from '../ui/Pagination'
import { Panel } from '../ui/Panel'
import { NextActionItem } from './NextActionItem'
import { PanelSkeleton } from './PanelSkeleton'

const ALL = ''

/** "1 account or deal" / "3 accounts or deals". */
function notComputedText(count: number): string {
  return count === 1 ? '1 account or deal' : `${String(count)} accounts or deals`
}

export const OWNER_SEMANTICS =
  "Owner means the account owner for account actions and deals of an account, and the deal owner for deals without a company."

interface Option {
  value: string
  label: string
}

function ownerOptions(memberOptions: Option[], selected: string | null): Option[] {
  const options: Option[] = [
    { value: ALL, label: 'All owners' },
    { value: OWNER_ME, label: 'Mine' },
    ...memberOptions,
  ]
  // An owner from the URL that is not a known member is still applied (the API
  // accepts it); it is labelled honestly instead of being given a name.
  if (selected !== null && !options.some((option) => option.value === selected)) {
    options.push({ value: selected, label: 'Selected owner' })
  }
  return options
}

function OwnerSelect({ value, options, onChange }: { value: string | null; options: Option[]; onChange: (v: string) => void }) {
  return (
    <div className="w-52">
      <SelectField label="Owner" value={value ?? ALL} onChange={onChange} options={ownerOptions(options, value)} />
    </div>
  )
}

/** Owner picker with the organization's members (needs members:read). */
function MemberOwnerSelect({
  value,
  members,
  onChange,
}: {
  value: string | null
  members: Member[]
  onChange: (v: string) => void
}) {
  const { user } = useAuth()
  const options = members
    .filter((member) => member.status === 'active' && member.user_id !== user?.id)
    .map((member) => ({ value: member.user_id, label: fullName(member) || member.email }))
  return <OwnerSelect value={value} options={options} onChange={onChange} />
}

function ListError({ error, onRetry, onClear }: { error: unknown; onRetry: () => void; onClear: () => void }) {
  const status = getErrorStatus(error)
  if (status === 403) {
    return <EmptyState icon={ListChecks} title="Not available for your role" description="Next actions need read access to companies, opportunities and signals." />
  }
  if (status === 422 && getApiError(error)?.code === 'invalid_action_code') {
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
  data: NextActionsPage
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
        <EmptyState icon={ListChecks} title="No suggestions match these filters" description="Other filters may still have suggestions." />
        <Button variant="secondary" onClick={onClear}>
          Clear filters
        </Button>
      </div>
    )
  }
  if (data.not_computed > 0) {
    return (
      <EmptyState
        icon={ListChecks}
        title="No suggestions yet"
        description={`${notComputedText(data.not_computed)} ${data.not_computed === 1 ? 'has' : 'have'} no computed priority yet; the priority worker computes them.`}
      />
    )
  }
  return (
    <EmptyState
      icon={ListChecks}
      title="No suggestions right now"
      description="The stored priorities contain no suggested actions."
    />
  )
}

/**
 * Next actions (Sprint 5.3c): the STORED suggestions of priority-v1
 * (GET /intelligence/actions) in the API's order, with category / owner
 * filters and pages of 10. Suggestions only: REVNEX never completes,
 * dismisses or executes them. The caller renders this only with read access
 * to companies, opportunities and signals.
 */
export function NextActionsPanel({ members }: { members: Member[] | null }) {
  const { user, can } = useAuth()
  const { filters, setFilters } = useNextActionsFilters()
  const { category, owner, page } = filters
  const userId = user?.id ?? null

  const { data, error, isLoading, reload } = useApiQuery(
    useCallback(
      (signal: AbortSignal) => {
        const codes = codesForCategory(category)
        const ownerId = ownerUserId(owner, userId)
        return getNextActions(
          {
            page,
            page_size: NEXT_ACTIONS_PAGE_SIZE,
            ...(codes ? { code: codes } : {}),
            ...(ownerId ? { owner_user_id: ownerId } : {}),
          },
          signal,
        )
      },
      [category, owner, page, userId],
    ),
  )

  const filtered = category !== null || owner !== null
  // useApiQuery keeps the PREVIOUS answer while a new one loads. Its total, its
  // emptiness and its not-computed note belong to the previous filters or page,
  // so they are shown only once the answer for the current ones has arrived
  // (the list itself is dimmed meanwhile).
  const current = error === null && !isLoading ? data : null
  const clear = () => {
    setFilters({ category: null, owner: null })
  }
  const changeOwner = (value: string) => {
    setFilters({ owner: value === ALL ? null : value })
  }

  return (
    <Panel headingLevel={3}
      title="Suggestions"
      icon={ListChecks}
      action={
        // Always mounted, so screen readers announce the new count after a filter change.
        <span aria-live="polite" className="text-xs text-slate-400">
          {current ? plural(current.total, 'suggestion') : ''}
        </span>
      }
    >
      <p className="mb-3 text-xs text-slate-400">Suggestions only: REVNEX doesn't track, complete or carry them out.</p>
      <div className="mb-1 flex flex-wrap items-end gap-3">
        <div className="w-52">
          <SelectField
            label="Category"
            value={category ?? ALL}
            onChange={(value: string) => {
              setFilters({ category: isActionCategory(value) ? value : null })
            }}
            options={[
              { value: ALL, label: 'All categories' },
              ...ACTION_CATEGORY_ORDER.map((value) => ({ value, label: ACTION_CATEGORY_LABELS[value].label })),
            ]}
          />
        </div>
        {can('members:read') ? (
          <MemberOwnerSelect value={owner} members={members ?? []} onChange={changeOwner} />
        ) : (
          <OwnerSelect value={owner} options={[]} onChange={changeOwner} />
        )}
      </div>
      <p className="mb-3 text-xs text-slate-400">{OWNER_SEMANTICS}</p>

      {error !== null && <ListError error={error} onRetry={reload} onClear={clear} />}
      {error === null && (!data || (isLoading && data.items.length === 0)) && (
        <PanelSkeleton label="Loading next actions…" rows={4} />
      )}
      {current?.items.length === 0 && (
        <EmptyList
          data={current}
          filtered={filtered}
          onFirstPage={() => {
            setFilters({ page: 1 })
          }}
          onClear={clear}
        />
      )}
      {error === null && data && data.items.length > 0 && (
        <div aria-busy={isLoading} className={isLoading ? 'opacity-60 transition-opacity' : undefined}>
          <ul className="divide-y divide-navy-700/70" aria-label="Suggested next actions">
            {data.items.map((action) => (
              <NextActionItem key={action.id} action={action} />
            ))}
          </ul>
          <div className="-mx-5 -mb-5 mt-2">
            <Pagination
              page={data.page}
              pageSize={NEXT_ACTIONS_PAGE_SIZE}
              total={data.total}
              onPageChange={(next) => {
                setFilters({ page: next })
              }}
            />
          </div>
        </div>
      )}
      {current && current.not_computed > 0 && current.items.length > 0 && (
        <p className="mt-6 text-xs text-slate-400">
          {notComputedText(current.not_computed)} {current.not_computed === 1 ? 'has' : 'have'} no
          computed priority yet, so {current.not_computed === 1 ? 'it contributes' : 'they contribute'} no suggestions here.
        </p>
      )}
    </Panel>
  )
}
