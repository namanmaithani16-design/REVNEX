import { ArrowRightLeft, Pencil, Plus, Trash2, Users } from 'lucide-react'
import { useCallback, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { PageHeader } from '../../components/PageHeader'
import { LeadsContactsTabs } from '../../components/crm/LeadsContactsTabs'
import { DetailList, EmptyTable, ErrorState, TableCard, Td, Th } from '../../components/crm/ListStates'
import { SearchInput } from '../../components/crm/SearchInput'
import { Badge } from '../../components/ui/Badge'
import { Button, ButtonLink } from '../../components/ui/Button'
import { ActivityTimeline } from '../../components/activities/ActivityTimeline'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { FilterSelect } from '../../components/ui/Field'
import { Pagination } from '../../components/ui/Pagination'
import { Panel } from '../../components/ui/Panel'
import { LoadingBlock } from '../../components/ui/Spinner'
import { useToast } from '../../app/toastContext'
import { useApiQuery } from '../../hooks/useApiQuery'
import { useAuth } from '../../hooks/useAuth'
import { useListParams } from '../../hooks/useListParams'
import { useMembers } from '../../hooks/useMembers'
import {
  formatDate,
  formatDateTime,
  fullName,
  labelOf,
  LEAD_RATINGS,
  LEAD_SOURCES,
  LEAD_STATUSES,
  memberName,
  STATUS_TONE,
} from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import { createLead, deleteLead, getLead, listLeads, updateLead } from '../../services/crmService'
import type { Lead, LeadRating, LeadSource, LeadStatus } from '../../types/api'
import { ConvertLeadDialog } from './ConvertLeadDialog'
import { LeadForm } from './LeadForm'

const PAGE_SIZE = 25
const FILTERS = ['q', 'status', 'source', 'rating', 'owner_user_id', 'sort'] as const
const SORTS = [
  { value: '', label: 'Newest first' },
  { value: 'created_at', label: 'Oldest first' },
  { value: '-updated_at', label: 'Recently updated' },
  { value: 'last_name', label: 'Last name (A–Z)' },
]

function canEditLead(can: (p: string) => boolean, userId: string | undefined, lead: Lead): boolean {
  if (can('leads:update_any')) return true
  return (
    can('leads:update_own') &&
    userId !== undefined &&
    (lead.owner_user_id === userId || lead.created_by_user_id === userId)
  )
}

export function LeadsPage() {
  const { can } = useAuth()
  const members = useMembers()
  const { values, page, setValue, setPage, queryString } = useListParams(FILTERS)

  const fetcher = useCallback(
    (signal: AbortSignal) => {
      const params = new URLSearchParams(queryString)
      return listLeads(
        {
          page: Number(params.get('page') ?? '1') || 1,
          page_size: PAGE_SIZE,
          q: params.get('q') ?? '',
          status: (params.get('status') ?? '') as LeadStatus | '',
          source: (params.get('source') ?? '') as LeadSource | '',
          rating: (params.get('rating') ?? '') as LeadRating | '',
          owner_user_id: params.get('owner_user_id') ?? '',
          sort: params.get('sort') ?? '-created_at',
        },
        signal,
      )
    },
    [queryString],
  )
  const { data, error, isLoading, reload } = useApiQuery(fetcher)
  const onSearch = useCallback((value: string) => {
    setValue('q', value)
  }, [setValue])
  const filtered = Boolean(values.q || values.status || values.source || values.rating || values.owner_user_id)

  return (
    <>
      <PageHeader
        title="Leads & Contacts"
        description="Potential buyers, from first touch through qualification."
        actions={
          can('leads:create') && (
            <ButtonLink to="/leads/new">
              <Plus aria-hidden="true" className="size-4" /> New lead
            </ButtonLink>
          )
        }
      />
      <LeadsContactsTabs />
      <TableCard
        toolbar={
          <>
            <SearchInput label="Search name, email or company" value={values.q} onSearch={onSearch} />
            <FilterSelect
              label="Status"
              value={values.status}
              onChange={(value) => {
                setValue('status', value)
              }}
              options={[{ value: '', label: 'All statuses' }, ...LEAD_STATUSES]}
            />
            <FilterSelect
              label="Source"
              value={values.source}
              onChange={(value) => {
                setValue('source', value)
              }}
              options={[{ value: '', label: 'All sources' }, ...LEAD_SOURCES]}
            />
            <FilterSelect
              label="Rating"
              value={values.rating}
              onChange={(value) => {
                setValue('rating', value)
              }}
              options={[{ value: '', label: 'Any rating' }, ...LEAD_RATINGS]}
            />
            <FilterSelect
              label="Owner"
              value={values.owner_user_id}
              onChange={(value) => {
                setValue('owner_user_id', value)
              }}
              options={[
                { value: '', label: 'All owners' },
                ...(members.data ?? []).map((m) => ({ value: m.user_id, label: fullName(m) })),
              ]}
            />
            <FilterSelect
              label="Sort"
              value={values.sort}
              onChange={(value) => {
                setValue('sort', value)
              }}
              options={SORTS}
            />
          </>
        }
      >
        {error !== null && <ErrorState error={error} onRetry={reload} />}
        {error === null && isLoading && !data && <LoadingBlock />}
        {error === null && data?.items.length === 0 && (
          <EmptyTable
            icon={Users}
            title={filtered ? 'No leads match these filters' : 'No leads yet'}
            description={
              filtered
                ? 'Try a different search or clear the filters.'
                : 'Capture your first lead. Leads become contacts when you convert them.'
            }
            action={!filtered && can('leads:create') && <ButtonLink to="/leads/new">Add a lead</ButtonLink>}
          />
        )}
        {error === null && data && data.items.length > 0 && (
          <div className={`overflow-x-auto ${isLoading ? 'opacity-60' : ''}`}>
            <table className="min-w-full divide-y divide-navy-700/70">
              <thead>
                <tr>
                  <Th>Name</Th>
                  <Th>Company</Th>
                  <Th>Status</Th>
                  <Th>Source</Th>
                  <Th>Rating</Th>
                  <Th>Owner</Th>
                  <Th>Created</Th>
                </tr>
              </thead>
              <tbody className="divide-y divide-navy-700/50">
                {data.items.map((lead) => (
                  <tr key={lead.id} className="hover:bg-navy-800/40">
                    <Td>
                      <Link to={`/leads/${lead.id}`} className="font-medium text-white hover:text-blue-300">
                        {fullName(lead)}
                      </Link>
                      {lead.email && <p className="text-xs text-slate-500">{lead.email}</p>}
                    </Td>
                    <Td>{lead.company_name ?? '—'}</Td>
                    <Td>
                      <Badge tone={STATUS_TONE[lead.status]}>{labelOf(LEAD_STATUSES, lead.status)}</Badge>
                    </Td>
                    <Td>{labelOf(LEAD_SOURCES, lead.source)}</Td>
                    <Td>{labelOf(LEAD_RATINGS, lead.rating)}</Td>
                    <Td>{memberName(members.data, lead.owner_user_id)}</Td>
                    <Td>{formatDate(lead.created_at)}</Td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {data && data.total > 0 && (
          <Pagination page={page} pageSize={PAGE_SIZE} total={data.total} onPageChange={setPage} />
        )}
      </TableCard>
    </>
  )
}

export function NewLeadPage() {
  const navigate = useNavigate()
  const { notify } = useToast()
  return (
    <>
      <PageHeader title="New lead" description="Capture a potential buyer." />
      <Panel title="Lead details">
        <LeadForm
          submitLabel="Create lead"
          cancelTo="/leads"
          onSubmit={async (input) => {
            const lead = await createLead(input)
            notify(`Lead "${fullName(lead)}" created.`)
            await navigate(`/leads/${lead.id}`)
          }}
        />
      </Panel>
    </>
  )
}

function useLead() {
  const leadId = useParams().leadId ?? ''
  const fetcher = useCallback((signal: AbortSignal) => getLead(leadId, signal), [leadId])
  return useApiQuery(fetcher)
}

export function EditLeadPage() {
  const navigate = useNavigate()
  const { notify } = useToast()
  const { data: lead, error, isLoading } = useLead()
  if (error !== null) return <ErrorState error={error} />
  if (isLoading || !lead) return <LoadingBlock />
  return (
    <>
      <PageHeader title={`Edit ${fullName(lead)}`} description="Update this lead." />
      <Panel title="Lead details">
        <LeadForm
          lead={lead}
          submitLabel="Save changes"
          cancelTo={`/leads/${lead.id}`}
          onSubmit={async (input) => {
            await updateLead(lead.id, input)
            notify('Lead updated.')
            await navigate(`/leads/${lead.id}`)
          }}
        />
      </Panel>
    </>
  )
}

export function LeadDetailPage() {
  const { can, user } = useAuth()
  const navigate = useNavigate()
  const { notify } = useToast()
  const members = useMembers()
  const { data: lead, error, isLoading, reload } = useLead()
  const [dialog, setDialog] = useState<'none' | 'delete' | 'convert'>('none')
  const [deleting, setDeleting] = useState(false)
  const closeDialog = useCallback(() => {
    setDialog('none')
  }, [])

  if (error !== null) return <ErrorState error={error} />
  if (isLoading || !lead) return <LoadingBlock />

  const editable = canEditLead(can, user?.id, lead)
  const convertible = editable && can('leads:convert') && lead.status !== 'converted' && lead.status !== 'disqualified'

  async function onDelete() {
    if (!lead) return
    setDeleting(true)
    try {
      await deleteLead(lead.id)
      notify('Lead deleted.')
      await navigate('/leads', { replace: true })
    } catch (caught) {
      notify(getErrorMessage(caught), 'error')
      setDeleting(false)
      setDialog('none')
    }
  }

  return (
    <>
      <PageHeader
        title={fullName(lead)}
        description={[lead.job_title, lead.company_name].filter(Boolean).join(' · ') || 'Lead'}
        actions={
          <div className="flex flex-wrap gap-2">
            {convertible && (
              <Button
                onClick={() => {
                  setDialog('convert')
                }}
              >
                <ArrowRightLeft aria-hidden="true" className="size-4" /> Convert
              </Button>
            )}
            {editable && (
              <ButtonLink to={`/leads/${lead.id}/edit`} variant="secondary">
                <Pencil aria-hidden="true" className="size-4" /> Edit
              </ButtonLink>
            )}
            {can('leads:delete') && (
              <Button
                variant="danger"
                onClick={() => {
                  setDialog('delete')
                }}
              >
                <Trash2 aria-hidden="true" className="size-4" /> Delete
              </Button>
            )}
          </div>
        }
      />
      <div className="grid gap-6 lg:grid-cols-3">
        <Panel title="Details" className="lg:col-span-2">
          <DetailList
            items={[
              {
                label: 'Status',
                value: <Badge tone={STATUS_TONE[lead.status]}>{labelOf(LEAD_STATUSES, lead.status)}</Badge>,
              },
              { label: 'Source', value: labelOf(LEAD_SOURCES, lead.source) },
              { label: 'Rating', value: labelOf(LEAD_RATINGS, lead.rating) },
              { label: 'Owner', value: memberName(members.data, lead.owner_user_id) },
              { label: 'Email', value: lead.email },
              { label: 'Phone', value: lead.phone },
              { label: 'Created', value: formatDateTime(lead.created_at) },
              { label: 'Last updated', value: formatDateTime(lead.updated_at) },
            ]}
          />
          {lead.notes && (
            <div className="mt-6">
              <h3 className="text-xs font-medium tracking-wide text-slate-500 uppercase">Notes</h3>
              <p className="mt-1 text-sm leading-relaxed whitespace-pre-wrap text-slate-300">{lead.notes}</p>
            </div>
          )}
        </Panel>
        <Panel title="Conversion">
          {lead.status === 'converted' ? (
            <div className="space-y-2 text-sm text-slate-300">
              <p>Converted on {formatDateTime(lead.converted_at)}.</p>
              {lead.contact_id ? (
                <Link to={`/leads/contacts/${lead.contact_id}`} className="block text-blue-400 hover:text-blue-300">
                  View contact
                </Link>
              ) : (
                <p className="text-slate-500">The contact has since been deleted.</p>
              )}
              {lead.company_id && (
                <Link to={`/companies/${lead.company_id}`} className="block text-blue-400 hover:text-blue-300">
                  View company
                </Link>
              )}
            </div>
          ) : (
            <p className="text-sm text-slate-400">
              {lead.status === 'disqualified'
                ? 'Disqualified leads cannot be converted. Change the status first.'
                : 'When this lead is ready, convert it into a contact (and optionally a company).'}
            </p>
          )}
        </Panel>
      </div>
      <div className="mt-6">
        <Panel title="Activity">
          <ActivityTimeline links={{ lead_id: lead.id }} />
        </Panel>
      </div>
      <ConfirmDialog
        open={dialog === 'delete'}
        title={`Delete ${fullName(lead)}?`}
        confirmLabel="Delete lead"
        busy={deleting}
        onConfirm={() => void onDelete()}
        onCancel={closeDialog}
      >
        This permanently deletes the lead. A contact created from it is kept.
      </ConfirmDialog>
      {dialog === 'convert' && (
        <ConvertLeadDialog
          lead={lead}
          onClose={closeDialog}
          onConverted={(result) => {
            setDialog('none')
            notify(
              result.created_contact
                ? `Lead converted. Contact "${fullName(result.contact)}" created.`
                : 'Lead converted and linked to the existing contact.',
            )
            reload()
          }}
        />
      )}
    </>
  )
}
