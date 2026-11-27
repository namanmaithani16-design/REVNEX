import { useState, type SyntheticEvent } from 'react'
import { Link, useNavigate } from 'react-router'

import { Alert } from '../../components/ui/Alert'
import { Button } from '../../components/ui/Button'
import { PasswordField, TextField } from '../../components/ui/Field'
import { useAuth } from '../../hooks/useAuth'
import { AuthCard } from '../../layouts/AuthLayout'
import {
  apiFieldErrors,
  checkEmail,
  checkPassword,
  checkRequired,
  hasErrors,
  PASSWORD_MIN_LENGTH,
  type FieldErrors,
} from '../../lib/forms'
import { getErrorMessage } from '../../services/apiClient'

type Field = 'first_name' | 'last_name' | 'email' | 'password' | 'organization_name'

export function RegisterPage() {
  const { register } = useAuth()
  const navigate = useNavigate()
  const [values, setValues] = useState<Record<Field, string>>({
    first_name: '',
    last_name: '',
    email: '',
    password: '',
    organization_name: '',
  })
  const [errors, setErrors] = useState<FieldErrors<Field>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  const set = (field: Field) => (value: string) => {
    setValues((current) => ({ ...current, [field]: value }))
  }

  async function onSubmit(event: SyntheticEvent) {
    event.preventDefault()
    const found: FieldErrors<Field> = {
      first_name: checkRequired(values.first_name, 'First name'),
      last_name: checkRequired(values.last_name, 'Last name'),
      email: checkEmail(values.email),
      password: checkPassword(values.password),
      organization_name:
        values.organization_name.trim().length < 2
          ? 'Organization name must have at least 2 characters.'
          : undefined,
    }
    setErrors(found)
    if (hasErrors(found)) return
    setSubmitting(true)
    setFormError(null)
    try {
      await register({
        first_name: values.first_name.trim(),
        last_name: values.last_name.trim(),
        email: values.email.trim(),
        password: values.password,
        organization_name: values.organization_name.trim(),
      })
      await navigate('/', { replace: true })
    } catch (error) {
      setErrors(apiFieldErrors(error))
      setFormError(getErrorMessage(error))
      setSubmitting(false)
    }
  }

  return (
    <AuthCard
      title="Create your account"
      description="You will be the owner of a new organization workspace."
      footer={
        <>
          Already have an account?{' '}
          <Link to="/login" className="font-medium text-blue-400 hover:text-blue-300">
            Sign in
          </Link>
        </>
      }
    >
      <form onSubmit={(event) => void onSubmit(event)} noValidate className="space-y-4">
        {formError && <Alert tone="error">{formError}</Alert>}
        <div className="grid gap-4 sm:grid-cols-2">
          <TextField
            label="First name"
            autoComplete="given-name"
            value={values.first_name}
            onChange={set('first_name')}
            error={errors.first_name}
            required
          />
          <TextField
            label="Last name"
            autoComplete="family-name"
            value={values.last_name}
            onChange={set('last_name')}
            error={errors.last_name}
            required
          />
        </div>
        <TextField
          label="Work email"
          type="email"
          autoComplete="email"
          value={values.email}
          onChange={set('email')}
          error={errors.email}
          required
        />
        <PasswordField
          label="Password"
          autoComplete="new-password"
          value={values.password}
          onChange={set('password')}
          error={errors.password}
          hint={`At least ${PASSWORD_MIN_LENGTH} characters. A short sentence works well.`}
          required
        />
        <TextField
          label="Organization name"
          autoComplete="organization"
          value={values.organization_name}
          onChange={set('organization_name')}
          error={errors.organization_name}
          hint="Your company or team. You can invite colleagues later."
          required
        />
        <Button type="submit" loading={submitting} className="w-full">
          Create account
        </Button>
      </form>
    </AuthCard>
  )
}
