import { useEffect, useId, useState } from 'react'

import { Alert } from '../../components/ui/Alert'
import { Button } from '../../components/ui/Button'
import { SelectField, TextField } from '../../components/ui/Field'
import { useAuth } from '../../hooks/useAuth'
import { useCompanyOptions } from '../../hooks/useCompanyOptions'
import { checkDomain, checkRequired, optional } from '../../lib/forms'
import { fullName } from '../../lib/labels'
import { getApiError, getErrorMessage } from '../../services/apiClient'
import { convertLead } from '../../services/crmService'
import type { Lead, LeadConvertInput, LeadConvertResponse } from '../../types/api'

type CompanyMode = 'keep' | 'existing' | 'create'

interface Props {
  lead: Lead
  onClose: () => void
  onConverted: (result: LeadConvertResponse) => void
}

function emailDomain(email: string | null): string {
  const domain = email?.split('@')[1] ?? ''
  // Free-mail domains are not company domains.
  return /^(gmail|yahoo|outlook|hotmail|icloud|proton)\./i.test(domain) ? '' : domain
}

/**
 * Lead conversion, step by step. Nothing is merged silently: if the API finds
 * an existing contact or company that matches, it answers 409 with that
 * record's id, and the user chooses to link it.
 */
export function ConvertLeadDialog({ lead, onClose, onConverted }: Props) {
  const titleId = useId()
  const { can } = useAuth()
  const companies = useCompanyOptions()
  const [companyMode, setCompanyMode] = useState<CompanyMode>('keep')
  const [companyId, setCompanyId] = useState(lead.company_id ?? '')
  const [companyName, setCompanyName] = useState(lead.company_name ?? '')
  const [companyDomain, setCompanyDomain] = useState(emailDomain(lead.email))
  const [existingContactId, setExistingContactId] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [fieldError, setFieldError] = useState<string | undefined>()
  const [busy, setBusy] = useState(false)

  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !busy) onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => {
      window.removeEventListener('keydown', onKey)
    }
  }, [busy, onClose])

  async function submit() {
    const input: LeadConvertInput = {}
    if (existingContactId) input.contact_id = existingContactId
    if (companyMode === 'existing') {
      if (!companyId) {
        setFieldError('Choose a company.')
        return
      }
      input.company_id = companyId
    }
    if (companyMode === 'create') {
      const problem = checkRequired(companyName, 'Company name') ?? checkDomain(companyDomain)
      setFieldError(problem)
      if (problem) return
      const domain = optional(companyDomain)
      input.create_company = { name: companyName.trim(), ...(domain ? { domain } : {}) }
    }
    setBusy(true)
    setError(null)
    try {
      onConverted(await convertLead(lead.id, input))
    } catch (caught) {
      const apiError = getApiError(caught)
      const details = (apiError?.details ?? {}) as Record<string, string>
      if (apiError?.code === 'duplicate_contact_email' && details.existing_contact_id) {
        setExistingContactId(details.existing_contact_id)
        setError(
          'A contact with this email already exists. Convert again to link the lead to that existing contact instead of creating a duplicate.',
        )
      } else if (apiError?.code === 'duplicate_company_domain' && details.existing_company_id) {
        setCompanyMode('existing')
        setCompanyId(details.existing_company_id)
        setError('A company with this domain already exists. It has been selected; convert again to link it.')
      } else {
        setError(getErrorMessage(caught))
      }
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/60 p-4 backdrop-blur-sm">
      <div
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className="w-full max-w-lg rounded-xl border border-navy-600 bg-navy-900 p-6 shadow-2xl shadow-black/50"
      >
        <h2 id={titleId} className="text-lg font-semibold text-white">
          Convert {fullName(lead)}
        </h2>
        <p className="mt-1 text-sm text-slate-400">
          The lead is kept and marked converted. Everything below happens in one step: if any part
          fails, nothing is changed.
        </p>

        <div className="mt-5 space-y-4">
          {error && <Alert tone="error">{error}</Alert>}
          <fieldset className="space-y-2">
            <legend className="mb-1 text-sm font-medium text-slate-300">Contact</legend>
            <p className="text-sm text-slate-400">
              {existingContactId
                ? 'Link to the existing contact with the same email.'
                : 'Create a new contact from this lead’s details.'}
            </p>
          </fieldset>
          <fieldset className="space-y-2">
            <legend className="mb-1 text-sm font-medium text-slate-300">Company</legend>
            {(['keep', 'existing', 'create'] as const).map((mode) => {
              if (mode === 'create' && !can('companies:create')) return null
              const labels: Record<CompanyMode, string> = {
                keep: lead.company_id ? 'Keep the linked company' : 'No company',
                existing: 'Link an existing company',
                create: 'Create a new company',
              }
              return (
                <label key={mode} className="flex items-center gap-2 text-sm text-slate-300">
                  <input
                    type="radio"
                    name="company-mode"
                    value={mode}
                    checked={companyMode === mode}
                    onChange={() => {
                      setCompanyMode(mode)
                      setFieldError(undefined)
                    }}
                  />
                  {labels[mode]}
                </label>
              )
            })}
            {companyMode === 'existing' && (
              <SelectField
                label="Company"
                value={companyId}
                onChange={setCompanyId}
                options={[{ value: '', label: 'Choose a company' }, ...companies.options.slice(1)]}
                error={fieldError}
              />
            )}
            {companyMode === 'create' && (
              <div className="grid gap-3 sm:grid-cols-2">
                <TextField label="Company name" value={companyName} onChange={setCompanyName} error={fieldError} />
                <TextField label="Domain" value={companyDomain} onChange={setCompanyDomain} placeholder="acme.com" />
              </div>
            )}
          </fieldset>
        </div>

        <div className="mt-6 flex justify-end gap-3">
          <Button variant="secondary" onClick={onClose} disabled={busy} autoFocus>
            Cancel
          </Button>
          <Button onClick={() => void submit()} loading={busy}>
            Convert lead
          </Button>
        </div>
      </div>
    </div>
  )
}
