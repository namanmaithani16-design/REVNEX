import { Navigate, useNavigate } from 'react-router'

import { Button } from '../components/ui/Button'
import { useAuth } from '../hooks/useAuth'
import { AuthCard } from '../layouts/AuthLayout'
import { CreateOrganizationForm, MembershipList } from './settings/OrganizationsSettings'

/** Shown when a signed-in user has no active organization (e.g. they left their last one). */
export function OnboardingPage() {
  const { activeOrganization, memberships, logout } = useAuth()
  const navigate = useNavigate()
  if (activeOrganization) return <Navigate to="/" replace />
  const hasInvitations = memberships.some((m) => m.status === 'invited')

  return (
    <div className="space-y-6">
      <AuthCard
        title="Set up your workspace"
        description="REVNEX keeps each organization's data separate. Create one, or accept an invitation."
      >
        <div className="space-y-6">
          {hasInvitations && (
            <section>
              <h2 className="mb-2 text-sm font-semibold text-slate-200">Invitations</h2>
              <MembershipList />
            </section>
          )}
          <section>
            <h2 className="mb-2 text-sm font-semibold text-slate-200">Create an organization</h2>
            <CreateOrganizationForm
              onCreated={() => {
                void navigate('/', { replace: true })
              }}
            />
          </section>
        </div>
      </AuthCard>
      <div className="text-center">
        <Button variant="ghost" onClick={() => void logout()}>
          Sign out
        </Button>
      </div>
    </div>
  )
}
