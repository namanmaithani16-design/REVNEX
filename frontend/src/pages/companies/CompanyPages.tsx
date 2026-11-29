import { Pencil, Trash2 } from 'lucide-react'
import { useCallback, useState } from 'react'
import { Link, useNavigate, useParams } from 'react-router'

import { PageHeader } from '../../components/PageHeader'
import { DetailList, ErrorState } from '../../components/crm/ListStates'
import { Badge } from '../../components/ui/Badge'
import { Button, ButtonLink } from '../../components/ui/Button'
import { ActivityTimeline } from '../../components/activities/ActivityTimeline'
import { EngagementPanel } from '../../components/engagement/EngagementPanel'
import { RevenuePanel } from '../../components/revenue/RevenuePanel'
import { BuyingSignalsPanel } from '../../components/signals/BuyingSignalsPanel'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { Panel } from '../../components/ui/Panel'
import { LoadingBlock } from '../../components/ui/Spinner'
import { useToast } from '../../app/toastContext'
import { useApiQuery } from '../../hooks/useApiQuery'
import { useAuth } from '../../hooks/useAuth'
import {
  COMPANY_STAGES,
  formatDateTime,
  formatMoney,
  fullName,
  labelOf,
  LEAD_STATUSES,
  STAGE_TONE,
  STATUS_TONE,
} from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import {
  createCompany,
  deleteCompany,
  getCompany,
  listContacts,
  listLeads,
  updateCompany,
} from '../../services/crmService'
import { CompanyForm } from './CompanyForm'

function useCompanyId(): string {
  return useParams().companyId ?? ''
}

export function NewCompanyPage() {
  const navigate = useNavigate()
  const { notify } = useToast()
  return (
    <>
      <PageHeader title="New company" description="Add an account your organization sells to." />
      <Panel title="Company details">
        <CompanyForm
          submitLabel="Create company"
          cancelTo="/companies"
          onSubmit={async (input) => {
            const company = await createCompany(input)
            notify(`Company "${company.name}" created.`)
            await navigate(`/companies/${company.id}`)
          }}
        />
      </Panel>
    </>
  )
}

export function EditCompanyPage() {
  const companyId = useCompanyId()
  const navigate = useNavigate()
  const { notify } = useToast()
  const fetcher = useCallback((signal: AbortSignal) => getCompany(companyId, signal), [companyId])
  const { data: company, error, isLoading } = useApiQuery(fetcher)

  if (error !== null) return <ErrorState error={error} />
  if (isLoading || !company) return <LoadingBlock />
  return (
    <>
      <PageHeader title={`Edit ${company.name}`} description="Update this company's details." />
      <Panel title="Company details">
        <CompanyForm
          company={company}
          submitLabel="Save changes"
          cancelTo={`/companies/${company.id}`}
          onSubmit={async (input) => {
            await updateCompany(company.id, input)
            notify('Company updated.')
            await navigate(`/companies/${company.id}`)
          }}
        />
      </Panel>
    </>
  )
}

export function CompanyDetailPage() {
  const companyId = useCompanyId()
  const { can } = useAuth()
  const navigate = useNavigate()
  const { notify } = useToast()
  const [confirming, setConfirming] = useState(false)
  const [deleting, setDeleting] = useState(false)
  // Bumped after any activity change so the engagement score reloads.
  const [activityVersion, setActivityVersion] = useState(0)
  const onActivitiesChanged = useCallback(() => {
    setActivityVersion((version) => version + 1)
  }, [])

  const fetchCompany = useCallback((signal: AbortSignal) => getCompany(companyId, signal), [companyId])
  const fetchRelated = useCallback(
    async (signal: AbortSignal) => {
      const [contacts, leads] = await Promise.all([
        listContacts({ company_id: companyId, page_size: 10 }, signal),
        listLeads({ company_id: companyId, page_size: 10 }, signal),
      ])
      return { contacts, leads }
    },
    [companyId],
  )
  const { data: company, error, isLoading } = useApiQuery(fetchCompany)
  const related = useApiQuery(fetchRelated)

  const onCancelDelete = useCallback(() => {
    setConfirming(false)
  }, [])

  if (error !== null) return <ErrorState error={error} />
  if (isLoading || !company) return <LoadingBlock />

  async function onDelete() {
    if (!company) return
    setDeleting(true)
    try {
      await deleteCompany(company.id)
      notify(`Company "${company.name}" deleted.`)
      await navigate('/companies', { replace: true })
    } catch (caught) {
      notify(getErrorMessage(caught), 'error')
      setDeleting(false)
      setConfirming(false)
    }
  }

  return (
    <>
      <PageHeader
        title={company.name}
        description={company.domain ?? 'No domain'}
        actions={
          <div className="flex gap-2">
            {can('companies:update') && (
              <ButtonLink to={`/companies/${company.id}/edit`} variant="secondary">
                <Pencil aria-hidden="true" className="size-4" /> Edit
              </ButtonLink>
            )}
            {can('companies:delete') && (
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
      <div className="grid gap-6 lg:grid-cols-3">
        <Panel title="Details" className="lg:col-span-2">
          <DetailList
            items={[
              {
                label: 'Lifecycle stage',
                value: (
                  <Badge tone={STAGE_TONE[company.lifecycle_stage]}>
                    {labelOf(COMPANY_STAGES, company.lifecycle_stage)}
                  </Badge>
                ),
              },
              { label: 'Industry', value: company.industry },
              {
                label: 'Website',
                value: company.website && (
                  <a href={company.website} target="_blank" rel="noreferrer noopener" className="text-blue-400 hover:text-blue-300">
                    {company.website}
                  </a>
                ),
              },
              { label: 'Employees', value: company.employee_count?.toLocaleString('en-US') },
              {
                label: 'Annual revenue',
                value: company.annual_revenue && formatMoney(company.annual_revenue, company.annual_revenue_currency),
              },
              {
                label: 'Location',
                value: [company.city, company.state, company.country].filter(Boolean).join(', ') || null,
              },
              {
                label: 'LinkedIn',
                value: company.linkedin_url && (
                  <a href={company.linkedin_url} target="_blank" rel="noreferrer noopener" className="text-blue-400 hover:text-blue-300">
                    Profile
                  </a>
                ),
              },
              { label: 'Last updated', value: formatDateTime(company.updated_at) },
            ]}
          />
          {company.description && (
            <p className="mt-6 text-sm leading-relaxed whitespace-pre-wrap text-slate-300">{company.description}</p>
          )}
        </Panel>
        <Panel title="People and leads">
          {related.error !== null && <ErrorState error={related.error} />}
          {related.data && (
            <div className="space-y-5 text-sm">
              <div>
                <h3 className="mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">
                  Contacts ({related.data.contacts.total})
                </h3>
                {related.data.contacts.items.length === 0 ? (
                  <p className="text-slate-500">No contacts linked.</p>
                ) : (
                  <ul className="space-y-1">
                    {related.data.contacts.items.map((contact) => (
                      <li key={contact.id}>
                        <Link to={`/leads/contacts/${contact.id}`} className="text-slate-200 hover:text-blue-300">
                          {fullName(contact)}
                        </Link>
                        {contact.job_title && <span className="text-slate-500"> · {contact.job_title}</span>}
                      </li>
                    ))}
                  </ul>
                )}
              </div>
              <div>
                <h3 className="mb-2 text-xs font-semibold tracking-wide text-slate-500 uppercase">
                  Leads ({related.data.leads.total})
                </h3>
                {related.data.leads.items.length === 0 ? (
                  <p className="text-slate-500">No leads linked.</p>
                ) : (
                  <ul className="space-y-1">
                    {related.data.leads.items.map((lead) => (
                      <li key={lead.id} className="flex items-center justify-between gap-2">
                        <Link to={`/leads/${lead.id}`} className="text-slate-200 hover:text-blue-300">
                          {fullName(lead)}
                        </Link>
                        <Badge tone={STATUS_TONE[lead.status]}>{labelOf(LEAD_STATUSES, lead.status)}</Badge>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            </div>
          )}
          {!related.data && related.error === null && <LoadingBlock />}
        </Panel>
      </div>
      <div className="mt-6 grid gap-6 lg:grid-cols-3">
        <Panel title="Activity" className="lg:col-span-2">
          <ActivityTimeline links={{ company_id: company.id }} onChanged={onActivitiesChanged} />
        </Panel>
        <Panel title="Engagement">
          <EngagementPanel companyId={company.id} refreshKey={activityVersion} />
        </Panel>
      </div>
      {can('signals:read') && (
        <div className="mt-6">
          <Panel title="Buying signals">
            <BuyingSignalsPanel companyId={company.id} accountOwnerId={company.owner_user_id} />
          </Panel>
        </div>
      )}
      {can('opportunities:read') && (
        <div className="mt-6">
          <Panel title="Revenue">
            <RevenuePanel companyId={company.id} />
          </Panel>
        </div>
      )}
      <ConfirmDialog
        open={confirming}
        title={`Delete ${company.name}?`}
        confirmLabel="Delete company"
        busy={deleting}
        onConfirm={() => void onDelete()}
        onCancel={onCancelDelete}
      >
        This permanently deletes the company. Its contacts and leads are kept but will no longer be
        linked to it. Its buying signals and their history are permanently deleted.
      </ConfirmDialog>
    </>
  )
}
