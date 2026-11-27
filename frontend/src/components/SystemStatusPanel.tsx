import { RefreshCw, Server } from 'lucide-react'

import { appConfig } from '../app/config'
import type { CheckStatus, ReadinessResponse, SystemStatus } from '../types/health'
import { BackendStatusIndicator } from './BackendStatusIndicator'
import { Badge } from './ui/Badge'
import { Panel } from './ui/Panel'

interface SystemStatusPanelProps {
  systemStatus: SystemStatus
  isRefreshing: boolean
  onRefresh: () => void
}

const DEPENDENCY_LABELS: Partial<Record<string, string>> = {
  database: 'PostgreSQL',
  redis: 'Redis',
}

/**
 * `readiness` is null when the API could not answer (status unknown).
 * A check missing from a readiness answer means the backend does not use it.
 */
function CheckBadge({ readiness, name }: { readiness: ReadinessResponse | null; name: string }) {
  if (!readiness) return <Badge tone="neutral">Unknown</Badge>
  const value: CheckStatus | undefined = readiness.checks[name]
  if (value === 'ok') return <Badge tone="success">Connected</Badge>
  if (value === 'unavailable') return <Badge tone="danger">Unavailable</Badge>
  return <Badge tone="neutral">Not configured</Badge>
}

/** Live view of /api/v1/health and /api/v1/health/ready. */
export function SystemStatusPanel({ systemStatus, isRefreshing, onRefresh }: SystemStatusPanelProps) {
  const { status, health, readiness, checkedAt } = systemStatus
  const apiTarget = appConfig.apiBaseUrl || 'same origin'
  const failing = Object.entries(readiness?.checks ?? {})
    .filter(([, value]) => value === 'unavailable')
    .map(([name]) => DEPENDENCY_LABELS[name] ?? name)

  return (
    <Panel
      title="System Status"
      icon={Server}
      action={
        <button
          type="button"
          onClick={onRefresh}
          disabled={isRefreshing}
          className="inline-flex items-center gap-1.5 rounded-md px-2 py-1 text-xs text-slate-400 hover:bg-navy-800 hover:text-white disabled:opacity-50"
        >
          <RefreshCw aria-hidden="true" className={`size-3.5 ${isRefreshing ? 'animate-spin' : ''}`} />
          Refresh
        </button>
      }
    >
      <dl className="space-y-3 text-sm">
        <div className="flex items-center justify-between gap-3">
          <dt className="text-slate-400">Backend API</dt>
          <dd>
            <BackendStatusIndicator status={status} />
          </dd>
        </div>
        <div className="flex items-center justify-between gap-3">
          <dt className="text-slate-400">PostgreSQL</dt>
          <dd>
            <CheckBadge readiness={readiness} name="database" />
          </dd>
        </div>
        <div className="flex items-center justify-between gap-3">
          <dt className="text-slate-400">Redis</dt>
          <dd>
            <CheckBadge readiness={readiness} name="redis" />
          </dd>
        </div>
        <div className="flex items-center justify-between gap-3">
          <dt className="text-slate-400">API version</dt>
          <dd className="font-mono text-xs text-slate-300">{health?.version ?? '—'}</dd>
        </div>
        <div className="flex items-center justify-between gap-3">
          <dt className="text-slate-400">API endpoint</dt>
          <dd className="truncate font-mono text-xs text-slate-300">{apiTarget}</dd>
        </div>
        <div className="flex items-center justify-between gap-3">
          <dt className="text-slate-400">Last checked</dt>
          <dd className="text-xs text-slate-300">
            {checkedAt ? checkedAt.toLocaleTimeString() : 'Checking…'}
          </dd>
        </div>
      </dl>
      {status === 'offline' && (
        <p className="mt-4 rounded-lg bg-rose-500/10 p-3 text-xs leading-relaxed text-rose-200 ring-1 ring-inset ring-rose-500/20">
          The REVNEX API could not be reached. Start the backend (see docs/development-guide.md)
          and check VITE_API_BASE_URL.
        </p>
      )}
      {status === 'degraded' && (
        <p className="mt-4 rounded-lg bg-amber-500/10 p-3 text-xs leading-relaxed text-amber-200 ring-1 ring-inset ring-amber-500/20">
          The API is running but is not ready
          {failing.length > 0 ? `: ${failing.join(' and ')} unavailable` : ''}. Start the
          services with Docker Compose (see docs/development-guide.md).
        </p>
      )}
    </Panel>
  )
}
