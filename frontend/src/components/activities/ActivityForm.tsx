import { useCallback, useState, type SyntheticEvent } from 'react'

import { useApiQuery } from '../../hooks/useApiQuery'
import { useAuth } from '../../hooks/useAuth'
import { useCompanyOptions } from '../../hooks/useCompanyOptions'
import { useMembers } from '../../hooks/useMembers'
import {
  ACTIVITY_TYPES,
  DIRECTION_OPTIONS,
  allowsDirection,
  allowsDuration,
  fromLocalInput,
  toLocalInput,
} from '../../lib/activityLabels'
import { apiFieldErrors, checkRequired, hasErrors, optional, type FieldErrors } from '../../lib/forms'
import { fullName } from '../../lib/labels'
import { createActivity, updateActivity, type ActivityInput } from '../../services/activityService'
import { getErrorMessage } from '../../services/apiClient'
import { listContacts, listLeads } from '../../services/crmService'
import type { Activity, ActivityDirection, ActivityType } from '../../types/api'
import { Alert } from '../ui/Alert'
import { Button } from '../ui/Button'
import { SelectField, TextAreaField, TextField } from '../ui/Field'

/** Links set by the page the form is on (e.g. the company being viewed). */
export type ActivityLinks = Partial<Record<'company_id' | 'contact_id' | 'lead_id' | 'opportunity_id', string>>

type Field =
  | 'activity_type'
  | 'title'
  | 'description'
  | 'occurred_at'
  | 'direction'
  | 'duration_minutes'
  | 'owner_user_id'
  | 'company_id'
  | 'contact_id'
  | 'lead_id'

const PICKER_LIMIT = 100

interface ActivityFormProps {
  activity?: Activity
  /** When set, these links are fixed and their pickers are hidden. */
  fixedLinks?: ActivityLinks | undefined
  onSaved: (activity: Activity) => void
  onCancel: () => void
}

export function ActivityForm({ activity, fixedLinks, onSaved, onCancel }: ActivityFormProps) {
  const { user, can } = useAuth()
  const members = useMembers()
  const showPickers = !fixedLinks
  const [values, setValues] = useState<Record<Field, string>>({
    activity_type: activity?.activity_type ?? 'call',
    title: activity?.title ?? '',
    description: activity?.description ?? '',
    occurred_at: toLocalInput(activity?.occurred_at ?? new Date().toISOString()),
    direction: activity?.direction ?? '',
    duration_minutes: activity?.duration_minutes == null ? '' : String(activity.duration_minutes),
    owner_user_id: activity ? (activity.owner_user_id ?? '') : (user?.id ?? ''),
    company_id: activity?.company_id ?? '',
    contact_id: activity?.contact_id ?? '',
    lead_id: activity?.lead_id ?? '',
  })
  const [errors, setErrors] = useState<FieldErrors<Field>>({})
  const [formError, setFormError] = useState<string | null>(null)
  const [submitting, setSubmitting] = useState(false)

  const type = values.activity_type as ActivityType
  const field = (name: Field) => ({
    value: values[name],
    onChange: (value: string) => {
      setValues((current) => ({ ...current, [name]: value }))
    },
    error: errors[name],
  })

  // Only managers and above may assign activities to other people.
  const ownerOptions = [
    { value: '', label: 'Unassigned' },
    ...(members.data ?? [])
      .filter((m) => m.status === 'active' && (can('records:assign') || m.user_id === user?.id))
      .map((m) => ({ value: m.user_id, label: fullName(m) })),
  ]

  function validate(): FieldErrors<Field> {
    const found: FieldErrors<Field> = {
      title: checkRequired(values.title, 'Title'),
      occurred_at: values.occurred_at ? undefined : 'Date and time is required.',
    }
    if (allowsDuration(type) && values.duration_minutes !== '') {
      const minutes = Number(values.duration_minutes)
      if (!Number.isInteger(minutes) || minutes < 0 || minutes > 1440) {
        found.duration_minutes = 'Enter whole minutes between 0 and 1440.'
      }
    }
    return found
  }

  async function submit(event: SyntheticEvent) {
    event.preventDefault()
    const found = validate()
    setErrors(found)
    if (hasErrors(found)) return
    const input: ActivityInput = {
      activity_type: type,
      title: values.title.trim(),
      description: optional(values.description),
      occurred_at: fromLocalInput(values.occurred_at),
      // Details that do not apply to the type are cleared, never sent stale.
      direction: allowsDirection(type) && values.direction ? (values.direction as ActivityDirection) : null,
      duration_minutes:
        allowsDuration(type) && values.duration_minutes !== '' ? Number(values.duration_minutes) : null,
      owner_user_id: values.owner_user_id || null,
    }
    if (fixedLinks && !activity) {
      Object.assign(input, fixedLinks) // the company is inferred by the server
    } else if (showPickers) {
      input.contact_id = values.contact_id || null
      input.lead_id = values.lead_id || null
      // Omitted on create when empty, so the server can infer it from the links.
      if (values.company_id || activity) input.company_id = values.company_id || null
    }
    setSubmitting(true)
    setFormError(null)
    try {
      const saved = activity ? await updateActivity(activity.id, input) : await createActivity(input)
      onSaved(saved)
    } catch (caught) {
      setErrors(apiFieldErrors(caught))
      setFormError(getErrorMessage(caught))
    } finally {
      setSubmitting(false)
    }
  }

  return (
    <form onSubmit={(event) => void submit(event)} noValidate className="space-y-4" aria-label="Activity form">
      {formError && <Alert tone="error">{formError}</Alert>}
      <div className="grid gap-4 sm:grid-cols-2">
        <SelectField label="Type" options={ACTIVITY_TYPES} {...field('activity_type')} />
        <TextField label="Date and time" type="datetime-local" required {...field('occurred_at')} />
      </div>
      <TextField label="Title" required maxLength={200} {...field('title')} />
      <TextAreaField label="Description" rows={3} maxLength={10000} {...field('description')} />
      {(allowsDirection(type) || allowsDuration(type)) && (
        <div className="grid gap-4 sm:grid-cols-2">
          {allowsDirection(type) && (
            <SelectField label="Direction" options={DIRECTION_OPTIONS} {...field('direction')} />
          )}
          {allowsDuration(type) && (
            <TextField label="Duration (minutes)" type="number" min={0} max={1440} {...field('duration_minutes')} />
          )}
        </div>
      )}
      <SelectField label="Owner" options={ownerOptions} {...field('owner_user_id')} />
      {showPickers && <LinkPickers field={field} />}
      <div className="flex gap-2">
        <Button type="submit" loading={submitting}>
          {activity ? 'Save activity' : 'Log activity'}
        </Button>
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  )
}

type FieldProps = (name: Field) => { value: string; onChange: (value: string) => void; error: string | undefined }

/** Company / contact / lead pickers (the first 100 of each, like other forms).
 * Mounted only where links are chosen, so detail pages load nothing extra. */
function LinkPickers({ field }: { field: FieldProps }) {
  const companies = useCompanyOptions()
  const contacts = useApiQuery(
    useCallback(
      (signal: AbortSignal) => listContacts({ page_size: PICKER_LIMIT, sort: 'last_name' }, signal),
      [],
    ),
  )
  const leads = useApiQuery(
    useCallback((signal: AbortSignal) => listLeads({ page_size: PICKER_LIMIT }, signal), []),
  )
  return (
    <div className="grid gap-4 sm:grid-cols-3">
      <SelectField label="Company" options={companies.options} {...field('company_id')} />
      <SelectField
        label="Contact"
        options={[
          { value: '', label: 'No contact' },
          ...(contacts.data?.items ?? []).map((c) => ({ value: c.id, label: fullName(c) })),
        ]}
        {...field('contact_id')}
      />
      <SelectField
        label="Lead"
        options={[
          { value: '', label: 'No lead' },
          ...(leads.data?.items ?? []).map((l) => ({ value: l.id, label: fullName(l) })),
        ]}
        {...field('lead_id')}
      />
    </div>
  )
}
