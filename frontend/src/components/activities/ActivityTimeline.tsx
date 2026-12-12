import { History, Plus } from 'lucide-react'
import { useCallback, useState } from 'react'

import { useToast } from '../../app/toastContext'
import { useApiQuery } from '../../hooks/useApiQuery'
import { useAuth } from '../../hooks/useAuth'
import { useMembers } from '../../hooks/useMembers'
import { ACTIVITY_ICON, ACTIVITY_TYPE_LABEL, ACTIVITY_TYPES } from '../../lib/activityLabels'
import { formatDateTime, memberName } from '../../lib/labels'
import { deleteActivity, listActivities, type ActivityFilters } from '../../services/activityService'
import { getErrorMessage } from '../../services/apiClient'
import type { Activity, ActivityType } from '../../types/api'
import { ErrorState } from '../crm/ListStates'
import { SearchInput } from '../crm/SearchInput'
import { Badge } from '../ui/Badge'
import { Button } from '../ui/Button'
import { ConfirmDialog } from '../ui/ConfirmDialog'
import { EmptyState } from '../ui/EmptyState'
import { SelectField, TextField } from '../ui/Field'
import { Pagination } from '../ui/Pagination'
import { LoadingBlock } from '../ui/Spinner'
import { ActivityForm, type ActivityLinks } from './ActivityForm'

export const TIMELINE_PAGE_SIZE = 20

interface ActivityTimelineProps {
  /** Restrict the timeline to one record (company, contact, lead or opportunity). */
  links?: ActivityLinks
  /** Show the owner filter (organization-wide page). */
  showOwnerFilter?: boolean
  /** Called after an activity was logged, edited or deleted (e.g. to refresh a score). */
  onChanged?: () => void
}

/** Start / end of a local calendar day, as ISO 8601 UTC (the API needs a timezone). */
function dayStart(day: string): string {
  return new Date(`${day}T00:00:00`).toISOString()
}
function dayEnd(day: string): string {
  return new Date(`${day}T23:59:59.999`).toISOString()
}

export function ActivityTimeline({ links, showOwnerFilter = false, onChanged }: ActivityTimelineProps) {
  const { user, can } = useAuth()
  const { notify } = useToast()
  const members = useMembers()
  const [page, setPage] = useState(1)
  const [type, setType] = useState<ActivityType | ''>('')
  const [owner, setOwner] = useState('')
  const [from, setFrom] = useState('')
  const [to, setTo] = useState('')
  const [q, setQ] = useState('')
  const [creating, setCreating] = useState(false)
  const [editing, setEditing] = useState<string | null>(null)
  const [deleting, setDeleting] = useState<Activity | null>(null)
  const [busy, setBusy] = useState(false)

  const companyId = links?.company_id
  const contactId = links?.contact_id
  const leadId = links?.lead_id
  const opportunityId = links?.opportunity_id
  const query = useApiQuery(
    useCallback(
      (signal: AbortSignal) => {
        const filters: ActivityFilters = {
          page,
          page_size: TIMELINE_PAGE_SIZE,
          activity_type: type,
          q,
          owner_user_id: owner,
          company_id: companyId,
          contact_id: contactId,
          lead_id: leadId,
          opportunity_id: opportunityId,
          occurred_from: from ? dayStart(from) : undefined,
          occurred_to: to ? dayEnd(to) : undefined,
        }
        return listActivities(filters, signal)
      },
      [page, type, q, owner, from, to, companyId, contactId, leadId, opportunityId],
    ),
  )
  const { data, error, isLoading, reload } = query

  const failed = error !== null
  const showList = !failed && data !== null && data.items.length > 0
  const showPagination = !failed && data !== null && data.total > TIMELINE_PAGE_SIZE

  // The timeline shrank under the current page (e.g. its last activity was
  // deleted): go to the last page that still exists, keeping the filters. Only
  // from a completed, successful answer for the CURRENT page (never from a
  // previous one while loading, never after an error), and only ever to a
  // smaller page, so this cannot loop: the new page starts a request, and
  // isLoading stays true until it answers.
  if (!failed && !isLoading && data !== null && data.items.length === 0 && page > 1) {
    const lastPage = Math.max(1, Math.ceil(data.total / TIMELINE_PAGE_SIZE))
    if (lastPage < page) setPage(lastPage)
  }

  // Any change of filters starts again at page 1.
  function filterSetter<T>(set: (value: T) => void) {
    return (value: T) => {
      set(value)
      setPage(1)
    }
  }

  const mine = (activity: Activity) =>
    user !== null && (activity.owner_user_id === user.id || activity.created_by_user_id === user.id)
  const canEdit = (activity: Activity) =>
    can('activities:update_any') || (can('activities:update_own') && mine(activity))
  const canDelete = (activity: Activity) =>
    can('activities:delete_any') || (can('activities:delete_own') && mine(activity))

  async function confirmDelete() {
    if (!deleting) return
    setBusy(true)
    try {
      await deleteActivity(deleting.id)
      notify('Activity deleted.')
      setDeleting(null)
      reload()
      onChanged?.()
    } catch (caught) {
      notify(getErrorMessage(caught), 'error')
      setDeleting(null)
    } finally {
      setBusy(false)
    }
  }

  const ownerOptions = [
    { value: '', label: 'Any owner' },
    ...(members.data ?? []).map((m) => ({ value: m.user_id, label: memberName(members.data, m.user_id) })),
  ]

  return (
    <section aria-label="Activity timeline" className="space-y-4">
      <div className="flex flex-wrap items-end gap-3">
        <div className="min-w-[12rem] flex-1">
          <SearchInput label="Search activities" value={q} onSearch={filterSetter(setQ)} />
        </div>
        <div className="w-36">
          <SelectField
            label="Type"
            value={type}
            onChange={filterSetter((value: string) => {
              setType(value as ActivityType | '')
            })}
            options={[{ value: '', label: 'All types' }, ...ACTIVITY_TYPES]}
          />
        </div>
        {showOwnerFilter && (
          <div className="w-44">
            <SelectField label="Owner" value={owner} onChange={filterSetter(setOwner)} options={ownerOptions} />
          </div>
        )}
        <div className="w-40">
          <TextField label="From" type="date" value={from} onChange={filterSetter(setFrom)} />
        </div>
        <div className="w-40">
          <TextField label="To" type="date" value={to} onChange={filterSetter(setTo)} />
        </div>
        {can('activities:create') && !creating && (
          <Button
            onClick={() => {
              setCreating(true)
              setEditing(null)
            }}
          >
            <Plus aria-hidden="true" className="size-4" /> Log activity
          </Button>
        )}
      </div>

      {creating && (
        <div className="rounded-lg border border-navy-700 bg-navy-900/60 p-4">
          <ActivityForm
            fixedLinks={links}
            onCancel={() => {
              setCreating(false)
            }}
            onSaved={() => {
              setCreating(false)
              notify('Activity logged.')
              setPage(1)
              reload()
              onChanged?.()
            }}
          />
        </div>
      )}

      {/* useApiQuery keeps the PREVIOUS answer while a new one loads and after a
          failure. Nothing is shown next to an error; while loading, the previous
          list is dimmed (aria-busy) and an empty state is never shown, because
          both belong to the previous filter or page. */}
      {failed && <ErrorState error={error} onRetry={reload} />}
      {!failed && (!data || (isLoading && data.items.length === 0)) && <LoadingBlock label="Loading activities…" />}
      {!failed && !isLoading && data?.total === 0 && (
        <EmptyState
          icon={History}
          title="No activities yet"
          description="Calls, meetings, emails and notes appear here, newest first."
        />
      )}
      {(showList || showPagination) && (
        <div aria-busy={isLoading} className={isLoading ? 'space-y-4 opacity-60 transition-opacity' : 'space-y-4'}>
          {showList && (
            <ol className="divide-y divide-navy-700/60 rounded-lg border border-navy-700">
              {data.items.map((activity) => {
                const Icon = ACTIVITY_ICON[activity.activity_type]
                if (editing === activity.id) {
                  return (
                    <li key={activity.id} className="p-4">
                      <ActivityForm
                        activity={activity}
                        fixedLinks={links}
                        onCancel={() => {
                          setEditing(null)
                        }}
                        onSaved={() => {
                          setEditing(null)
                          notify('Activity saved.')
                          reload()
                          onChanged?.()
                        }}
                      />
                    </li>
                  )
                }
                return (
                  <li key={activity.id} className="flex gap-3 p-4">
                    <span className="mt-0.5 rounded-full bg-navy-800 p-2 ring-1 ring-inset ring-navy-600">
                      <Icon aria-hidden="true" className="size-4 text-blue-400" />
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium text-slate-100">{activity.title}</span>
                        <Badge tone="neutral">{ACTIVITY_TYPE_LABEL[activity.activity_type]}</Badge>
                        {activity.is_scheduled && <Badge tone="info">Scheduled</Badge>}
                        {activity.source !== 'manual' && <Badge tone="neutral">{activity.source}</Badge>}
                      </div>
                      <p className="mt-0.5 text-xs text-slate-400">
                        {[
                          formatDateTime(activity.occurred_at),
                          activity.direction === 'inbound' ? 'Inbound' : activity.direction === 'outbound' ? 'Outbound' : null,
                          activity.duration_minutes !== null ? `${String(activity.duration_minutes)} min` : null,
                          activity.owner_user_id ? `Owner: ${memberName(members.data, activity.owner_user_id)}` : null,
                        ]
                          .filter(Boolean)
                          .join(' · ')}
                      </p>
                      {activity.description && (
                        <p className="mt-2 whitespace-pre-line text-sm text-slate-300">{activity.description}</p>
                      )}
                    </div>
                    <div className="flex shrink-0 items-start gap-1">
                      {canEdit(activity) && (
                        <Button
                          variant="ghost"
                          aria-label={`Edit ${activity.title}`}
                          onClick={() => {
                            setEditing(activity.id)
                            setCreating(false)
                          }}
                        >
                          Edit
                        </Button>
                      )}
                      {canDelete(activity) && (
                        <Button
                          variant="ghost"
                          aria-label={`Delete ${activity.title}`}
                          onClick={() => {
                            setDeleting(activity)
                          }}
                        >
                          Delete
                        </Button>
                      )}
                    </div>
                  </li>
                )
              })}
            </ol>
          )}
          {showPagination && (
            <Pagination page={page} pageSize={TIMELINE_PAGE_SIZE} total={data.total} onPageChange={setPage} />
          )}
        </div>
      )}

      <ConfirmDialog
        open={deleting !== null}
        title="Delete activity?"
        confirmLabel="Delete"
        busy={busy}
        onConfirm={() => void confirmDelete()}
        onCancel={() => {
          setDeleting(null)
        }}
      >
        {deleting ? `"${deleting.title}" will be removed from the timeline. This cannot be undone.` : null}
      </ConfirmDialog>
    </section>
  )
}
