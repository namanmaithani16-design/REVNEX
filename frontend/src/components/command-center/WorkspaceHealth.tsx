import { Activity, ChevronDown } from 'lucide-react'
import { useState } from 'react'

import type { SystemStatusState } from '../../hooks/useSystemStatusPolling'
import type { BackendStatus } from '../../types/health'
import { IntegrationStatusPanel } from '../IntegrationStatusPanel'
import { SystemStatusPanel } from '../SystemStatusPanel'
import { Badge, type BadgeTone } from '../ui/Badge'

const STATUS: Record<BackendStatus, { label: string; tone: BadgeTone }> = {
  checking: { label: 'Checking…', tone: 'neutral' },
  online: { label: 'All systems online', tone: 'success' },
  degraded: { label: 'Degraded', tone: 'warning' },
  offline: { label: 'API offline', tone: 'danger' },
}

/**
 * System and integration status, collapsed by default. The summary line keeps
 * the backend status visible, so a problem is never hidden behind the fold.
 * The integration list is requested only once the section is opened (it is
 * not needed while collapsed).
 */
export function WorkspaceHealth({
  health,
  showIntegrations,
}: {
  health: SystemStatusState
  showIntegrations: boolean
}) {
  const status = STATUS[health.systemStatus.status]
  const [opened, setOpened] = useState(false)
  return (
    <details
      className="group rounded-xl border border-navy-700 bg-navy-900/60"
      onToggle={(event) => {
        // Once opened, keep it mounted (closing again does not refetch on reopen).
        if (event.currentTarget.open) setOpened(true)
      }}
    >
      <summary className="flex cursor-pointer list-none items-center justify-between gap-3 px-5 py-4 text-sm font-semibold text-slate-100 [&::-webkit-details-marker]:hidden">
        <span className="flex items-center gap-2">
          <Activity aria-hidden="true" className="size-4 text-blue-400" />
          Workspace health
        </span>
        <span className="flex items-center gap-2">
          <Badge tone={status.tone}>{status.label}</Badge>
          <ChevronDown aria-hidden="true" className="size-4 text-slate-400 transition-transform group-open:rotate-180" />
        </span>
      </summary>
      <div className="grid grid-cols-1 gap-6 border-t border-navy-700/70 p-5 lg:grid-cols-2">
        <SystemStatusPanel
          systemStatus={health.systemStatus}
          isRefreshing={health.isRefreshing}
          onRefresh={health.refresh}
        />
        {showIntegrations && opened && <IntegrationStatusPanel />}
      </div>
    </details>
  )
}
