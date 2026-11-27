import { useEffect, useState, type SyntheticEvent } from 'react'
import { Link, useNavigate } from 'react-router'

import { Alert } from '../../components/ui/Alert'
import { Button } from '../../components/ui/Button'
import { PasswordField } from '../../components/ui/Field'
import { AuthCard } from '../../layouts/AuthLayout'
import { checkPassword, PASSWORD_MIN_LENGTH } from '../../lib/forms'
import { getErrorMessage } from '../../services/apiClient'
import { resetPassword } from '../../services/authService'

/** The reset link puts the token in the URL fragment: /reset-password#token=... */
function readTokenFromHash(): string {
  return new URLSearchParams(window.location.hash.replace(/^#/, '')).get('token') ?? ''
}

export function ResetPasswordPage() {
  const navigate = useNavigate()
  const [token] = useState(readTokenFromHash)
  const [password, setPassword] = useState('')
  const [confirm, setConfirm] = useState('')
  const [errors, setErrors] = useState<{ password?: string | undefined; confirm?: string | undefined }>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  // Remove the token from the address bar and browser history once read.
  useEffect(() => {
    if (window.location.hash) {
      window.history.replaceState(null, '', window.location.pathname + window.location.search)
    }
  }, [])

  async function onSubmit(event: SyntheticEvent) {
    event.preventDefault()
    const found = {
      password: checkPassword(password),
      confirm: password === confirm ? undefined : 'The passwords do not match.',
    }
    setErrors(found)
    if (found.password || found.confirm) return
    setSubmitting(true)
    setFormError(null)
    try {
      const result = await resetPassword(token, password)
      await navigate('/login', { replace: true, state: { notice: result.message } })
    } catch (error) {
      setFormError(getErrorMessage(error))
      setSubmitting(false)
    }
  }

  if (!token) {
    return (
      <AuthCard title="Reset link missing">
        <Alert tone="error">
          This page needs the link from your password-reset email. Request a new one.
        </Alert>
        <Link
          to="/forgot-password"
          className="mt-4 inline-block text-sm font-medium text-blue-400 hover:text-blue-300"
        >
          Request a new reset link
        </Link>
      </AuthCard>
    )
  }

  return (
    <AuthCard title="Choose a new password" description="You will be signed out of all devices.">
      <form onSubmit={(event) => void onSubmit(event)} noValidate className="space-y-4">
        {formError && (
          <Alert tone="error">
            {formError}{' '}
            <Link to="/forgot-password" className="font-medium underline">
              Request a new link
            </Link>
          </Alert>
        )}
        <PasswordField
          label="New password"
          autoComplete="new-password"
          value={password}
          onChange={setPassword}
          error={errors.password}
          hint={`At least ${PASSWORD_MIN_LENGTH} characters.`}
          required
        />
        <PasswordField
          label="Confirm new password"
          autoComplete="new-password"
          value={confirm}
          onChange={setConfirm}
          error={errors.confirm}
          required
        />
        <Button type="submit" loading={submitting} className="w-full">
          Set new password
        </Button>
      </form>
    </AuthCard>
  )
}
