import { useCallback, useState, type SyntheticEvent } from 'react'

import { useApiQuery } from '../../hooks/useApiQuery'
import { fromLocalInput, toLocalInput } from '../../lib/activityLabels'
import { apiFieldErrors, checkRequired, checkUrl, hasErrors, optional, type FieldErrors } from '../../lib/forms'
import { LEVELS, SIGNAL_TYPES } from '../../lib/signalLabels'
import { getErrorMessage } from '../../services/apiClient'
import { listCompanyOpportunities } from '../../services/opportunityService'
import { createSignal } from '../../services/signalService'
import type { BuyingSignal, SignalLevel, SignalType } from '../../types/api'
import { Alert } from '../ui/Alert'
import { Button } from '../ui/Button'
import { SelectField, TextAreaField, TextField } from '../ui/Field'

type Field = 'signal_type' | 'reason' | 'severity' | 'confidence' | 'observed_at' | 'evidence_url' | 'opportunity_id'

export const REASON_MAX = 500

/** Record a MANUAL buying signal for one company. Signals cannot be edited later. */
export function SignalForm({
  companyId,
  onSaved,
  onCancel,
}: {
  companyId: string
  onSaved: (signal: BuyingSignal) => void
  onCancel: () => void
}) {
  const opportunities = useApiQuery(
    useCallback((signal: AbortSignal) => listCompanyOpportunities(companyId, signal), [companyId]),
  )
  const [values, setValues] = useState<Record<Field, string>>({
    signal_type: 'budget_confirmed',
    reason: '',
    severity: 'medium',
    confidence: 'medium',
    observed_at: toLocalInput(new Date().toISOString()),
    evidence_url: '',
    opportunity_id: '',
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

  function validate(): FieldErrors<Field> {
    const found: FieldErrors<Field> = {
      reason: checkRequired(values.reason, 'Reason'),
      evidence_url: checkUrl(values.evidence_url),
      observed_at: values.observed_at ? undefined : 'Observed date and time is required.',
    }
    if (!found.reason && values.reason.trim().length > REASON_MAX) {
      found.reason = `Keep the reason under ${String(REASON_MAX)} characters.`
    }
    if (!found.observed_at && new Date(values.observed_at).getTime() > Date.now() + 5 * 60_000) {
      found.observed_at = 'A signal cannot be observed in the future.'
    }
    return found
  }

  async function submit(event: SyntheticEvent) {
    event.preventDefault()
    const found = validate()
    setErrors(found)
    if (hasErrors(found)) return
    setSubmitting(true)
    setFormError(null)
    try {
      const saved = await createSignal(companyId, {
        signal_type: values.signal_type as SignalType,
        reason: values.reason.trim(),
        severity: values.severity as SignalLevel,
        confidence: values.confidence as SignalLevel,
        observed_at: fromLocalInput(values.observed_at),
        evidence_url: optional(values.evidence_url),
        opportunity_id: values.opportunity_id || null,
      })
      onSaved(saved)
    } catch (caught) {
      setErrors(apiFieldErrors(caught))
      setFormError(getErrorMessage(caught))
    } finally {
      setSubmitting(false)
    }
  }

  const opportunityOptions = [
    { value: '', label: 'None' },
    ...(opportunities.data?.items ?? []).map((opportunity) => ({ value: opportunity.id, label: opportunity.name })),
  ]

  return (
    <form onSubmit={(event) => void submit(event)} noValidate className="space-y-4" aria-label="Buying signal form">
      {formError && <Alert tone="error">{formError}</Alert>}
      <div className="grid gap-4 sm:grid-cols-2">
        <SelectField label="Signal type" options={SIGNAL_TYPES} {...field('signal_type')} />
        <TextField label="Observed" type="datetime-local" required {...field('observed_at')} />
      </div>
      <TextAreaField label="Reason" required rows={3} maxLength={REASON_MAX} {...field('reason')} />
      <div className="grid gap-4 sm:grid-cols-2">
        <SelectField label="Severity" options={LEVELS} {...field('severity')} />
        <SelectField label="Confidence" options={LEVELS} {...field('confidence')} />
      </div>
      <TextField label="Evidence link" type="url" placeholder="https://…" maxLength={2048} {...field('evidence_url')} />
      <SelectField label="Opportunity" options={opportunityOptions} {...field('opportunity_id')} />
      <p className="text-xs text-slate-500">
        A signal cannot be edited after it is saved. If it turns out to be wrong, dismiss it and record a new one.
      </p>
      <div className="flex gap-2">
        <Button type="submit" loading={submitting}>
          Save signal
        </Button>
        <Button variant="secondary" onClick={onCancel}>
          Cancel
        </Button>
      </div>
    </form>
  )
}
