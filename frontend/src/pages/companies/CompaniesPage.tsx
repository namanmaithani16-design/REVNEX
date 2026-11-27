import { Building2, Plus } from 'lucide-react'
import { useCallback } from 'react'
import { Link } from 'react-router'

import { PageHeader } from '../../components/PageHeader'
import { EmptyTable, ErrorState, TableCard, Td, Th } from '../../components/crm/ListStates'
import { SearchInput } from '../../components/crm/SearchInput'
import { Badge } from '../../components/ui/Badge'
import { ButtonLink } from '../../components/ui/Button'
import { FilterSelect } from '../../components/ui/Field'
import { Pagination } from '../../components/ui/Pagination'
import { LoadingBlock } from '../../components/ui/Spinner'
import { useApiQuery } from '../../hooks/useApiQuery'
import { useAuth } from '../../hooks/useAuth'
import { useListParams } from '../../hooks/useListParams'
import { COMPANY_STAGES, formatDate, labelOf, STAGE_TONE } from '../../lib/labels'
import { listCompanies } from '../../services/crmService'
import type { CompanyLifecycleStage } from '../../types/api'

const PAGE_SIZE = 25
const FILTERS = ['q', 'lifecycle_stage', 'industry', 'country', 'sort'] as const
const SORTS = [
  { value: '', label: 'Name (A–Z)' },
  { value: '-name', label: 'Name (Z–A)' },
  { value: '-created_at', label: 'Newest first' },
  { value: '-updated_at', label: 'Recently updated' },
]

export function CompaniesPage() {
  const { can } = useAuth()
  const { values, page, setValue, setPage, queryString } = useListParams(FILTERS)

  // The query string holds every filter, so the fetcher changes when any does.
  const fetcher = useCallback(
    (signal: AbortSignal) => {
      const params = new URLSearchParams(queryString)
      const country = params.get('country') ?? ''
      return listCompanies(
        {
          page: Number(params.get('page') ?? '1') || 1,
          page_size: PAGE_SIZE,
          q: params.get('q') ?? '',
          lifecycle_stage: (params.get('lifecycle_stage') ?? '') as CompanyLifecycleStage | '',
          industry: params.get('industry') ?? '',
          country: country.length === 2 ? country : '',
          sort: params.get('sort') ?? 'name',
        },
        signal,
      )
    },
    [queryString],
  )
  const { data, error, isLoading, reload } = useApiQuery(fetcher)
  const filtered = Boolean(values.q || values.lifecycle_stage || values.industry || values.country)
  const onSearch = useCallback((value: string) => {
    setValue('q', value)
  }, [setValue])

  return (
    <>
      <PageHeader
        title="Companies"
        description="Accounts your organization sells to."
        actions={
          can('companies:create') && (
            <ButtonLink to="/companies/new">
              <Plus aria-hidden="true" className="size-4" /> New company
            </ButtonLink>
          )
        }
      />
      <TableCard
        toolbar={
          <>
            <SearchInput label="Search name or domain" value={values.q} onSearch={onSearch} />
            <FilterSelect
              label="Lifecycle stage"
              value={values.lifecycle_stage}
              onChange={(value) => {
                setValue('lifecycle_stage', value)
              }}
              options={[{ value: '', label: 'All stages' }, ...COMPANY_STAGES]}
            />
            <input
              aria-label="Filter by industry"
              placeholder="Industry"
              defaultValue={values.industry}
              onBlur={(event) => {
                setValue('industry', event.target.value.trim())
              }}
              className="w-36 rounded-lg border border-navy-600 bg-navy-950/60 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-500 focus:border-blue-400 focus:outline-none"
            />
            <input
              aria-label="Filter by country code"
              placeholder="Country"
              maxLength={2}
              defaultValue={values.country}
              onBlur={(event) => {
                setValue('country', event.target.value.trim().toUpperCase())
              }}
              className="w-24 rounded-lg border border-navy-600 bg-navy-950/60 px-3 py-2 text-sm text-slate-100 uppercase placeholder:normal-case placeholder:text-slate-500 focus:border-blue-400 focus:outline-none"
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
            icon={Building2}
            title={filtered ? 'No companies match these filters' : 'No companies yet'}
            description={
              filtered
                ? 'Try a different search or clear the filters.'
                : 'Add the first account your team is selling to.'
            }
            action={
              !filtered &&
              can('companies:create') && <ButtonLink to="/companies/new">Add a company</ButtonLink>
            }
          />
        )}
        {error === null && data && data.items.length > 0 && (
          <div className={`overflow-x-auto ${isLoading ? 'opacity-60' : ''}`}>
            <table className="min-w-full divide-y divide-navy-700/70">
              <thead>
                <tr>
                  <Th>Name</Th>
                  <Th>Domain</Th>
                  <Th>Industry</Th>
                  <Th>Country</Th>
                  <Th>Stage</Th>
                  <Th>Updated</Th>
                </tr>
              </thead>
              <tbody className="divide-y divide-navy-700/50">
                {data.items.map((company) => (
                  <tr key={company.id} className="hover:bg-navy-800/40">
                    <Td>
                      <Link
                        to={`/companies/${company.id}`}
                        className="font-medium text-white hover:text-blue-300"
                      >
                        {company.name}
                      </Link>
                    </Td>
                    <Td>{company.domain ?? '—'}</Td>
                    <Td>{company.industry ?? '—'}</Td>
                    <Td>{company.country ?? '—'}</Td>
                    <Td>
                      <Badge tone={STAGE_TONE[company.lifecycle_stage]}>
                        {labelOf(COMPANY_STAGES, company.lifecycle_stage)}
                      </Badge>
                    </Td>
                    <Td>{formatDate(company.updated_at)}</Td>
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
