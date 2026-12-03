import { Building } from 'lucide-react'
import { useId } from 'react'
import { useNavigate } from 'react-router'

import { useAuth } from '../../hooks/useAuth'
import { labelOf, ROLES } from '../../lib/labels'

/**
 * Switch the organization the app works in. Only ACTIVE memberships are
 * listed; the chosen id is sent as X-Organization-ID and verified by the API.
 */
export function OrganizationSwitcher() {
  const { activeMemberships, activeOrganization, selectOrganization } = useAuth()
  const navigate = useNavigate()
  const id = useId()
  if (!activeOrganization) return null

  return (
    // min-w-0: on narrow phones the picker shrinks (its text is cut) instead of pushing
    // the user menu off the screen.
    <div className="flex min-w-0 items-center gap-2">
      <Building aria-hidden="true" className="size-4 shrink-0 text-slate-500" />
      <label htmlFor={id} className="sr-only">
        Organization
      </label>
      <select
        id={id}
        value={activeOrganization.organization_id}
        onChange={(event) => {
          selectOrganization(event.target.value)
          // Record ids belong to one organization, so go back to a neutral page.
          void navigate('/')
        }}
        className="max-w-[14rem] min-w-0 truncate rounded-lg border border-navy-600 bg-navy-900 px-2 py-1.5 text-sm text-slate-200 focus:border-blue-400 focus:outline-none"
      >
        {activeMemberships.map((membership) => (
          <option key={membership.organization_id} value={membership.organization_id}>
            {membership.organization_name} ({labelOf(ROLES, membership.role)})
          </option>
        ))}
      </select>
    </div>
  )
}
