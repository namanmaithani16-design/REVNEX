/** A loading placeholder that keeps a panel's shape (no layout jump when data arrives). */
export function PanelSkeleton({ label, rows = 3 }: { label: string; rows?: number }) {
  return (
    <div role="status" aria-busy="true" aria-label={label} className="animate-pulse space-y-3">
      {Array.from({ length: rows }, (_, index) => (
        <div key={index} className="h-4 rounded bg-navy-800" style={{ width: `${String(90 - index * 15)}%` }} />
      ))}
      <span className="sr-only">{label}</span>
    </div>
  )
}
