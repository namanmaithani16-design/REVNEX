/**
 * Layout-matched loading placeholders (Sprint 5.3e, CLS). Each one has the
 * SAME structure, grid and line heights as the content that replaces it, so
 * nothing below moves when data arrives. They show no values (nothing that
 * could be mistaken for data) and are hidden from screen readers except for
 * one status label per loading area.
 */
import { Building2, Layers } from 'lucide-react'

import { TOUCH_LINE_PLACEHOLDER } from '../../lib/touchTargets'
import { Panel } from '../ui/Panel'

/** A grey text-line placeholder (decorative). */
function Bar({ className }: { className: string }) {
  return <div aria-hidden="true" className={`rounded bg-navy-800 ${className}`} />
}

/**
 * One StatCard-shaped placeholder: the same card padding, the 32px label/icon
 * row, the value line (text-2xl, text-3xl from 2xl), the hint line and,
 * when the loaded card has one, the footer line.
 */
function KpiCardSkeleton({ withFooter }: { withFooter: boolean }) {
  return (
    <div aria-hidden="true" data-testid="kpi-placeholder" className="rounded-xl border border-navy-700 bg-navy-900/80 p-5 shadow-lg shadow-black/20">
      <div className="flex h-8 items-start justify-between gap-3">
        <Bar className="mt-0.5 h-4 w-24" />
        <div className="size-8 rounded-lg bg-navy-800" />
      </div>
      <div className="mt-3 flex h-8 items-center 2xl:h-9">
        <Bar className="h-6 w-2/3 2xl:h-7" />
      </div>
      <div className="mt-1 flex h-4 items-center">
        <Bar className="h-3 w-4/5" />
      </div>
      {withFooter && (
        <div className="mt-2 flex h-4 items-center">
          <Bar className="h-3 w-1/2" />
        </div>
      )}
    </div>
  )
}

/** The four revenue KPI cards, in RevenueKpis' grid (1 column, 2 from sm, 4 from lg). */
export function KpiGridSkeleton() {
  return (
    <div data-testid="kpi-grid-placeholder" className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-4">
      {/* Loaded: Open pipeline (no footer), Weighted (footer only with exclusions), Won and Win rate (footers). */}
      {[false, false, true, true].map((withFooter, index) => (
        <KpiCardSkeleton key={index} withFooter={withFooter} />
      ))}
    </div>
  )
}

/** The KPI cards alone, while another won / lost period loads. */
export function RevenueKpisLoading() {
  return (
    <div role="status" aria-label="Loading revenue figures…" aria-busy="true">
      <KpiGridSkeleton />
      <span className="sr-only">Loading revenue figures…</span>
    </div>
  )
}

/** BarList-shaped rows (label + amount line, then the bar) and the stage-label note. */
export function StageListSkeleton({ label = 'Loading pipeline by stage…' }: { label?: string }) {
  return (
    <div role="status" aria-label={label} className="animate-pulse">
      <ul aria-hidden="true" className="space-y-2">
        {[55, 40, 48, 32].map((width) => (
          <li key={width} data-testid="stage-placeholder">
            <div className="flex h-5 items-center justify-between gap-3">
              <div aria-hidden="true" className="h-3.5 rounded bg-navy-800" style={{ width: `${String(width)}%` }} />
              <Bar className="h-3.5 w-1/4" />
            </div>
            <div className="mt-1 h-1.5 w-full rounded-full bg-navy-800" />
          </li>
        ))}
      </ul>
      <div className="mt-3 flex h-4 items-center">
        <Bar className="h-3 w-2/3" />
      </div>
      <span className="sr-only">{label}</span>
    </div>
  )
}

/** Five company rows (name, amount), the shape of the loaded top-companies list. */
export function CompanyListSkeleton({ label = 'Loading companies…' }: { label?: string }) {
  return (
    <div role="status" aria-label={label} className="animate-pulse text-sm">
      <ol aria-hidden="true" className="space-y-1">
        {[70, 58, 64, 50, 44].map((width) => (
          <li key={width} data-testid="company-placeholder" className="flex h-5 items-center justify-between gap-2">
            <div className="h-3.5 rounded bg-navy-800" style={{ width: `${String(width)}%` }} />
            <Bar className="h-3.5 w-1/5" />
          </li>
        ))}
      </ol>
      <span className="sr-only">{label}</span>
    </div>
  )
}

/** Priority-row placeholders (name + owner, metrics line, "Why?" line), 8 by default. */
export function PriorityRowsSkeleton({ label, rows = 8 }: { label: string; rows?: number }) {
  return (
    <div role="status" aria-label={label} className="animate-pulse">
      <ul aria-hidden="true" className="divide-y divide-navy-700/70">
        {Array.from({ length: rows }, (_, index) => (
          <li key={index} data-testid="priority-row-placeholder" className="py-3">
            <div className="flex h-6 items-center justify-between gap-3">
              <Bar className="h-4 w-2/5" />
              <Bar className="h-3 w-1/5" />
            </div>
            <div className="mt-1 flex h-5 items-center gap-2">
              <div className="h-5 w-8 rounded-full bg-navy-800" />
              <Bar className="h-3 w-1/2" />
            </div>
            {/* The "Why?" control (TOUCH_TEXT_CONTROL): 24px, 40px on touch screens. */}
            <div data-testid="why-line-placeholder" className={`mt-1 flex items-center ${TOUCH_LINE_PLACEHOLDER}`}>
              <Bar className="h-3 w-12" />
            </div>
          </li>
        ))}
      </ul>
      <span className="sr-only">{label}</span>
    </div>
  )
}

/**
 * The whole loaded revenue overview, as placeholders: KPI cards, the pipeline
 * and top-companies panels in the same grid, and the footnote lines. Replaces
 * a single short panel whose ~950px growth on phones pushed the visible
 * Priorities section down (CLS ≈ 0.30).
 */
export function RevenueOverviewSkeleton() {
  return (
    <div role="status" aria-label="Loading revenue…" aria-busy="true" className="space-y-4">
      <KpiGridSkeleton />
      <div className="grid grid-cols-1 gap-6 md:grid-cols-2 lg:grid-cols-3">
        <Panel headingLevel={3} title="Open pipeline by stage" icon={Layers} className="lg:col-span-2">
          <StageListSkeleton />
        </Panel>
        <Panel headingLevel={3} title="Top companies by open pipeline" icon={Building2}>
          <CompanyListSkeleton />
        </Panel>
      </div>
      {/* The period / totals footnote (two lines of text-xs on narrow screens). */}
      <div aria-hidden="true" data-testid="footnote-placeholder">
        <div className="flex h-4 items-center">
          <Bar className="h-3 w-11/12" />
        </div>
        <div className="flex h-4 items-center">
          <Bar className="h-3 w-1/2" />
        </div>
      </div>
      <span className="sr-only">Loading revenue…</span>
    </div>
  )
}
