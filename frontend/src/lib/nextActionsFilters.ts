/**
 * Next Actions filters (Sprint 5.3c), kept in the URL query string next to
 * the revenue filters (`currency`, `period`), which they never touch.
 *
 * * `actions_category`: one display category; sent to the API as its codes
 *   (the API has no category filter, `code=` is repeatable).
 * * `actions_owner`: `me` (the signed-in user) or a member's user id. The API
 *   applies it to the COMPANY owner for company actions and deals of a
 *   company, and to the DEAL owner for deals without a company.
 * * `actions_page`: 1-based page.
 *
 * There is deliberately no freshness filter: the API cannot filter by it, and
 * filtering one page in the browser would make totals and pages wrong.
 */
import type { NextActionCategory } from '../types/api'
import { isActionCategory } from './actionLabels'

export const ACTIONS_CATEGORY_PARAM = 'actions_category'
export const ACTIONS_OWNER_PARAM = 'actions_owner'
export const ACTIONS_PAGE_PARAM = 'actions_page'
export const ACTIONS_PARAMS = [ACTIONS_CATEGORY_PARAM, ACTIONS_OWNER_PARAM, ACTIONS_PAGE_PARAM] as const

export const NEXT_ACTIONS_PAGE_SIZE = 10
/** The API's own page bound. */
const MAX_PAGE = 100_000
const UUID_PATTERN = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

export const OWNER_ME = 'me'

export interface NextActionsFilters {
  category: NextActionCategory | null
  /** null = all owners; 'me'; or a user id. */
  owner: string | null
  page: number
}

export function parseOwner(value: string | null): string | null {
  const trimmed = (value ?? '').trim()
  if (trimmed === OWNER_ME) return OWNER_ME
  return UUID_PATTERN.test(trimmed) ? trimmed.toLowerCase() : null
}

export function parsePage(value: string | null): number {
  const page = Number(value)
  return Number.isInteger(page) && page >= 1 && page <= MAX_PAGE ? page : 1
}

export function parseNextActionsFilters(params: URLSearchParams): NextActionsFilters {
  const category = params.get(ACTIONS_CATEGORY_PARAM)
  return {
    category: isActionCategory(category) ? category : null,
    owner: parseOwner(params.get(ACTIONS_OWNER_PARAM)),
    page: parsePage(params.get(ACTIONS_PAGE_PARAM)),
  }
}

/**
 * Writes the changes into a copy of `params`. Defaults are removed; changing
 * the category or owner goes back to page 1 (unless a page is given too).
 */
export function writeNextActionsFilters(params: URLSearchParams, changes: Partial<NextActionsFilters>): URLSearchParams {
  const next = new URLSearchParams(params)
  if ('category' in changes) {
    const category = changes.category ?? null
    if (isActionCategory(category)) next.set(ACTIONS_CATEGORY_PARAM, category)
    else next.delete(ACTIONS_CATEGORY_PARAM)
  }
  if ('owner' in changes) {
    const owner = parseOwner(changes.owner ?? null)
    if (owner) next.set(ACTIONS_OWNER_PARAM, owner)
    else next.delete(ACTIONS_OWNER_PARAM)
  }
  const filterChanged = 'category' in changes || 'owner' in changes
  const page = 'page' in changes ? parsePage(String(changes.page)) : filterChanged ? 1 : null
  if (page !== null) {
    if (page === 1) next.delete(ACTIONS_PAGE_PARAM)
    else next.set(ACTIONS_PAGE_PARAM, String(page))
  }
  return next
}

/** Removes every Next Actions parameter (organization switch). */
export function clearNextActionsFilters(params: URLSearchParams): URLSearchParams {
  const next = new URLSearchParams(params)
  for (const name of ACTIONS_PARAMS) next.delete(name)
  return next
}

export function hasNextActionsFilters(params: URLSearchParams): boolean {
  return ACTIONS_PARAMS.some((name) => params.has(name))
}

/** The `owner_user_id` to send: 'me' becomes the signed-in user's id. */
export function ownerUserId(owner: string | null, currentUserId: string | null): string | undefined {
  if (owner === null) return undefined
  if (owner === OWNER_ME) return currentUserId ?? undefined
  return owner
}
