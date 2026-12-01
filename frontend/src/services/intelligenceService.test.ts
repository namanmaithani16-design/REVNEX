import { AxiosError, AxiosHeaders, type AxiosResponse, type InternalAxiosRequestConfig } from 'axios'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { apiClient, getApiError, getErrorMessage, getErrorStatus } from './apiClient'
import type { NextAction, NextActionsPage } from '../types/api'
import { getCompanyPriority, getNextActions, getOpportunityPriority, nextActionsQuery } from './intelligenceService'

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

// --- next actions (Sprint 5.2) ------------------------------------------------------------

const ACTION: NextAction = {
  id: 'update_close_date:opportunity:3bdda8cc-7619-4df7-ab60-a7aa517fea1c',
  code: 'update_close_date',
  category: 'deal_hygiene',
  entity_type: 'opportunity',
  entity_id: '3bdda8cc-7619-4df7-ab60-a7aa517fea1c',
  company_id: 'b3d3396b-2378-4656-97ba-1ac6eba9fd3b',
  company_name: 'Acme',
  opportunity_name: 'Renewal',
  text: 'Update the expected close date of Renewal',
  reason: 'The close date (2026-11-21) passed 10 days ago while the deal is still open',
  evidence: [
    { type: 'opportunity', id: '3bdda8cc-7619-4df7-ab60-a7aa517fea1c', field: 'expected_close_date', value: '2026-11-21' },
  ],
  suggestion_only: true,
  source: {
    type: 'company',
    tier: 'P1',
    urgency: 'now',
    freshness: 'dirty',
    refresh_failing: false,
    evaluated_at: '2026-12-01T01:24:00Z',
    valid_until: '2026-12-02T00:00:00Z',
  },
}

function page(overrides: Partial<NextActionsPage> = {}): NextActionsPage {
  return { items: [ACTION], total: 1, page: 1, page_size: 25, not_computed: 0, ...overrides }
}

function sentQuery(get: { mock: { calls: unknown[][] } }): string {
  const [url, config] = get.mock.calls[0] as [string, { params: URLSearchParams }]
  expect(url).toBe('/intelligence/actions')
  return config.params.toString()
}

function apiError(status: number, body: unknown): AxiosError {
  const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig
  return new AxiosError('failed', 'ERR_BAD_REQUEST', config, undefined, {
    data: body,
    status,
    statusText: '',
    headers: {},
    config,
  })
}

describe('getNextActions', () => {
  it('returns the page as the API sent it (no client-side changes)', async () => {
    const body = page()
    vi.spyOn(apiClient, 'get').mockResolvedValueOnce(ok(body))
    const result = await getNextActions()
    expect(result).toBe(body)
    expect(result.items[0]?.source.freshness).toBe('dirty')
    expect(result.items[0]?.evidence[0]?.field).toBe('expected_close_date')
  })

  it('sends no parameters by default and handles an empty result', async () => {
    const get = vi.spyOn(apiClient, 'get').mockResolvedValueOnce(ok(page({ items: [], total: 0, not_computed: 3 })))
    const result = await getNextActions()
    expect(sentQuery(get)).toBe('')
    expect(result.items).toEqual([])
    expect(result.not_computed).toBe(3)
  })

  it('sends pagination, the owner filter and the abort signal', async () => {
    const get = vi.spyOn(apiClient, 'get').mockResolvedValueOnce(ok(page({ page: 2, page_size: 5 })))
    const controller = new AbortController()
    await getNextActions({ page: 2, page_size: 5, owner_user_id: 'user-1' }, controller.signal)
    expect(sentQuery(get)).toBe('page=2&page_size=5&owner_user_id=user-1')
    expect(get.mock.calls[0]?.[1]).toMatchObject({ signal: controller.signal })
  })

  it('sends several action codes as repeated code= parameters and skips empty values', async () => {
    const get = vi.spyOn(apiClient, 'get').mockResolvedValueOnce(ok(page()))
    await getNextActions({ code: ['update_close_date', '', 'link_company'], owner_user_id: '' })
    expect(sentQuery(get)).toBe('code=update_close_date&code=link_company')
  })

  it('is serialized by axios exactly as the API expects (code=…&code=…, never code[]=…)', () => {
    const uri = apiClient.getUri({
      url: '/intelligence/actions',
      params: nextActionsQuery({ page: 1, code: ['update_close_date', 'link_company'] }),
    })
    expect(uri).toContain('/intelligence/actions?page=1&code=update_close_date&code=link_company')
    expect(uri).not.toContain('code%5B%5D')
  })

  it('propagates a 422 for an unsupported action code with the API error envelope', async () => {
    const body = {
      error: {
        code: 'invalid_action_code',
        message: 'Unsupported action code.',
        details: { unsupported: ['follow_up'], supported: ['reply_to_customer'] },
      },
    }
    vi.spyOn(apiClient, 'get').mockRejectedValueOnce(apiError(422, body))
    const error: unknown = await getNextActions({ code: ['follow_up'] }).catch((e: unknown) => e)
    expect(getErrorStatus(error)).toBe(422)
    expect(getApiError(error)?.code).toBe('invalid_action_code')
    expect(getErrorMessage(error)).toBe('Unsupported action code.')
  })

  it('propagates authentication / permission errors and network failures', async () => {
    vi.spyOn(apiClient, 'get')
      .mockRejectedValueOnce(apiError(403, { error: { code: 'permission_denied', message: 'You do not have permission to perform this action.' } }))
      .mockRejectedValueOnce(apiError(401, { error: { code: 'not_authenticated', message: 'Not authenticated.' } }))
      .mockRejectedValueOnce(new AxiosError('Network Error', 'ERR_NETWORK'))
    const forbidden: unknown = await getNextActions().catch((e: unknown) => e)
    expect(getErrorStatus(forbidden)).toBe(403)
    expect(getErrorMessage(forbidden)).toBe('You do not have permission to perform this action.')
    const unauthenticated: unknown = await getNextActions().catch((e: unknown) => e)
    expect(getErrorStatus(unauthenticated)).toBe(401)
    const offline: unknown = await getNextActions().catch((e: unknown) => e)
    expect(getErrorMessage(offline)).toBe('The REVNEX API could not be reached.')
  })
})
