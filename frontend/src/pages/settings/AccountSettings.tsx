import { useState, type SyntheticEvent } from 'react'

import { DetailList } from '../../components/crm/ListStates'
import { Alert } from '../../components/ui/Alert'
import { Button } from '../../components/ui/Button'
import { PasswordField } from '../../components/ui/Field'
import { Panel } from '../../components/ui/Panel'
import { useToast } from '../../app/toastContext'
import { useAuth } from '../../hooks/useAuth'
import { checkPassword, PASSWORD_MIN_LENGTH } from '../../lib/forms'
import { formatDateTime, fullName } from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import { changePassword } from '../../services/authService'
import { SessionsPanel } from './SessionsPanel'

export function AccountSettings() {
  const { user } = useAuth()
  const { notify } = useToast()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [confirm, setConfirm] = useState('')
  const [errors, setErrors] = useState<{ current?: string | undefined; next?: string | undefined; confirm?: string | undefined }>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  if (!user) return null

  async function submit(event: SyntheticEvent) {
    event.preventDefault()
    const found = {
      current: current ? undefined : 'Enter your current password.',
      next: checkPassword(next),
      confirm: next === confirm ? undefined : 'The passwords do not match.',
    }
    setErrors(found)
    if (found.current || found.next || found.confirm) return
    setSaving(true)
    setFormError(null)
    try {
      const result = await changePassword(current, next)
      notify(result.message)
      setCurrent('')
      setNext('')
      setConfirm('')
    } catch (error) {
      setFormError(getErrorMessage(error))
    } finally {
      setSaving(false)
    }
  }

  return (
    <div className="grid gap-6 lg:grid-cols-2">
      <Panel title="Profile">
        <DetailList
          items={[
            { label: 'Name', value: fullName(user) },
            { label: 'Email', value: user.email },
            { label: 'Email verified', value: user.is_verified ? 'Yes' : 'Not yet (verification arrives in a later sprint)' },
            { label: 'Member since', value: formatDateTime(user.created_at) },
            { label: 'Last sign-in', value: formatDateTime(user.last_login_at) },
          ]}
        />
      </Panel>
      <Panel title="Change password">
        <form onSubmit={(event) => void submit(event)} noValidate className="space-y-4">
          {formError && <Alert tone="error">{formError}</Alert>}
          <PasswordField label="Current password" autoComplete="current-password" value={current} onChange={setCurrent} error={errors.current} />
          <PasswordField
            label="New password"
            autoComplete="new-password"
            value={next}
            onChange={setNext}
            error={errors.next}
            hint={`At least ${PASSWORD_MIN_LENGTH} characters. Your other devices will be signed out.`}
          />
          <PasswordField label="Confirm new password" autoComplete="new-password" value={confirm} onChange={setConfirm} error={errors.confirm} />
          <div className="flex justify-end">
            <Button type="submit" loading={saving}>
              Change password
            </Button>
          </div>
        </form>
      </Panel>
      <SessionsPanel />
    </div>
  )
}
