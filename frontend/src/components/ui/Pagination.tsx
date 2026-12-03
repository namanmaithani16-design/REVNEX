import { ChevronLeft, ChevronRight } from 'lucide-react'

import { TOUCH_ICON_BUTTON } from '../../lib/touchTargets'

interface PaginationProps {
  page: number
  pageSize: number
  total: number
  onPageChange: (page: number) => void
}

export function Pagination({ page, pageSize, total, onPageChange }: PaginationProps) {
  const pages = Math.max(1, Math.ceil(total / pageSize))
  const first = total === 0 ? 0 : (page - 1) * pageSize + 1
  const last = Math.min(page * pageSize, total)
  return (
    <nav
      aria-label="Pagination"
      className="flex items-center justify-between gap-3 border-t border-navy-700/70 px-4 py-3 text-sm text-slate-400"
    >
      <p>
        {total === 0 ? 'No results' : `Showing ${first}–${last} of ${total}`}
      </p>
      <div className="flex items-center gap-2">
        <button
          type="button"
          onClick={() => {
            onPageChange(page - 1)
          }}
          disabled={page <= 1}
          className={`rounded-md hover:bg-navy-800 disabled:opacity-40 ${TOUCH_ICON_BUTTON}`}
          aria-label="Previous page"
        >
          <ChevronLeft className="size-4" aria-hidden="true" />
        </button>
        <span>
          Page {page} of {pages}
        </span>
        <button
          type="button"
          onClick={() => {
            onPageChange(page + 1)
          }}
          disabled={page >= pages}
          className={`rounded-md hover:bg-navy-800 disabled:opacity-40 ${TOUCH_ICON_BUTTON}`}
          aria-label="Next page"
        >
          <ChevronRight className="size-4" aria-hidden="true" />
        </button>
      </div>
    </nav>
  )
}
