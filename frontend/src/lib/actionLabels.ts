/**
 * Display labels for the priority-v1 next actions (Sprint 5.3c).
 *
 * `ACTION_CATEGORY_CODES` is a COPY of the backend's
 * `intelligence/actions.py::ACTION_CATEGORIES` (code -> category), inverted.
 * The API has no category filter, so filtering by a category means sending
 * its codes (`code=` is repeatable). `actionLabels.test.ts` reads the backend
 * file and fails when the two drift apart. For display, the `category` of
 * each returned item is used, never this copy.
 */
import type { BadgeTone } from '../components/ui/Badge'
import type { NextActionCategory, UrgencyLevel } from '../types/api'

/** Backend ActionCategory order (actions.ACTION_CATEGORIES_ORDER). */
export const ACTION_CATEGORY_ORDER: readonly NextActionCategory[] = [
  'customer_response',
  'deal_hygiene',
  'engagement',
  'signals',
  'ownership',
]

export const ACTION_CATEGORY_CODES: Readonly<Record<NextActionCategory, readonly string[]>> = {
  customer_response: ['reply_to_customer'],
  deal_hygiene: ['update_close_date', 'confirm_probability', 'set_close_date', 'link_company'],
  engagement: ['reengage_account', 'schedule_meeting'],
  signals: ['review_signal'],
  ownership: ['assign_owner'],
}

export const ACTION_CATEGORY_LABELS: Readonly<Record<NextActionCategory, { label: string; tone: BadgeTone }>> = {
  customer_response: { label: 'Customer response', tone: 'danger' },
  deal_hygiene: { label: 'Deal hygiene', tone: 'warning' },
  engagement: { label: 'Engagement', tone: 'info' },
  signals: { label: 'Signals', tone: 'success' },
  ownership: { label: 'Ownership', tone: 'neutral' },
}

export function isActionCategory(value: string | null): value is NextActionCategory {
  return value !== null && (ACTION_CATEGORY_ORDER as readonly string[]).includes(value)
}

/** The label of a returned category; a value this build does not know yet shows as "Other". */
export function categoryLabel(category: string): { label: string; tone: BadgeTone } {
  return isActionCategory(category) ? ACTION_CATEGORY_LABELS[category] : { label: 'Other', tone: 'neutral' }
}

/** The codes to request for a category filter (null = every action). */
export function codesForCategory(category: NextActionCategory | null): readonly string[] | undefined {
  return category === null ? undefined : ACTION_CATEGORY_CODES[category]
}

export const URGENCY_LABELS: Readonly<Record<UrgencyLevel, string>> = {
  now: 'Act now',
  soon: 'Soon',
  later: 'Later',
  none: 'No urgency',
}
