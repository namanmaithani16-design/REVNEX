import { AxiosHeaders, type AxiosResponse } from 'axios'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { apiClient } from './apiClient'
import { getCompanyPriority, getOpportunityPriority } from './intelligenceService'

function ok<T>(data: T): AxiosResponse<T> {
  return { data, status: 200, statusText: '', headers: {}, config: { headers: new AxiosHeaders() } }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('intelligenceService', () => {
  it('reads the live company priority, id encoded, abort signal passed through', async () => {
    const body = { company_id: 'c 1', tier: 'P1' }
    const get = vi.spyOn(apiClient, 'get').mockResolvedValueOnce(ok(body))
    const controller = new AbortController()

    const result = await getCompanyPriority('c 1', controller.signal)

    expect(result).toBe(body)
    expect(get).toHaveBeenCalledWith('/intelligence/companies/c%201', { signal: controller.signal })
  })

  it('reads the live opportunity priority', async () => {
    const get = vi.spyOn(apiClient, 'get').mockResolvedValueOnce(ok({ opportunity_id: 'o/1' }))

    await getOpportunityPriority('o/1')

    expect(get).toHaveBeenCalledWith('/intelligence/opportunities/o%2F1', {})
  })

  it('propagates API errors (403 / 409) to the caller', async () => {
    vi.spyOn(apiClient, 'get').mockRejectedValueOnce(new Error('409'))
    await expect(getOpportunityPriority('o1')).rejects.toThrow('409')
  })
})
