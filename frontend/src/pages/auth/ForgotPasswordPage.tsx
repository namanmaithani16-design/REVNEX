import { useState, type SyntheticEvent } from 'react'
import { Link } from 'react-router'

import { Alert } from '../../components/ui/Alert'
import { Button } from '../../components/ui/Button'
import { TextField } from '../../components/ui/Field'
import { AuthCard } from '../../layouts/AuthLayout'
import { checkEmail } from '../../lib/forms'
import { getErrorMessage } from '../../services/apiClient'
import { forgotPassword } from '../../services/authService'
import type { ForgotPasswordResponse } from '../../types/api'

export function ForgotPasswordPage() {
  const [email, setEmail] = useState('')
  const [error, setError] = useState<string | undefined>()
  const [formError, setFormError] = useState<string | null>(null)
  const [result, setResult] = useState<ForgotPasswordResponse | null>(null)
  const [submitting, setSubmitting] = useState(false)

  async function onSubmit(event: SyntheticEvent) {
    event.preventDefault()
    const found = checkEmail(email)
    setError(found)
    if (found) return
    setSubmitting(true)
    setFormError(null)
    try {
      setResult(await forgotPassword(email.trim()))
    } catch (caught) {
      setFormError(getErrorMessage(caught))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <AuthCard
      title="Reset your password"
      description="Enter your account email and we will send you a reset link."
      footer={
        <Link to="/login" className="font-medium text-blue-400 hover:text-blue-300">
          Back to sign in
        </Link>
      }
    >
      {result ? (
        <div className="space-y-4">
          {/* The API tells us honestly whether email delivery exists at all. */}
          <Alert tone={result.delivery === 'disabled' ? 'error' : 'success'}>{result.message}</Alert>
          {result.delivery === 'dev_outbox' && (
            <Alert tone="info">
              Development mode: no real email is sent. Open the{' '}
              <Link to="/dev/outbox" className="font-medium text-blue-400 hover:text-blue-300">
                development outbox
              </Link>{' '}
              to find the reset link.
            </Alert>
          )}
        </div>
      ) : (
        <form onSubmit={(event) => void onSubmit(event)} noValidate className="space-y-4">
          {formError && <Alert tone="error">{formError}</Alert>}
          <TextField
            label="Email"
            type="email"
            autoComplete="email"
            value={email}
            onChange={setEmail}
            error={error}
            required
          />
          <Button type="submit" loading={submitting} className="w-full">
            Send reset link
          </Button>
        </form>
      )}
    </AuthCard>
  )
}
