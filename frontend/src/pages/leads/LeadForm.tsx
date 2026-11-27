import { useState, type SyntheticEvent } from 'react'

import { Alert } from '../../components/ui/Alert'
import { Button, ButtonLink } from '../../components/ui/Button'
import { SelectField, TextAreaField, TextField } from '../../components/ui/Field'
import { useAuth } from '../../hooks/useAuth'
import { useCompanyOptions } from '../../hooks/useCompanyOptions'
import { useMembers } from '../../hooks/useMembers'
import {
  apiFieldErrors,
  checkEmail,
  checkPhone,
  checkRequired,
  hasErrors,
  optional,
  type FieldErrors,
} from '../../lib/forms'
import { EDITABLE_LEAD_STATUSES, fullName, LEAD_RATINGS, LEAD_SOURCES } from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import type { LeadInput } from '../../services/crmService'
import type { Lead, LeadRating, LeadSource, LeadStatus } from '../../types/api'

type Field =
  | 'first_name'
  | 'last_name'
  | 'email'
  | 'phone'
  | 'job_title'
  | 'company_name'
  | 'company_id'
  | 'source'
  | 'status'
  | 'rating'
  | 'owner_user_id'
  | 'notes'

export type LeadFormValues = Record<Field, string>

function validateLead(values: LeadFormValues): FieldErrors<Field> {
  return {
    first_name: checkRequired(values.first_name, 'First name'),
    last_name: checkRequired(values.last_name, 'Last name'),
    email: checkEmail(values.email, { required: false }),
    phone: checkPhone(values.phone),
    source: checkRequired(values.source, 'Source'),
    notes: values.notes.length > 10_000 ? 'Notes are limited to 10,000 characters.' : undefined,
  }
}

interface LeadFormProps {
  lead?: Lead
  submitLabel: string
  cancelTo: string
  onSubmit: (input: LeadInput) => Promise<void>
}

export function LeadForm({ lead, submitLabel, cancelTo, onSubmit }: LeadFormProps) {
  const { user, can } = useAuth()
  const members = useMembers()
  const companies = useCompanyOptions()
  const converted = lead?.status === 'converted'
  const [values, setValues] = useState<LeadFormValues>({
    first_name: lead?.first_name ?? '',
    last_name: lead?.last_name ?? '',
    email: lead?.email ?? '',
    phone: lead?.phone ?? '',
    job_title: lead?.job_title ?? '',
    company_name: lead?.company_name ?? '',
    company_id: lead?.company_id ?? '',
    source: lead?.source ?? '',
    status: lead?.status ?? 'new',
    rating: lead?.rating ?? '',
    owner_user_id: lead ? (lead.owner_user_id ?? '') : (user?.id ?? ''),
    notes: lead?.notes ?? '',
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

  const ownerOptions = [
    { value: '', label: 'Unassigned' },
    ...(members.data ?? [])
      .filter((m) => m.status === 'active' && (can('records:assign') || m.user_id === user?.id))
      .map((m) => ({ value: m.user_id, label: fullName(m) })),
  ]

  async function submit(event: SyntheticEvent) {
    event.preventDefault()
    const found = validateLead(values)
    setErrors(found)
    if (hasErrors(found)) return
    setSubmitting(true)
    setFormError(null)
    const input: LeadInput = {
      first_name: values.first_name.trim(),
      last_name: values.last_name.trim(),
      email: optional(values.email),
      phone: optional(values.phone),
      job_title: optional(values.job_title),
      company_name: optional(values.company_name),
      company_id: optional(values.company_id),
      source: values.source as LeadSource,
      rating: (optional(values.rating) as LeadRating | null),
      owner_user_id: optional(values.owner_user_id),
      notes: optional(values.notes),
    }
    // A converted lead's status is fixed; don't send it.
    if (!converted) input.status = values.status as LeadStatus
    try {
      await onSubmit(input)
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
        <TextField
          label="Company name"
          hint="Free text, before a company record exists."
          {...field('company_name')}
        />
        <SelectField label="Linked company" options={companies.options} {...field('company_id')} />
        <SelectField
          label="Source"
          required
          options={[{ value: '', label: 'Choose a source' }, ...LEAD_SOURCES]}
          {...field('source')}
        />
        {converted ? (
          <TextField label="Status" value="Converted" onChange={() => undefined} disabled />
        ) : (
          <SelectField label="Status" options={EDITABLE_LEAD_STATUSES} {...field('status')} />
        )}
        <SelectField
          label="Rating"
          options={[{ value: '', label: 'Not rated' }, ...LEAD_RATINGS]}
          {...field('rating')}
        />
        <SelectField label="Owner" options={ownerOptions} {...field('owner_user_id')} />
      </div>
      <TextAreaField label="Notes" {...field('notes')} />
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
