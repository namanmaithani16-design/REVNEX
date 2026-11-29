/** Won/lost reporting periods for the revenue panels (Sprint 4D-1). */

export type RevenuePeriodKey = 'all' | '90d' | 'ytd'

export const PERIOD_OPTIONS: { value: RevenuePeriodKey; label: string }[] = [
  { value: 'all', label: 'All time' },
  { value: '90d', label: 'Last 90 days' },
  { value: 'ytd', label: 'Year to date' },
]

function isoDay(day: Date): string {
  const month = String(day.getMonth() + 1).padStart(2, '0')
  const date = String(day.getDate()).padStart(2, '0')
  return `${String(day.getFullYear())}-${month}-${date}`
}

/** Won/lost period as inclusive local calendar dates (the API filters actual close dates). */
export function periodDates(key: RevenuePeriodKey, today: Date = new Date()): { closed_from?: string; closed_to?: string } {
  if (key === 'all') return {}
  const start = key === '90d' ? new Date(today.getFullYear(), today.getMonth(), today.getDate() - 89) : new Date(today.getFullYear(), 0, 1)
  return { closed_from: isoDay(start), closed_to: isoDay(today) }
}
