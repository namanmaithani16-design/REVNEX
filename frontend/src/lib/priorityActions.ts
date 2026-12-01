/**
 * Next actions matched to the Command Center's priority rows (Sprint 5.3b).
 *
 * The actions come from ONE page of GET /intelligence/actions. Absence on that
 * page never means "no suggestion exists":
 * * the page may not be the complete list (`complete` false);
 * * a deal's suggestions are listed only when they are among its company's
 *   top 3 (the priority-v1 limit), so a deal can have unlisted suggestions.
 * Company rows get ONLY company-level actions and deal rows ONLY that deal's
 * actions, so no action is shown twice.
 */
import type { NextAction, NextActionsPage } from '../types/api'

export interface ActionIndex {
  /** Company-level actions by company id. */
  byCompany: ReadonlyMap<string, NextAction[]>
  /** Deal-level actions by opportunity id. */
  byOpportunity: ReadonlyMap<string, NextAction[]>
  /** True when the page holds every listed action (total <= loaded). */
  complete: boolean
  loaded: number
  total: number
}

export function indexActions(page: NextActionsPage): ActionIndex {
  const byCompany = new Map<string, NextAction[]>()
  const byOpportunity = new Map<string, NextAction[]>()
  for (const action of page.items) {
    const target = action.entity_type === 'company' ? byCompany : byOpportunity
    const list = target.get(action.entity_id)
    if (list) list.push(action)
    else target.set(action.entity_id, [action])
  }
  return {
    byCompany,
    byOpportunity,
    complete: page.total <= page.items.length,
    loaded: page.items.length,
    total: page.total,
  }
}

export function companyActions(index: ActionIndex, companyId: string): NextAction[] {
  return index.byCompany.get(companyId) ?? []
}

export function opportunityActions(index: ActionIndex, opportunityId: string): NextAction[] {
  return index.byOpportunity.get(opportunityId) ?? []
}
