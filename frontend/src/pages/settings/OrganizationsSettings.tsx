import { useState, type SyntheticEvent } from 'react'

import { Alert } from '../../components/ui/Alert'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { TextField } from '../../components/ui/Field'
import { Panel } from '../../components/ui/Panel'
import { useToast } from '../../app/toastContext'
import { useAuth } from '../../hooks/useAuth'
import { labelOf, ROLES } from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import { acceptInvitation, createOrganization } from '../../services/organizationService'

/** Create another organization. Used in Settings and on the onboarding page. */
export function CreateOrganizationForm({ onCreated }: { onCreated?: (organizationId: string) => void }) {
  const { reload } = useAuth()
  const { notify } = useToast()
  const [name, setName] = useState('')
  const [error, setError] = useState<string | undefined>()
  const [formError, setFormError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)

  async function submit(event: SyntheticEvent) {
    event.preventDefault()
    const problem = name.trim().length < 2 ? 'Use at least 2 characters.' : undefined
    setError(problem)
    if (problem) return
    setBusy(true)
    setFormError(null)
    try {
      const created = await createOrganization({ name: name.trim() })
      await reload(created.organization.id)
      notify(`Organization "${created.organization.name}" created. You are its owner.`)
      setName('')
      onCreated?.(created.organization.id)
    } catch (caught) {
      setFormError(getErrorMessage(caught))
    } finally {
      setBusy(false)
    }
  }

  return (
    <form onSubmit={(event) => void submit(event)} noValidate className="space-y-3">
      {formError && <Alert tone="error">{formError}</Alert>}
      <div className="flex flex-col gap-3 sm:flex-row sm:items-end">
        <div className="flex-1">
          <TextField label="New organization name" value={name} onChange={setName} error={error} />
        </div>
        <Button type="submit" loading={busy}>
          Create organization
        </Button>
      </div>
    </form>
  )
}

/** Pending invitations and every organization the user belongs to. */
export function MembershipList() {
  const { memberships, activeOrganization, selectOrganization, reload } = useAuth()
  const { notify } = useToast()
  const [accepting, setAccepting] = useState<string | null>(null)

  async function accept(organizationId: string, name: string) {
    setAccepting(organizationId)
    try {
      await acceptInvitation(organizationId)
      await reload(organizationId)
      notify(`You joined ${name}.`)
    } catch (caught) {
      notify(getErrorMessage(caught), 'error')
    } finally {
      setAccepting(null)
    }
  }

  if (memberships.length === 0) return <p className="text-sm text-slate-500">You are not in any organization yet.</p>
  return (
    <ul className="divide-y divide-navy-700/70">
      {memberships.map((m) => (
        <li key={m.membership_id} className="flex flex-wrap items-center justify-between gap-3 py-3">
          <div>
            <p className="text-sm font-medium text-white">{m.organization_name}</p>
            <p className="text-xs text-slate-500">{labelOf(ROLES, m.role)}</p>
          </div>
          <div className="flex items-center gap-2">
            {m.status === 'invited' && (
              <>
                <Badge tone="warning">Invitation</Badge>
                <Button loading={accepting === m.organization_id} onClick={() => void accept(m.organization_id, m.organization_name)}>
                  Accept
                </Button>
              </>
            )}
            {m.status === 'suspended' && <Badge tone="danger">Suspended</Badge>}
            {m.status === 'active' &&
              (activeOrganization?.organization_id === m.organization_id ? (
                <Badge tone="success">Current</Badge>
              ) : (
                <Button
                  variant="secondary"
                  onClick={() => {
                    selectOrganization(m.organization_id)
                  }}
                >
                  Switch
                </Button>
              ))}
          </div>
        </li>
      ))}
    </ul>
  )
}

export function OrganizationsSettings() {
  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <Panel title="Your organizations">
        <MembershipList />
      </Panel>
      <Panel title="Create an organization">
        <p className="mb-4 text-sm text-slate-400">
          Each organization is a separate workspace: its companies, contacts and leads are never
          visible to other organizations.
        </p>
        <CreateOrganizationForm />
      </Panel>
    </div>
  )
}
