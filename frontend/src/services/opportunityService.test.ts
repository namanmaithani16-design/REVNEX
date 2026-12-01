import { AxiosHeaders, type AxiosResponse } from 'axios'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { apiClient } from './apiClient'
import { listOpportunities } from './opportunityService'

function ok<T>(data: T): AxiosResponse<T> {
  return { data, status: 200, statusText: '', headers: {}, config: { headers: new AxiosHeaders() } }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('listOpportunities', () => {
  it('lists the organization’s open deals by stored priority', async () => {
    const body = { items: [], total: 0, page: 1, page_size: 8 }
    const get = vi.spyOn(apiClient, 'get').mockResolvedValueOnce(ok(body))
    const controller = new AbortController()

    const result = await listOpportunities({ sort: 'priority', status: 'open', page_size: 8 }, controller.signal)

    expect(result).toBe(body)
    expect(get).toHaveBeenCalledWith('/opportunities', {
      signal: controller.signal,
      params: { sort: 'priority', status: 'open', page_size: 8 },
    })
  })

  it('does not send empty values', async () => {
    const get = vi.spyOn(apiClient, 'get').mockResolvedValueOnce(ok({ items: [], total: 0, page: 1, page_size: 25 }))
    await listOpportunities({ owner_user_id: '', sort: 'priority' })
    expect(get).toHaveBeenCalledWith('/opportunities', { params: { sort: 'priority' } })
  })
})
