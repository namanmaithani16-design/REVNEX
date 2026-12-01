import { AxiosHeaders, type AxiosResponse } from 'axios'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { apiClient } from './apiClient'
import { getRevenueByStage } from './revenueService'

function ok<T>(data: T): AxiosResponse<T> {
  return { data, status: 200, statusText: '', headers: {}, config: { headers: new AxiosHeaders() } }
}

afterEach(() => {
  vi.restoreAllMocks()
})

describe('getRevenueByStage', () => {
  it('asks for ONE currency and passes the abort signal', async () => {
    const body = { items: [], truncated: false, totals_note: 'n' }
    const get = vi.spyOn(apiClient, 'get').mockResolvedValueOnce(ok(body))
    const controller = new AbortController()

    const result = await getRevenueByStage('EUR', controller.signal)

    expect(result).toBe(body)
    expect(get).toHaveBeenCalledWith('/revenue/by-stage', { signal: controller.signal, params: { currency: 'EUR' } })
  })

  it('propagates API errors', async () => {
    vi.spyOn(apiClient, 'get').mockRejectedValueOnce(new Error('403'))
    await expect(getRevenueByStage('USD')).rejects.toThrow('403')
  })
})
