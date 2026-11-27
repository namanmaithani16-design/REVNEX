import type { LucideIcon } from 'lucide-react'
import type { ReactNode } from 'react'

import { getErrorMessage, getErrorStatus } from '../../services/apiClient'
import { Alert } from '../ui/Alert'
import { Button } from '../ui/Button'

/** Card that wraps a table, its toolbar and pagination. */
export function TableCard({ toolbar, children }: { toolbar?: ReactNode; children: ReactNode }) {
  return (
    <section className="overflow-hidden rounded-xl border border-navy-700 bg-navy-900/80 shadow-lg shadow-black/20">
      {toolbar && (
        <div className="flex flex-wrap items-center gap-3 border-b border-navy-700/70 p-4">{toolbar}</div>
      )}
      {children}
    </section>
  )
}

export function ErrorState({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const status = getErrorStatus(error)
  const message =
    status === 403
      ? 'You do not have permission to view this.'
      : status === 404
        ? 'This record does not exist in the selected organization.'
        : getErrorMessage(error)
  return (
    <div className="p-4">
      <Alert tone="error">
        <p>{message}</p>
        {onRetry && status !== 403 && status !== 404 && (
          <Button variant="secondary" className="mt-3" onClick={onRetry}>
            Try again
          </Button>
        )}
      </Alert>
    </div>
  )
}

export function EmptyTable({
  icon: Icon,
  title,
  description,
  action,
}: {
  icon: LucideIcon
  title: string
  description: string
  action?: ReactNode
}) {
  return (
    <div className="flex flex-col items-center gap-2 px-6 py-14 text-center">
      <span className="rounded-full bg-navy-800 p-3 ring-1 ring-inset ring-navy-600">
        <Icon aria-hidden="true" className="size-5 text-slate-400" />
      </span>
      <p className="text-sm font-medium text-slate-200">{title}</p>
      <p className="max-w-sm text-xs leading-relaxed text-slate-500">{description}</p>
      {action && <div className="mt-3">{action}</div>}
    </div>
  )
}

export function Th({ children }: { children: ReactNode }) {
  return (
    <th scope="col" className="px-4 py-3 text-left text-xs font-semibold tracking-wide text-slate-400 uppercase">
      {children}
    </th>
  )
}

export function Td({ children, className = '' }: { children: ReactNode; className?: string }) {
  return <td className={`px-4 py-3 text-sm text-slate-300 ${className}`}>{children}</td>
}

/** A label/value grid for detail pages. */
export function DetailList({ items }: { items: { label: string; value: ReactNode }[] }) {
  return (
    <dl className="grid gap-x-6 gap-y-4 sm:grid-cols-2">
      {items.map((item) => (
        <div key={item.label}>
          <dt className="text-xs font-medium tracking-wide text-slate-500 uppercase">{item.label}</dt>
          <dd className="mt-1 text-sm break-words text-slate-200">{item.value ?? '—'}</dd>
        </div>
      ))}
    </dl>
  )
}
