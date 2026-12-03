import type { LucideIcon } from 'lucide-react'
import type { ReactNode } from 'react'

interface PanelProps {
  title: string
  icon?: LucideIcon
  action?: ReactNode
  className?: string
  /** 2 (default) for a top-level page section; 3 inside a section that already has an h2. */
  headingLevel?: 2 | 3
  children: ReactNode
}

/** A titled card used for every dashboard section. */
export function Panel({ title, icon: Icon, action, className = '', headingLevel = 2, children }: PanelProps) {
  const Heading = headingLevel === 3 ? 'h3' : 'h2'
  const headingId = `panel-${title.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`
  return (
    <section
      aria-labelledby={headingId}
      className={`flex flex-col rounded-xl border border-navy-700 bg-navy-900/80 shadow-lg shadow-black/20 ${className}`}
    >
      <header className="flex items-center justify-between gap-3 border-b border-navy-700/70 px-5 py-4">
        <Heading id={headingId} className="flex items-center gap-2 text-sm font-semibold text-slate-100">
          {Icon && <Icon aria-hidden="true" className="size-4 text-blue-400" />}
          {title}
        </Heading>
        {action}
      </header>
      <div className="flex flex-1 flex-col p-5">{children}</div>
    </section>
  )
}
