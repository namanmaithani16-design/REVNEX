/** Revenue Command Center helpers (Sprint 5.3a). Pure functions, no API calls. */
import type { RevenueStageRow, RevenueSummary } from '../types/api'

/**
 * The organization's currencies, most OPEN OPPORTUNITIES first (a count, so
 * it compares across currencies; amounts never do), alphabetical on a tie.
 * The first one is the dashboard's default currency.
 */
export function orderCurrenciesByOpenCount(summary: Pick<RevenueSummary, 'currencies'>): string[] {
  return [...summary.currencies]
    .sort((a, b) => b.open.count - a.open.count || a.currency.localeCompare(b.currency))
    .map((row) => row.currency)
}

/**
 * Won deals as a whole-number percentage of closed (won + lost) deals, by
 * COUNT; null when nothing closed (no rate can be stated).
 */
export function winRate(wonCount: number, lostCount: number): number | null {
  const closed = wonCount + lostCount
  if (closed === 0) return null
  return Math.round((wonCount / closed) * 100)
}

/** "Sales · Proposal"; missing labels are named, never guessed. */
export function stageLabel(row: Pick<RevenueStageRow, 'pipeline' | 'stage'>): string {
  return `${row.pipeline ?? 'No pipeline'} · ${row.stage ?? 'No stage'}`
}
