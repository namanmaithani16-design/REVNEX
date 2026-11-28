import type { BadgeTone } from '../components/ui/Badge'
import type { ConnectionStatus, IntegrationObjectType, SyncStatus } from '../types/api'

export const CONNECTION_STATUS: Record<ConnectionStatus, { label: string; tone: BadgeTone }> = {
  connected: { label: 'Connected', tone: 'success' },
  error: { label: 'Sync errors', tone: 'warning' },
  reauth_required: { label: 'Reconnect needed', tone: 'danger' },
  disconnected: { label: 'Disconnected', tone: 'neutral' },
}

export const SYNC_STATUS: Record<SyncStatus, { label: string; tone: BadgeTone }> = {
  pending: { label: 'Queued', tone: 'info' },
  running: { label: 'Running', tone: 'info' },
  completed: { label: 'Completed', tone: 'success' },
  completed_with_errors: { label: 'Completed with errors', tone: 'warning' },
  failed: { label: 'Failed', tone: 'danger' },
  cancelled: { label: 'Cancelled', tone: 'neutral' },
}

export const OBJECT_LABEL: Record<IntegrationObjectType, string> = {
  company: 'Companies',
  contact: 'Contacts',
  lead: 'Leads',
  deal: 'Deals / opportunities',
}

export const SYNC_INTERVALS: { value: string; label: string }[] = [
  { value: '', label: 'Manual only' },
  { value: '60', label: 'Every hour' },
  { value: '360', label: 'Every 6 hours' },
  { value: '1440', label: 'Every day' },
]

export function isActiveJob(status: SyncStatus): boolean {
  return status === 'pending' || status === 'running'
}

/** Brand-neutral monogram tiles (no third-party logos are bundled). */
export const PROVIDER_STYLE: Record<string, { initials: string; className: string }> = {
  hubspot: { initials: 'HS', className: 'bg-orange-500/15 text-orange-300 ring-orange-500/30' },
  salesforce: { initials: 'SF', className: 'bg-sky-500/15 text-sky-300 ring-sky-500/30' },
}
