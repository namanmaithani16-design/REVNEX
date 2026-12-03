import type { LucideIcon } from 'lucide-react'
import type { ReactNode } from 'react'

interface StatCardProps {
  label: string
  /**
   * A count (formatted with thousands separators) or an already formatted
   * string such as an exact money amount (shown as is, never re-parsed).
   */
  value: number | string
  icon: LucideIcon
  /** Explains where the number comes from, or why it is empty. */
  hint: string
  /** Optional extra line below the hint (e.g. a reporting period or a second figure). */
  footer?: ReactNode
}

const numberFormat = new Intl.NumberFormat('en-US')

export function StatCard({ label, value, icon: Icon, hint, footer }: StatCardProps) {
  return (
    <article className="rounded-xl border border-navy-700 bg-navy-900/80 p-5 shadow-lg shadow-black/20">
      <div className="flex items-start justify-between gap-3">
        <h3 className="text-sm font-medium text-slate-400">{label}</h3>
        <span className="rounded-lg bg-gradient-to-br from-blue-500/15 to-violet-500/15 p-2 ring-1 ring-inset ring-white/5">
          <Icon aria-hidden="true" className="size-4 text-blue-300" />
        </span>
      </div>
      {/* Exact amounts can be long ("$12,345,678.90"): text-3xl only where a card is
          wide enough (4 columns from 2xl), and a long value wraps instead of overflowing. */}
      <p className="mt-3 text-2xl font-semibold tracking-tight text-white tabular-nums [overflow-wrap:anywhere] 2xl:text-3xl">
        {typeof value === 'number' ? numberFormat.format(value) : value}
      </p>
      <p className="mt-1 text-xs text-slate-500">{hint}</p>
      {footer !== undefined && <div className="mt-2 text-xs text-slate-400">{footer}</div>}
    </article>
  )
}
