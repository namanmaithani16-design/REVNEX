import { describe, expect, it } from 'vitest'

// The backend source of truth, read as text (Vite `?raw`): the drift check below.
import backendActions from '../../../backend/app/modules/intelligence/actions.py?raw'
import {
  ACTION_CATEGORY_CODES,
  ACTION_CATEGORY_ORDER,
  categoryLabel,
  codesForCategory,
  isActionCategory,
} from './actionLabels'

/** `"code": "category"` pairs of actions.py::ACTION_CATEGORIES. */
function backendCategories(source: string): Map<string, string> {
  const block = /ACTION_CATEGORIES: Mapping\[str, ActionCategory\] = MappingProxyType\(\s*\{([\s\S]*?)\}\s*\)/.exec(source)
  if (!block?.[1]) throw new Error('ACTION_CATEGORIES not found in backend actions.py')
  const pairs = [...block[1].matchAll(/"([a-z_]+)"\s*:\s*"([a-z_]+)"/g)].map((m) => [m[1] ?? '', m[2] ?? ''] as const)
  return new Map(pairs)
}

/** actions.py::ActionCategory = Literal[...] (its declared order). */
function backendCategoryOrder(source: string): string[] {
  const literal = /ActionCategory = Literal\[([^\]]+)\]/.exec(source)
  if (!literal?.[1]) throw new Error('ActionCategory not found in backend actions.py')
  return [...literal[1].matchAll(/"([a-z_]+)"/g)].map((m) => m[1] ?? '')
}

describe('action category map', () => {
  it('matches the backend ACTION_CATEGORIES exactly (drift check)', () => {
    const backend = backendCategories(backendActions)
    expect(backend.size).toBeGreaterThan(0)
    const frontend = new Map<string, string>()
    for (const category of ACTION_CATEGORY_ORDER) {
      for (const code of ACTION_CATEGORY_CODES[category]) {
        expect(frontend.has(code), `code ${code} listed twice`).toBe(false)
        frontend.set(code, category)
      }
    }
    expect(Object.fromEntries([...frontend].sort())).toEqual(Object.fromEntries([...backend].sort()))
  })

  it('has the backend categories in the backend order', () => {
    expect([...ACTION_CATEGORY_ORDER]).toEqual(backendCategoryOrder(backendActions))
  })

  it('maps a category filter to its codes, and "all" to no code parameter', () => {
    expect(codesForCategory('engagement')).toEqual(['reengage_account', 'schedule_meeting'])
    expect(codesForCategory(null)).toBeUndefined()
  })

  it('labels an unknown category "Other" instead of failing', () => {
    expect(categoryLabel('deal_hygiene').label).toBe('Deal hygiene')
    expect(categoryLabel('future_thing').label).toBe('Other')
    expect(isActionCategory('future_thing')).toBe(false)
    expect(isActionCategory(null)).toBe(false)
  })
})
