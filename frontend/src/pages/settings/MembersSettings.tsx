import { useCallback, useState, type SyntheticEvent } from 'react'

import { ErrorState, Td, Th } from '../../components/crm/ListStates'
import { Alert } from '../../components/ui/Alert'
import { Badge } from '../../components/ui/Badge'
import { Button } from '../../components/ui/Button'
import { ConfirmDialog } from '../../components/ui/ConfirmDialog'
import { FilterSelect, SelectField, TextField } from '../../components/ui/Field'
import { Panel } from '../../components/ui/Panel'
import { LoadingBlock } from '../../components/ui/Spinner'
import { useToast } from '../../app/toastContext'
import { useAuth } from '../../hooks/useAuth'
import { useMembers } from '../../hooks/useMembers'
import { checkEmail } from '../../lib/forms'
import { formatDate, fullName, labelOf, ROLES } from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import { inviteMember, removeMember, updateMember } from '../../services/organizationService'
import type { Member, OrganizationRole } from '../../types/api'

const STATUS_TONE = { active: 'success', invited: 'warning', suspended: 'danger' } as const

function InviteForm({ organizationId, onInvited }: { organizationId: string; onInvited: () => void }) {
  const { can } = useAuth()
  const { notify } = useToast()
  const [email, setEmail] = useState('')
  const [role, setRole] = useState<OrganizationRole>('member')
  const [error, setError] = useState<string | undefined>()
  const [formError, setFormError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const roleOptions = ROLES.filter((r) => r.value !== 'owner' || can('members:manage_owners'))

  async function submit(event: SyntheticEvent) {
    event.preventDefault()
    const problem = checkEmail(email)
    setError(problem)
    if (problem) return
    setBusy(true)
    setFormError(null)
    try {
      await inviteMember(organizationId, email.trim(), role)
      notify(`Invitation created for ${email.trim()}. They will see it after signing in.`)
      setEmail('')
      onInvited()
    } catch (caught) {
      setFormError(getErrorMessage(caught))
    } finally {
      setBusy(false)
    }
  }

  return (
    <form onSubmit={(event) => void submit(event)} noValidate className="space-y-3">
      <h3 className="text-sm font-semibold text-slate-200">Invite a member</h3>
      <p className="text-xs text-slate-500">
        Email invitations are not connected yet, so the person must already have a REVNEX account.
        They accept the invitation from their Organizations settings after signing in.
      </p>
      {formError && <Alert tone="error">{formError}</Alert>}
      <div className="grid gap-3 sm:grid-cols-[1fr_12rem_auto] sm:items-end">
        <TextField label="Email" type="email" value={email} onChange={setEmail} error={error} />
        <SelectField
          label="Role"
          value={role}
          onChange={(value) => {
            setRole(value as OrganizationRole)
          }}
          options={roleOptions}
        />
        <Button type="submit" loading={busy}>
          Invite
        </Button>
      </div>
    </form>
  )
}

export function MembersSettings() {
  const { activeOrganization, user, can, reload: reloadAuth } = useAuth()
  const { notify } = useToast()
  const members = useMembers()
  const [removing, setRemoving] = useState<Member | null>(null)
  const [busy, setBusy] = useState(false)
  const organizationId = activeOrganization?.organization_id ?? ''
  const canManage = can('members:manage')
  const canManageOwners = can('members:manage_owners')
  const closeDialog = useCallback(() => {
    setRemoving(null)
  }, [])

  async function change(member: Member, update: { role?: OrganizationRole; status?: 'active' | 'suspended' }) {
    try {
      await updateMember(organizationId, member.membership_id, update)
      notify(`${fullName(member)} updated.`)
      members.reload()
    } catch (caught) {
      notify(getErrorMessage(caught), 'error')
    }
  }

  async function confirmRemove() {
    if (!removing) return
    setBusy(true)
    const leaving = removing.user_id === user?.id
    try {
      await removeMember(organizationId, removing.membership_id)
      notify(leaving ? 'You left the organization.' : `${fullName(removing)} was removed.`)
      setRemoving(null)
      if (leaving) await reloadAuth()
      else members.reload()
    } catch (caught) {
      notify(getErrorMessage(caught), 'error')
      setRemoving(null)
    } finally {
      setBusy(false)
    }
  }

  return (
    <Panel title="Members">
      <div className="space-y-6">
        {canManage && <InviteForm organizationId={organizationId} onInvited={members.reload} />}
        {members.error !== null && <ErrorState error={members.error} onRetry={members.reload} />}
        {!members.data && members.error === null && <LoadingBlock />}
        {members.data && (
          <div className="overflow-x-auto">
            <table className="min-w-full divide-y divide-navy-700/70">
              <thead>
                <tr>
                  <Th>Name</Th>
                  <Th>Role</Th>
                  <Th>Status</Th>
                  <Th>Joined</Th>
                  <Th>Actions</Th>
                </tr>
              </thead>
              <tbody className="divide-y divide-navy-700/50">
                {members.data.map((member) => {
                  const isSelf = member.user_id === user?.id
                  // Mirrors the API rules (which enforce them): nobody edits
                  // themselves, and only owners touch the owner role.
                  const editable = canManage && !isSelf && (member.role !== 'owner' || canManageOwners)
                  const roleOptions = ROLES.filter((r) => r.value !== 'owner' || canManageOwners)
                  return (
                    <tr key={member.membership_id}>
                      <Td>
                        <p className="font-medium text-white">
                          {fullName(member)} {isSelf && <span className="text-xs text-slate-500">(you)</span>}
                        </p>
                        <p className="text-xs text-slate-500">{member.email}</p>
                      </Td>
                      <Td>
                        {editable ? (
                          <FilterSelect
                            label={`Role for ${fullName(member)}`}
                            value={member.role}
                            onChange={(value) => void change(member, { role: value as OrganizationRole })}
                            options={roleOptions}
                          />
                        ) : (
                          labelOf(ROLES, member.role)
                        )}
                      </Td>
                      <Td>
                        <Badge tone={STATUS_TONE[member.status]}>{member.status}</Badge>
                      </Td>
                      <Td>{formatDate(member.joined_at)}</Td>
                      <Td>
                        <div className="flex flex-wrap gap-2">
                          {editable && member.status === 'active' && (
                            <Button variant="secondary" onClick={() => void change(member, { status: 'suspended' })}>
                              Suspend
                            </Button>
                          )}
                          {editable && member.status === 'suspended' && (
                            <Button variant="secondary" onClick={() => void change(member, { status: 'active' })}>
                              Reactivate
                            </Button>
                          )}
                          {(editable || isSelf) && (
                            <Button
                              variant="ghost"
                              onClick={() => {
                                setRemoving(member)
                              }}
                            >
                              {isSelf ? 'Leave' : member.status === 'invited' ? 'Cancel invite' : 'Remove'}
                            </Button>
                          )}
                        </div>
                      </Td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
      <ConfirmDialog
        open={removing !== null}
        title={removing?.user_id === user?.id ? 'Leave this organization?' : `Remove ${removing ? fullName(removing) : ''}?`}
        confirmLabel={removing?.user_id === user?.id ? 'Leave' : 'Remove'}
        busy={busy}
        onConfirm={() => void confirmRemove()}
        onCancel={closeDialog}
      >
        Their leads and contacts stay in the organization and become unassigned.
      </ConfirmDialog>
    </Panel>
  )
}
