import { Pencil, Plus, Trash2, UserRound } from 'lucide-react'
import { useCallback, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { PageHeader } from '../../components/PageHeader'
import { LeadsContactsTabs } from '../../components/crm/LeadsContactsTabs'
import { DetailList, EmptyTable, ErrorState, TableCard, Td, Th } from '../../components/crm/ListStates'
import { SearchInput } from '../../components/crm/SearchInput'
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
import { useCompanyOptions } from '../../hooks/useCompanyOptions'
import { useListParams } from '../../hooks/useListParams'
import { useMembers } from '../../hooks/useMembers'
import { CONTACT_STAGES, formatDateTime, fullName, labelOf, memberName } from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import {
  createContact,
  deleteContact,
  getCompany,
  getContact,
  listContacts,
  updateContact,
} from '../../services/crmService'
import type { Contact, ContactLifecycleStage } from '../../types/api'
import { ContactForm } from './ContactForm'

const PAGE_SIZE = 25
const FILTERS = ['q', 'company_id', 'owner_user_id', 'lifecycle_stage'] as const

/** A member edits contacts they own or created; managers and above edit all. */
function canEdit(can: (p: string) => boolean, userId: string | undefined, contact: Contact): boolean {
  if (can('contacts:update_any')) return true
  return (
    can('contacts:update_own') &&
    userId !== undefined &&
    (contact.owner_user_id === userId || contact.created_by_user_id === userId)
  )
}

export function ContactsPage() {
  const { can } = useAuth()
  const members = useMembers()
  const companies = useCompanyOptions()
  const { values, page, setValue, setPage, queryString } = useListParams(FILTERS)

  const fetcher = useCallback(
    (signal: AbortSignal) => {
      const params = new URLSearchParams(queryString)
      return listContacts(
        {
          page: Number(params.get('page') ?? '1') || 1,
          page_size: PAGE_SIZE,
          q: params.get('q') ?? '',
          company_id: params.get('company_id') ?? '',
          owner_user_id: params.get('owner_user_id') ?? '',
          lifecycle_stage: (params.get('lifecycle_stage') ?? '') as ContactLifecycleStage | '',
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
  const filtered = Boolean(values.q || values.company_id || values.owner_user_id || values.lifecycle_stage)
  const companyName = (id: string | null) =>
    companies.companies.find((company) => company.id === id)?.name ?? (id ? 'Company' : '—')

  return (
    <>
      <PageHeader
        title="Leads & Contacts"
        description="People you have a relationship with."
        actions={
          can('contacts:create') && (
            <ButtonLink to="/leads/contacts/new">
              <Plus aria-hidden="true" className="size-4" /> New contact
            </ButtonLink>
          )
        }
      />
      <LeadsContactsTabs />
      <TableCard
        toolbar={
          <>
            <SearchInput label="Search name or email" value={values.q} onSearch={onSearch} />
            <FilterSelect
              label="Company"
              value={values.company_id}
              onChange={(value) => {
                setValue('company_id', value)
              }}
              options={[{ value: '', label: 'All companies' }, ...companies.options.slice(1)]}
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
              label="Lifecycle stage"
              value={values.lifecycle_stage}
              onChange={(value) => {
                setValue('lifecycle_stage', value)
              }}
              options={[{ value: '', label: 'All stages' }, ...CONTACT_STAGES]}
            />
          </>
        }
      >
        {error !== null && <ErrorState error={error} onRetry={reload} />}
        {error === null && isLoading && !data && <LoadingBlock />}
        {error === null && data?.items.length === 0 && (
          <EmptyTable
            icon={UserRound}
            title={filtered ? 'No contacts match these filters' : 'No contacts yet'}
            description={
              filtered ? 'Try a different search or clear the filters.' : 'Add a contact, or convert a qualified lead.'
            }
          />
        )}
        {error === null && data && data.items.length > 0 && (
          <div className={`overflow-x-auto ${isLoading ? 'opacity-60' : ''}`}>
            <table className="min-w-full divide-y divide-navy-700/70">
              <thead>
                <tr>
                  <Th>Name</Th>
                  <Th>Email</Th>
                  <Th>Company</Th>
                  <Th>Job title</Th>
                  <Th>Owner</Th>
                  <Th>Stage</Th>
                </tr>
              </thead>
              <tbody className="divide-y divide-navy-700/50">
                {data.items.map((contact) => (
                  <tr key={contact.id} className="hover:bg-navy-800/40">
                    <Td>
                      <Link to={`/leads/contacts/${contact.id}`} className="font-medium text-white hover:text-blue-300">
                        {fullName(contact)}
                      </Link>
                    </Td>
                    <Td>{contact.email ?? '—'}</Td>
                    <Td>{companyName(contact.company_id)}</Td>
                    <Td>{contact.job_title ?? '—'}</Td>
                    <Td>{memberName(members.data, contact.owner_user_id)}</Td>
                    <Td>{labelOf(CONTACT_STAGES, contact.lifecycle_stage)}</Td>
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

export function NewContactPage() {
  const navigate = useNavigate()
  const { notify } = useToast()
  return (
    <>
      <PageHeader title="New contact" description="Add a person your team works with." />
      <Panel title="Contact details">
        <ContactForm
          submitLabel="Create contact"
          cancelTo="/leads/contacts"
          onSubmit={async (input) => {
            const contact = await createContact(input)
            notify(`Contact "${fullName(contact)}" created.`)
            await navigate(`/leads/contacts/${contact.id}`)
          }}
        />
      </Panel>
    </>
  )
}

function useContact() {
  const contactId = useParams().contactId ?? ''
  const fetcher = useCallback((signal: AbortSignal) => getContact(contactId, signal), [contactId])
  return useApiQuery(fetcher)
}

export function EditContactPage() {
  const navigate = useNavigate()
  const { notify } = useToast()
  const { data: contact, error, isLoading } = useContact()
  if (error !== null) return <ErrorState error={error} />
  if (isLoading || !contact) return <LoadingBlock />
  return (
    <>
      <PageHeader title={`Edit ${fullName(contact)}`} description="Update this contact." />
      <Panel title="Contact details">
        <ContactForm
          contact={contact}
          submitLabel="Save changes"
          cancelTo={`/leads/contacts/${contact.id}`}
          onSubmit={async (input) => {
            await updateContact(contact.id, input)
            notify('Contact updated.')
            await navigate(`/leads/contacts/${contact.id}`)
          }}
        />
      </Panel>
    </>
  )
}

export function ContactDetailPage() {
  const { can, user } = useAuth()
  const navigate = useNavigate()
  const { notify } = useToast()
  const members = useMembers()
  const { data: contact, error, isLoading } = useContact()
  const companyId = contact?.company_id ?? null
  const fetchCompany = useCallback(
    (signal: AbortSignal) => (companyId ? getCompany(companyId, signal) : Promise.resolve(null)),
    [companyId],
  )
  const company = useApiQuery(fetchCompany)
  const [confirming, setConfirming] = useState(false)
  const [deleting, setDeleting] = useState(false)
  const onCancel = useCallback(() => {
    setConfirming(false)
  }, [])

  if (error !== null) return <ErrorState error={error} />
  if (isLoading || !contact) return <LoadingBlock />

  async function onDelete() {
    if (!contact) return
    setDeleting(true)
    try {
      await deleteContact(contact.id)
      notify('Contact deleted.')
      await navigate('/leads/contacts', { replace: true })
    } catch (caught) {
      notify(getErrorMessage(caught), 'error')
      setDeleting(false)
      setConfirming(false)
    }
  }

  return (
    <>
      <PageHeader
        title={fullName(contact)}
        description={contact.job_title ?? 'Contact'}
        actions={
          <div className="flex gap-2">
            {canEdit(can, user?.id, contact) && (
              <ButtonLink to={`/leads/contacts/${contact.id}/edit`} variant="secondary">
                <Pencil aria-hidden="true" className="size-4" /> Edit
              </ButtonLink>
            )}
            {can('contacts:delete') && (
              <Button
                variant="danger"
                onClick={() => {
                  setConfirming(true)
                }}
              >
                <Trash2 aria-hidden="true" className="size-4" /> Delete
              </Button>
            )}
          </div>
        }
      />
      <Panel title="Details">
        <DetailList
          items={[
            { label: 'Email', value: contact.email },
            { label: 'Phone', value: contact.phone },
            {
              label: 'Company',
              value: company.data ? (
                <Link to={`/companies/${company.data.id}`} className="text-blue-400 hover:text-blue-300">
                  {company.data.name}
                </Link>
              ) : companyId ? (
                '…'
              ) : null,
            },
            { label: 'Department', value: contact.department },
            { label: 'Owner', value: memberName(members.data, contact.owner_user_id) },
            { label: 'Lifecycle stage', value: labelOf(CONTACT_STAGES, contact.lifecycle_stage) },
            {
              label: 'LinkedIn',
              value: contact.linkedin_url && (
                <a href={contact.linkedin_url} target="_blank" rel="noreferrer noopener" className="text-blue-400 hover:text-blue-300">
                  Profile
                </a>
              ),
            },
            { label: 'Last updated', value: formatDateTime(contact.updated_at) },
          ]}
        />
      </Panel>
      <div className="mt-6">
        <Panel title="Activity">
          <ActivityTimeline links={{ contact_id: contact.id }} />
        </Panel>
      </div>
      <ConfirmDialog
        open={confirming}
        title={`Delete ${fullName(contact)}?`}
        confirmLabel="Delete contact"
        busy={deleting}
        onConfirm={() => void onDelete()}
        onCancel={onCancel}
      >
        This permanently deletes the contact. Leads converted into this contact are kept.
      </ConfirmDialog>
    </>
  )
}
