import { useCallback } from 'react'

import { listMembers } from '../services/organizationService'
import type { Member } from '../types/api'
import { useApiQuery, type ApiQuery } from './useApiQuery'
import { useAuth } from './useAuth'

/** Members of the selected organization (used for owner pickers and names). */
export function useMembers(): ApiQuery<Member[]> {
  const { activeOrganization } = useAuth()
  const organizationId = activeOrganization?.organization_id
  const fetcher = useCallback(
    (signal: AbortSignal) =>
      organizationId ? listMembers(organizationId, signal) : Promise.resolve([]),
    [organizationId],
  )
  return useApiQuery(fetcher)
}
