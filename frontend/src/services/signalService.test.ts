import { AxiosError, AxiosHeaders, type AxiosResponse } from 'axios'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { apiClient } from './apiClient'
import { listSignals } from './signalService'

function ok<T>(data: T): AxiosResponse<T> {
  return { data, status: 200, statusText: '', headers: {}, config: { headers: new AxiosHeaders() } }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('listSignals', () => {
  it('lists the organization’s signals with exactly the given filters', async () => {
    const body = { items: [], total: 0, page: 1, page_size: 10 }
    const get = vi.spyOn(apiClient, 'get').mockResolvedValueOnce(ok(body))
    const controller = new AbortController()

    const result = await listSignals(
      { status: 'expired', signal_type: 'funding', severity: 'high', source: 'manual', page: 2, page_size: 10 },
      controller.signal,
    )

    expect(result).toBe(body)
    expect(get).toHaveBeenCalledWith('/signals', {
      signal: controller.signal,
      params: { status: 'expired', signal_type: 'funding', severity: 'high', source: 'manual', page: 2, page_size: 10 },
    })
  })

  it('does not send empty or missing values', async () => {
    const get = vi.spyOn(apiClient, 'get').mockResolvedValueOnce(ok({ items: [], total: 0, page: 1, page_size: 10 }))
    await listSignals({ status: 'active', signal_type: '', page_size: 10 })
    expect(get).toHaveBeenCalledWith('/signals', { params: { status: 'active', page_size: 10 } })
  })

  it('passes API errors through unchanged', async () => {
    const error = new AxiosError('bad', 'ERR_BAD_REQUEST')
    vi.spyOn(apiClient, 'get').mockRejectedValueOnce(error)
    await expect(listSignals({})).rejects.toBe(error)
  })
})
