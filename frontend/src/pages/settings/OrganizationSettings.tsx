import { useCallback, useState, type SyntheticEvent } from 'react'

import { ErrorState } from '../../components/crm/ListStates'
import { Alert } from '../../components/ui/Alert'
import { Button } from '../../components/ui/Button'
import { SelectField, TextAreaField, TextField } from '../../components/ui/Field'
import { Panel } from '../../components/ui/Panel'
import { LoadingBlock } from '../../components/ui/Spinner'
import { useToast } from '../../app/toastContext'
import { useApiQuery } from '../../hooks/useApiQuery'
import { useAuth } from '../../hooks/useAuth'
import { apiFieldErrors, checkCountry, checkRequired, checkUrl, hasErrors, optional, type FieldErrors } from '../../lib/forms'
import { COMPANY_SIZES } from '../../lib/labels'
import { getErrorMessage } from '../../services/apiClient'
import { getOrganization, updateOrganization } from '../../services/organizationService'
import type { Organization } from '../../types/api'

type Field = 'name' | 'description' | 'website' | 'industry' | 'company_size' | 'country' | 'timezone'

function OrganizationForm({ organization, readOnly }: { organization: Organization; readOnly: boolean }) {
  const { reload } = useAuth()
  const { notify } = useToast()
  const [values, setValues] = useState<Record<Field, string>>({
    name: organization.name,
    description: organization.description ?? '',
    website: organization.website ?? '',
    industry: organization.industry ?? '',
    company_size: organization.company_size ?? '',
    country: organization.country ?? '',
    timezone: organization.timezone,
  })
  const [errors, setErrors] = useState<FieldErrors<Field>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)

  const field = (name: Field) => ({
    value: values[name],
    onChange: (value: string) => {
      setValues((current) => ({ ...current, [name]: value }))
    },
    error: errors[name],
    disabled: readOnly,
  })

  async function submit(event: SyntheticEvent) {
    event.preventDefault()
    const found: FieldErrors<Field> = {
      name: values.name.trim().length < 2 ? 'Use at least 2 characters.' : undefined,
      website: checkUrl(values.website),
      country: checkCountry(values.country),
      timezone: checkRequired(values.timezone, 'Time zone'),
    }
    setErrors(found)
    if (hasErrors(found)) return
    setSaving(true)
    setFormError(null)
    try {
      await updateOrganization(organization.id, {
        name: values.name.trim(),
        description: optional(values.description),
        website: optional(values.website),
        industry: optional(values.industry),
        company_size: optional(values.company_size),
        country: optional(values.country)?.toUpperCase() ?? null,
        timezone: values.timezone.trim(),
      })
      await reload() // the name appears in the organization switcher
      notify('Organization settings saved.')
    } catch (error) {
      setErrors(apiFieldErrors(error))
      setFormError(getErrorMessage(error))
    } finally {
      setSaving(false)
    }
  }

  return (
    <form onSubmit={(event) => void submit(event)} noValidate className="space-y-4">
      {readOnly && <Alert tone="info">Only owners and admins can change organization settings.</Alert>}
      {formError && <Alert tone="error">{formError}</Alert>}
      <div className="grid gap-4 sm:grid-cols-2">
        <TextField label="Organization name" required {...field('name')} />
        <TextField label="Website" type="url" {...field('website')} />
        <TextField label="Industry" {...field('industry')} />
        <SelectField
          label="Company size"
          options={[{ value: '', label: 'Not set' }, ...COMPANY_SIZES.map((s) => ({ value: s, label: `${s} employees` }))]}
          {...field('company_size')}
        />
        <TextField label="Country" maxLength={2} hint="Two-letter ISO code" {...field('country')} />
        <TextField label="Time zone" hint="IANA name, e.g. UTC or Asia/Kolkata" {...field('timezone')} />
      </div>
      <TextAreaField label="Description" {...field('description')} />
      <p className="text-xs text-slate-500">URL slug: {organization.slug}</p>
      {!readOnly && (
        <div className="flex justify-end">
          <Button type="submit" loading={saving}>
            Save settings
          </Button>
        </div>
      )}
    </form>
  )
}

export function OrganizationSettings() {
  const { activeOrganization, can } = useAuth()
  const organizationId = activeOrganization?.organization_id ?? ''
  const fetcher = useCallback((signal: AbortSignal) => getOrganization(organizationId, signal), [organizationId])
  const { data, error, isLoading } = useApiQuery(fetcher)
  return (
    <Panel title="Organization">
      {error !== null && <ErrorState error={error} />}
      {isLoading && !data && <LoadingBlock />}
      {data && !isLoading && (
        <OrganizationForm key={data.updated_at} organization={data} readOnly={!can('organization:update')} />
      )}
    </Panel>
  )
}
