import { useCallback } from 'react'

import { listCompanies } from '../services/crmService'
import { useApiQuery } from './useApiQuery'

export const COMPANY_PICKER_LIMIT = 100

/** Companies for a <select> (the first 100 by name; a searchable picker comes later). */
export function useCompanyOptions() {
  const fetcher = useCallback(
    (signal: AbortSignal) =>
      listCompanies({ page_size: COMPANY_PICKER_LIMIT, sort: 'name' }, signal),
    [],
  )
  const { data } = useApiQuery(fetcher)
  return {
    options: [
      { value: '', label: 'No company' },
      ...(data?.items ?? []).map((company) => ({ value: company.id, label: company.name })),
    ],
    truncated: (data?.total ?? 0) > COMPANY_PICKER_LIMIT,
    companies: data?.items ?? [],
  }
}
