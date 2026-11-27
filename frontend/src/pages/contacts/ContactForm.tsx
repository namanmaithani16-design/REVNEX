import { useState, type SyntheticEvent } from 'react'

import { Alert } from '../../components/ui/Alert'
import { Button, ButtonLink } from '../../components/ui/Button'
import { SelectField, TextField } from '../../components/ui/Field'
import { useAuth } from '../../hooks/useAuth'
import { COMPANY_PICKER_LIMIT, useCompanyOptions } from '../../hooks/useCompanyOptions'
import { useMembers } from '../../hooks/useMembers'
import {
  apiFieldErrors,
  checkEmail,
  checkPhone,
  checkRequired,
  checkUrl,
  hasErrors,
  optional,
  type FieldErrors,
} from '../../lib/forms'
import { CONTACT_STAGES, fullName } from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import type { ContactInput } from '../../services/crmService'
import type { Contact, ContactLifecycleStage } from '../../types/api'

type Field =
  | 'first_name'
  | 'last_name'
  | 'email'
  | 'phone'
  | 'job_title'
  | 'department'
  | 'linkedin_url'
  | 'company_id'
  | 'owner_user_id'
  | 'lifecycle_stage'

interface ContactFormProps {
  contact?: Contact
  submitLabel: string
  cancelTo: string
  onSubmit: (input: ContactInput) => Promise<void>
}

export function ContactForm({ contact, submitLabel, cancelTo, onSubmit }: ContactFormProps) {
  const { user, can } = useAuth()
  const members = useMembers()
  const companies = useCompanyOptions()
  const [values, setValues] = useState<Record<Field, string>>({
    first_name: contact?.first_name ?? '',
    last_name: contact?.last_name ?? '',
    email: contact?.email ?? '',
    phone: contact?.phone ?? '',
    job_title: contact?.job_title ?? '',
    department: contact?.department ?? '',
    linkedin_url: contact?.linkedin_url ?? '',
    company_id: contact?.company_id ?? '',
    owner_user_id: contact ? (contact.owner_user_id ?? '') : (user?.id ?? ''),
    lifecycle_stage: contact?.lifecycle_stage ?? 'lead',
  })
  const [errors, setErrors] = useState<FieldErrors<Field>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  const field = (name: Field) => ({
    value: values[name],
    onChange: (value: string) => {
      setValues((current) => ({ ...current, [name]: value }))
    },
    error: errors[name],
  })

  // Only managers and above may assign records to other people.
  const ownerOptions = [
    { value: '', label: 'Unassigned' },
    ...(members.data ?? [])
      .filter((m) => m.status === 'active' && (can('records:assign') || m.user_id === user?.id))
      .map((m) => ({ value: m.user_id, label: fullName(m) })),
  ]

  async function submit(event: SyntheticEvent) {
    event.preventDefault()
    const found: FieldErrors<Field> = {
      first_name: checkRequired(values.first_name, 'First name'),
      last_name: checkRequired(values.last_name, 'Last name'),
      email: checkEmail(values.email, { required: false }),
      phone: checkPhone(values.phone),
      linkedin_url: checkUrl(values.linkedin_url),
    }
    setErrors(found)
    if (hasErrors(found)) return
    setSubmitting(true)
    setFormError(null)
    try {
      await onSubmit({
        first_name: values.first_name.trim(),
        last_name: values.last_name.trim(),
        email: optional(values.email),
        phone: optional(values.phone),
        job_title: optional(values.job_title),
        department: optional(values.department),
        linkedin_url: optional(values.linkedin_url),
        company_id: optional(values.company_id),
        owner_user_id: optional(values.owner_user_id),
        lifecycle_stage: values.lifecycle_stage as ContactLifecycleStage,
      })
    } catch (error) {
      setErrors(apiFieldErrors(error))
      setFormError(getErrorMessage(error))
      setSubmitting(false)
    }
  }

  return (
    <form onSubmit={(event) => void submit(event)} noValidate className="space-y-6">
      {formError && <Alert tone="error">{formError}</Alert>}
      <div className="grid gap-4 sm:grid-cols-2">
        <TextField label="First name" required autoComplete="off" {...field('first_name')} />
        <TextField label="Last name" required autoComplete="off" {...field('last_name')} />
        <TextField label="Email" type="email" autoComplete="off" {...field('email')} />
        <TextField label="Phone" type="tel" {...field('phone')} />
        <TextField label="Job title" {...field('job_title')} />
        <TextField label="Department" {...field('department')} />
        <SelectField
          label="Company"
          options={companies.options}
          hint={companies.truncated ? `Showing the first ${COMPANY_PICKER_LIMIT} companies.` : undefined}
          {...field('company_id')}
        />
        <SelectField label="Owner" options={ownerOptions} {...field('owner_user_id')} />
        <SelectField label="Lifecycle stage" options={CONTACT_STAGES} {...field('lifecycle_stage')} />
        <TextField label="LinkedIn URL" type="url" {...field('linkedin_url')} />
      </div>
      <div className="flex justify-end gap-3">
        <ButtonLink to={cancelTo} variant="secondary">
          Cancel
        </ButtonLink>
        <Button type="submit" loading={submitting}>
          {submitLabel}
        </Button>
      </div>
    </form>
  )
}
