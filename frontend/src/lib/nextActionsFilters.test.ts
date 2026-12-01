import { describe, expect, it } from 'vitest'

import { evidenceItemText, evidenceSummary } from './priorityEvidence'
import {
  clearNextActionsFilters,
  hasNextActionsFilters,
  ownerUserId,
  parseNextActionsFilters,
  writeNextActionsFilters,
} from './nextActionsFilters'

const MEMBER = '3bdda8cc-7619-4df7-ab60-a7aa517fea1c'

describe('next actions URL filters', () => {
  it('parses valid values and ignores invalid ones', () => {
    expect(
      parseNextActionsFilters(
        new URLSearchParams(`actions_category=engagement&actions_owner=${MEMBER.toUpperCase()}&actions_page=3`),
      ),
    ).toEqual({ category: 'engagement', owner: MEMBER, page: 3 })
    expect(
      parseNextActionsFilters(new URLSearchParams('actions_category=bogus&actions_owner=robert&actions_page=-2')),
    ).toEqual({ category: null, owner: null, page: 1 })
    expect(parseNextActionsFilters(new URLSearchParams('actions_owner=me&actions_page=1.5'))).toEqual({
      category: null,
      owner: 'me',
      page: 1,
    })
  })

  it('keeps the revenue filters, removes defaults and resets the page when a filter changes', () => {
    const start = new URLSearchParams('currency=EUR&period=ytd&actions_page=4')
    const filtered = writeNextActionsFilters(start, { category: 'signals' })
    expect(filtered.get('currency')).toBe('EUR')
    expect(filtered.get('period')).toBe('ytd')
    expect(filtered.get('actions_category')).toBe('signals')
    expect(filtered.has('actions_page')).toBe(false) // back to page 1

    const paged = writeNextActionsFilters(filtered, { page: 2 })
    expect(paged.get('actions_page')).toBe('2')
    const owner = writeNextActionsFilters(paged, { owner: 'me' })
    expect(owner.get('actions_owner')).toBe('me')
    expect(owner.has('actions_page')).toBe(false)
    const all = writeNextActionsFilters(owner, { category: null, owner: null })
    expect(hasNextActionsFilters(all)).toBe(false)
    expect(all.get('currency')).toBe('EUR')
  })

  it('clears only the Next Actions parameters', () => {
    const cleared = clearNextActionsFilters(new URLSearchParams(`currency=USD&actions_owner=${MEMBER}&actions_page=2`))
    expect(cleared.toString()).toBe('currency=USD')
  })

  it('sends the signed-in user for "Mine" and nothing for "All"', () => {
    expect(ownerUserId(null, 'u1')).toBeUndefined()
    expect(ownerUserId('me', 'u1')).toBe('u1')
    expect(ownerUserId(MEMBER, 'u1')).toBe(MEMBER)
  })
})

describe('evidence text', () => {
  it('shows field and value, or only the record type, never invented values', () => {
    expect(evidenceItemText({ type: 'opportunity', id: 'o1', field: 'expected_close_date', value: '2026-11-21' })).toBe(
      'expected close date: 2026-11-21',
    )
    expect(evidenceItemText({ type: 'signal', id: 's1', field: null, value: null })).toBe('signal record')
    expect(evidenceSummary([{ type: 'signal', id: 's1', field: null, value: null }])).toBeNull()
  })
})
