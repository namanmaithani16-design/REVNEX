import type { LucideIcon } from 'lucide-react'

interface EmptyStateProps {
  icon: LucideIcon
  title: string
  description: string
}

export function EmptyState({ icon: Icon, title, description }: EmptyStateProps) {
  return (
    <div className="flex flex-1 flex-col items-center justify-center gap-2 py-6 text-center">
      <span className="rounded-full bg-navy-800 p-3 ring-1 ring-inset ring-navy-600">
        <Icon aria-hidden="true" className="size-5 text-slate-400" />
      </span>
      <p className="text-sm font-medium text-slate-300">{title}</p>
      <p className="max-w-xs text-xs leading-relaxed text-slate-500">{description}</p>
    </div>
  )
}
