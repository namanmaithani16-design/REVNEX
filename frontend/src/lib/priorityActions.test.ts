import { describe, expect, it } from 'vitest'

import type { NextAction, NextActionsPage } from '../types/api'
import { companyActions, indexActions, opportunityActions } from './priorityActions'

function action(code: string, entityType: 'company' | 'opportunity', entityId: string, companyId: string | null): NextAction {
  return {
    id: `${code}:${entityType}:${entityId}`,
    code,
    category: 'deal_hygiene',
    entity_type: entityType,
    entity_id: entityId,
    company_id: companyId,
    company_name: null,
    opportunity_name: null,
    text: code,
    reason: 'r',
    evidence: [],
    suggestion_only: true,
    source: {
      type: 'company',
      tier: 'P1',
      urgency: 'now',
      freshness: 'current',
      refresh_failing: false,
      evaluated_at: '2026-12-01T00:00:00Z',
      valid_until: '2026-12-02T00:00:00Z',
    },
  }
}

function page(items: NextAction[], total = items.length): NextActionsPage {
  return { items, total, page: 1, page_size: 100, not_computed: 0 }
}

describe('indexActions', () => {
  const items = [
    action('schedule_meeting', 'company', 'c1', 'c1'),
    action('update_close_date', 'opportunity', 'o1', 'c1'), // a deal action of company c1
    action('assign_owner', 'company', 'c1', 'c1'),
    action('link_company', 'opportunity', 'o2', null), // an orphan deal
  ]

  it('gives company rows ONLY company-level actions, in the API order', () => {
    const index = indexActions(page(items))
    expect(companyActions(index, 'c1').map((a) => a.code)).toEqual(['schedule_meeting', 'assign_owner'])
  })

  it('gives deal rows ONLY that deal’s actions (orphans included)', () => {
    const index = indexActions(page(items))
    expect(opportunityActions(index, 'o1').map((a) => a.code)).toEqual(['update_close_date'])
    expect(opportunityActions(index, 'o2').map((a) => a.code)).toEqual(['link_company'])
  })

  it('returns nothing (never an invented action) for an unmatched row', () => {
    const index = indexActions(page(items))
    expect(companyActions(index, 'c9')).toEqual([])
    expect(opportunityActions(index, 'o9')).toEqual([])
    expect(companyActions(index, 'o1')).toEqual([]) // an id of another kind never matches
  })

  it('knows whether the page is the complete list', () => {
    expect(indexActions(page(items)).complete).toBe(true)
    const partial = indexActions(page(items, 250))
    expect(partial.complete).toBe(false)
    expect([partial.loaded, partial.total]).toEqual([4, 250])
    expect(indexActions(page([])).complete).toBe(true)
  })
})
