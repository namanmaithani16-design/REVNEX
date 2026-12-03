import type { LucideIcon } from 'lucide-react'

import type { ActionIndex } from '../../lib/priorityActions'
import { TOUCH_PILL } from '../../lib/touchTargets'
import type { NextAction } from '../../types/api'
import { Button } from '../ui/Button'
import { EmptyState } from '../ui/EmptyState'
import { Panel } from '../ui/Panel'

/** The shared next-actions query, passed down by the Command Center page. */
export interface SharedActions {
  /** False when the caller may not read actions (no request was made). */
  enabled: boolean
  index: ActionIndex | null
  error: unknown
  reload: () => void
}

/**
 * Shown INSTEAD of a priority list when the user may not read companies,
 * opportunities AND signals: the API refuses `sort=priority` (403) without
 * all three, so no request is made.
 */
export const PRIORITY_ACCESS_MESSAGE =
  'Priority rankings need read access to companies, opportunities and signals. Ask an admin if you need them.'

export function PriorityAccessRequired({ title, icon }: { title: string; icon: LucideIcon }) {
  return (
    <Panel headingLevel={3} title={title} icon={icon}>
      <EmptyState icon={icon} title="Not available for your role" description={PRIORITY_ACCESS_MESSAGE} />
    </Panel>
  )
}

/** The id of the Next Actions section on the Command Center (the chips jump there). */
export const NEXT_ACTIONS_ANCHOR = 'next-actions'

/**
 * How many suggestions of this row are listed (Sprint 5.3c, decision D1): the
 * text, reason and evidence live ONLY in the Next Actions section, so nothing
 * is shown twice. Absence is NOT shown as "none": a row without suggestions
 * on the loaded page simply has no chip (the panel footer explains the limits).
 */
export function SuggestionsChip({ actions, name }: { actions: NextAction[]; name: string }) {
  if (actions.length === 0) return null
  const label = actions.length === 1 ? '1 suggestion' : `${String(actions.length)} suggestions`
  return (
    <a
      href={`#${NEXT_ACTIONS_ANCHOR}`}
      aria-label={`${label} for ${name}: see Next actions`}
      className={`mt-1 mr-3 inline-flex items-center gap-1 rounded-full bg-blue-500/10 px-2 py-0.5 text-xs font-medium text-blue-300 ring-1 ring-inset ring-blue-500/30 hover:bg-blue-500/20 ${TOUCH_PILL}`}
    >
      {label} <span aria-hidden="true">↓</span>
    </a>
  )
}

/** Footer: what the action lines can and cannot tell. */
export function ActionsFootnote({ actions, extra }: { actions: SharedActions; extra?: string }) {
  if (!actions.enabled) return null
  if (actions.error !== null) {
    return (
      <p className="mt-3 flex items-center gap-2 text-xs text-amber-200">
        Suggestions unavailable.
        <Button variant="secondary" onClick={actions.reload}>
          Try again
        </Button>
      </p>
    )
  }
  if (actions.index === null) return null
  const parts = [
    actions.index.complete
      ? null
      : `Suggestion counts come from the first ${String(actions.index.loaded)} of ${String(actions.index.total)}; a row without one here may still have suggestions.`,
    extra ?? null,
  ].filter(Boolean)
  if (parts.length === 0) return null
  return <p className="mt-3 text-xs text-slate-400">{parts.join(' ')}</p>
}
