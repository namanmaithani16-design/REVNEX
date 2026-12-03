import { Construction } from 'lucide-react'
import { Link } from 'react-router'

import type { NavItem } from '../app/navigation'
import { PageHeader } from '../components/PageHeader'

/** Honest placeholder for modules that are not built yet. */
export function ComingSoonPage({ item }: { item: NavItem }) {
  return (
    <>
      <PageHeader title={item.label} description={item.description} />
      <div className="flex flex-col items-center rounded-xl border border-dashed border-navy-600 bg-navy-900/50 px-6 py-16 text-center">
        <span className="rounded-full bg-gradient-to-br from-blue-500/15 to-violet-500/15 p-4 ring-1 ring-inset ring-white/5">
          <item.icon aria-hidden="true" className="size-7 text-blue-300" />
        </span>
        <h2 className="mt-5 text-lg font-semibold text-white">Coming in a future sprint</h2>
        <p className="mt-2 max-w-md text-sm leading-relaxed text-slate-400">
          {item.label} is planned for <strong className="text-slate-200">Sprint {item.plannedSprint}</strong>{' '}
          of the REVNEX roadmap. Nothing on this page is functional yet.
        </p>
        <p className="mt-6 inline-flex items-center gap-2 text-xs text-slate-500">
          <Construction aria-hidden="true" className="size-3.5" />
          See docs/roadmap.md for the full plan.
        </p>
        <Link
          to="/"
          className="mt-6 rounded-lg bg-gradient-to-r from-blue-600 to-violet-600 px-4 py-2 text-sm font-medium text-white shadow-md shadow-violet-950/40 hover:from-blue-500 hover:to-violet-500"
        >
          Back to Command Center
        </Link>
      </div>
    </>
  )
}
