import { useState, type SyntheticEvent } from 'react'

import { Alert } from '../../components/ui/Alert'
import { Button, ButtonLink } from '../../components/ui/Button'
import { SelectField, TextAreaField, TextField } from '../../components/ui/Field'
import {
  apiFieldErrors,
  checkCountry,
  checkDomain,
  checkMoney,
  checkNonNegativeInteger,
  checkRequired,
  checkUrl,
  hasErrors,
  optional,
  type FieldErrors,
} from '../../lib/forms'
import { COMPANY_STAGES } from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import type { CompanyInput } from '../../services/crmService'
import type { Company, CompanyLifecycleStage } from '../../types/api'

type Field =
  | 'name'
  | 'domain'
  | 'website'
  | 'industry'
  | 'employee_count'
  | 'annual_revenue'
  | 'annual_revenue_currency'
  | 'country'
  | 'state'
  | 'city'
  | 'linkedin_url'
  | 'lifecycle_stage'
  | 'description'

function initialValues(company?: Company): Record<Field, string> {
  return {
    name: company?.name ?? '',
    domain: company?.domain ?? '',
    website: company?.website ?? '',
    industry: company?.industry ?? '',
    employee_count: company?.employee_count?.toString() ?? '',
    annual_revenue: company?.annual_revenue ?? '',
    annual_revenue_currency: company?.annual_revenue_currency ?? 'USD',
    country: company?.country ?? '',
    state: company?.state ?? '',
    city: company?.city ?? '',
    linkedin_url: company?.linkedin_url ?? '',
    lifecycle_stage: company?.lifecycle_stage ?? 'prospect',
    description: company?.description ?? '',
  }
}

function validateCompany(values: Record<Field, string>): FieldErrors<Field> {
  return {
    name: checkRequired(values.name, 'Name'),
    domain: checkDomain(values.domain),
    website: checkUrl(values.website),
    linkedin_url:
      checkUrl(values.linkedin_url) ??
      (values.linkedin_url.trim() && !values.linkedin_url.toLowerCase().includes('linkedin.com/')
        ? 'Must be a linkedin.com URL.'
        : undefined),
    employee_count: checkNonNegativeInteger(values.employee_count, 'Employees'),
    annual_revenue: checkMoney(values.annual_revenue),
    annual_revenue_currency: /^[A-Za-z]{3}$/.test(values.annual_revenue_currency.trim())
      ? undefined
      : 'Use a three-letter currency code, e.g. USD.',
    country: checkCountry(values.country),
  }
}

function toInput(values: Record<Field, string>): CompanyInput {
  return {
    name: values.name.trim(),
    domain: optional(values.domain),
    website: optional(values.website),
    industry: optional(values.industry),
    employee_count: values.employee_count.trim() ? Number(values.employee_count) : null,
    annual_revenue: optional(values.annual_revenue),
    annual_revenue_currency: values.annual_revenue_currency.trim().toUpperCase(),
    country: optional(values.country)?.toUpperCase() ?? null,
    state: optional(values.state),
    city: optional(values.city),
    linkedin_url: optional(values.linkedin_url),
    lifecycle_stage: values.lifecycle_stage as CompanyLifecycleStage,
    description: optional(values.description),
  }
}

interface CompanyFormProps {
  company?: Company
  submitLabel: string
  cancelTo: string
  onSubmit: (input: CompanyInput) => Promise<void>
}

export function CompanyForm({ company, submitLabel, cancelTo, onSubmit }: CompanyFormProps) {
  const [values, setValues] = useState(() => initialValues(company))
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

  async function submit(event: SyntheticEvent) {
    event.preventDefault()
    const found = validateCompany(values)
    setErrors(found)
    if (hasErrors(found)) return
    setSubmitting(true)
    setFormError(null)
    try {
      await onSubmit(toInput(values))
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
        <TextField label="Company name" required {...field('name')} />
        <SelectField label="Lifecycle stage" options={COMPANY_STAGES} {...field('lifecycle_stage')} />
        <TextField
          label="Domain"
          placeholder="acme.com"
          hint="Used to prevent duplicates. Filled from the website if left empty."
          {...field('domain')}
        />
        <TextField label="Website" type="url" placeholder="https://acme.com" {...field('website')} />
        <TextField label="Industry" {...field('industry')} />
        <TextField label="Employees" inputMode="numeric" {...field('employee_count')} />
        <TextField label="Annual revenue" inputMode="decimal" placeholder="1250000" {...field('annual_revenue')} />
        <TextField label="Currency" maxLength={3} {...field('annual_revenue_currency')} />
        <TextField label="Country" placeholder="US" maxLength={2} hint="Two-letter ISO code" {...field('country')} />
        <TextField label="State / region" {...field('state')} />
        <TextField label="City" {...field('city')} />
        <TextField label="LinkedIn URL" type="url" {...field('linkedin_url')} />
      </div>
      <TextAreaField label="Description" {...field('description')} />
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
