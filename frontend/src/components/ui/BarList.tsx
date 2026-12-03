import type { ReactNode } from 'react'
import { Link } from 'react-router'

export interface BarListItem {
  key: string
  label: string
  /** Bar length (relative to the largest value in the list). Never negative. */
  value: number
  /** The value as text (e.g. an exact money string): always shown, so the bar is decorative. */
  display: string
  href?: string
}

/**
 * A horizontal bar list (no chart library): readable as plain text, bars are
 * decorative. Values are only ever compared within ONE list - callers must
 * never mix values of different currencies in one list.
 */
export function BarList({
  items,
  label,
  empty,
}: {
  items: readonly BarListItem[]
  /** Accessible name of the list, e.g. "Open pipeline by stage in USD". */
  label: string
  /** Shown instead of the list when there are no items. */
  empty: ReactNode
}) {
  if (items.length === 0) return <>{empty}</>
  const max = Math.max(...items.map((item) => Math.max(item.value, 0)))
  return (
    <ul aria-label={label} className="space-y-2">
      {items.map((item) => {
        const share = max > 0 ? Math.max(item.value, 0) / max : 0
        // A non-zero value always gets a visible sliver; zero gets no bar.
        const width = share > 0 ? Math.max(share * 100, 2) : 0
        const text = (
          // The label keeps at least 8rem; when the value does not fit beside it (a
          // narrow panel or phone), the value moves to its own line instead of
          // squeezing the label to "…".
          <span className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-0.5 text-sm">
            <span className="min-w-0 flex-[1_0_8rem] truncate text-slate-300">{item.label}</span>
            <span className="ml-auto text-right text-slate-200 tabular-nums [overflow-wrap:anywhere]">{item.display}</span>
          </span>
        )
        return (
          <li key={item.key}>
            {item.href ? (
              <Link to={item.href} className="block rounded hover:text-white focus-visible:outline-2 focus-visible:outline-blue-400">
                {text}
              </Link>
            ) : (
              text
            )}
            <div aria-hidden="true" className="mt-1 h-1.5 w-full rounded-full bg-navy-800">
              <div
                data-testid="bar"
                className="h-1.5 rounded-full bg-gradient-to-r from-blue-500 to-violet-500"
                style={{ width: `${String(width)}%` }}
              />
            </div>
          </li>
        )
      })}
    </ul>
  )
}
