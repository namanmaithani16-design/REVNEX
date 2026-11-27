import { useState, type SyntheticEvent } from 'react'
import { Link, useLocation, useNavigate } from 'react-router'

import { Alert } from '../../components/ui/Alert'
import { Button } from '../../components/ui/Button'
import { PasswordField, TextField } from '../../components/ui/Field'
import { useAuth } from '../../hooks/useAuth'
import { AuthCard } from '../../layouts/AuthLayout'
import { checkEmail, hasErrors, type FieldErrors } from '../../lib/forms'
import { getErrorMessage } from '../../services/apiClient'

export function LoginPage() {
  const { login } = useAuth()
  const navigate = useNavigate()
  const location = useLocation()
  const [email, setEmail] = useState('')
  const [password, setPassword] = useState('')
  const [errors, setErrors] = useState<FieldErrors<'email' | 'password'>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)
  const routeState = location.state as { notice?: string; sessionEnded?: boolean } | null
  const notice = routeState?.notice
  const sessionEnded = routeState?.sessionEnded === true

  async function onSubmit(event: SyntheticEvent) {
    event.preventDefault()
    const found = {
      email: checkEmail(email),
      password: password ? undefined : 'Password is required.',
    }
    setErrors(found)
    if (hasErrors(found)) return
    setSubmitting(true)
    setFormError(null)
    try {
      await login(email.trim(), password)
      const from = (location.state as { from?: string } | null)?.from
      await navigate(from?.startsWith('/') ? from : '/', { replace: true })
    } catch (error) {
      setFormError(getErrorMessage(error))
      setSubmitting(false)
    }
  }

  return (
    <AuthCard
      title="Sign in"
      description="Welcome back to REVNEX."
      footer={
        <>
          New to REVNEX?{' '}
          <Link to="/register" className="font-medium text-blue-400 hover:text-blue-300">
            Create an account
          </Link>
        </>
      }
    >
      <form onSubmit={(event) => void onSubmit(event)} noValidate className="space-y-4">
        {notice && <Alert tone="success">{notice}</Alert>}
        {sessionEnded && !notice && (
          <Alert tone="info">
            Your session has ended: it expired or was signed out from another device. Please sign in
            again.
          </Alert>
        )}
        {formError && <Alert tone="error">{formError}</Alert>}
        <TextField
          label="Email"
          type="email"
          autoComplete="email"
          value={email}
          onChange={setEmail}
          error={errors.email}
          required
        />
        <PasswordField
          label="Password"
          autoComplete="current-password"
          value={password}
          onChange={setPassword}
          error={errors.password}
          required
        />
        <div className="flex justify-end">
          <Link to="/forgot-password" className="text-sm text-blue-400 hover:text-blue-300">
            Forgot your password?
          </Link>
        </div>
        <Button type="submit" loading={submitting} className="w-full">
          Sign in
        </Button>
      </form>
    </AuthCard>
  )
}
