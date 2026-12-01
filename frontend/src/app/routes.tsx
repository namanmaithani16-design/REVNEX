import type { RouteObject } from 'react-router'

import { RedirectIfAuthenticated, RequireAuth, RequireOrganization } from '../components/auth/RouteGuards'
import { AppLayout } from '../layouts/AppLayout'
import { AuthLayout } from '../layouts/AuthLayout'
import { ActivitiesPage } from '../pages/activities/ActivitiesPage'
import { ComingSoonPage } from '../pages/ComingSoonPage'
import { CompaniesPage } from '../pages/companies/CompaniesPage'
import { CompanyDetailPage, EditCompanyPage, NewCompanyPage } from '../pages/companies/CompanyPages'
import {
  ContactDetailPage,
  ContactsPage,
  EditContactPage,
  NewContactPage,
} from '../pages/contacts/ContactPages'
import { DevOutboxPage } from '../pages/auth/DevOutboxPage'
import { ForgotPasswordPage } from '../pages/auth/ForgotPasswordPage'
import { LoginPage } from '../pages/auth/LoginPage'
import { RegisterPage } from '../pages/auth/RegisterPage'
import { ResetPasswordPage } from '../pages/auth/ResetPasswordPage'
import { EditLeadPage, LeadDetailPage, LeadsPage, NewLeadPage } from '../pages/leads/LeadPages'
import { NotFoundPage } from '../pages/NotFoundPage'
import { IntegrationDetailPage } from '../pages/integrations/IntegrationDetailPage'
import { IntegrationsPage } from '../pages/integrations/IntegrationsPage'
import { OAuthCallbackPage } from '../pages/integrations/OAuthCallbackPage'
import { OnboardingPage } from '../pages/OnboardingPage'
import { CommandCenterPage } from '../pages/CommandCenterPage'
import { SettingsPage } from '../pages/settings/SettingsPage'
import { NAV_ITEMS } from './navigation'

export const routes: RouteObject[] = [
  {
    element: <AuthLayout />,
    children: [
      // Signed-in users are sent on to the app from these two.
      {
        element: <RedirectIfAuthenticated />,
        children: [
          { path: 'login', element: <LoginPage /> },
          { path: 'register', element: <RegisterPage /> },
        ],
      },
      // Reachable signed in or not (a reset link can be opened anywhere).
      { path: 'forgot-password', element: <ForgotPasswordPage /> },
      { path: 'reset-password', element: <ResetPasswordPage /> },
      { path: 'dev/outbox', element: <DevOutboxPage /> },
    ],
  },
  {
    element: <RequireAuth />,
    children: [
      {
        element: <AuthLayout />,
        children: [{ path: 'onboarding', element: <OnboardingPage /> }],
      },
      {
        element: <RequireOrganization />,
        children: [
          {
            path: '/',
            element: <AppLayout />,
            children: [
              { index: true, element: <CommandCenterPage /> },
              { path: 'companies', element: <CompaniesPage /> },
              { path: 'companies/new', element: <NewCompanyPage /> },
              { path: 'companies/:companyId', element: <CompanyDetailPage /> },
              { path: 'companies/:companyId/edit', element: <EditCompanyPage /> },
              { path: 'leads', element: <LeadsPage /> },
              { path: 'leads/new', element: <NewLeadPage /> },
              { path: 'leads/contacts', element: <ContactsPage /> },
              { path: 'leads/contacts/new', element: <NewContactPage /> },
              { path: 'leads/contacts/:contactId', element: <ContactDetailPage /> },
              { path: 'leads/contacts/:contactId/edit', element: <EditContactPage /> },
              { path: 'leads/:leadId', element: <LeadDetailPage /> },
              { path: 'leads/:leadId/edit', element: <EditLeadPage /> },
              { path: 'activities', element: <ActivitiesPage /> },
              { path: 'settings', element: <SettingsPage /> },
              { path: 'integrations', element: <IntegrationsPage /> },
              { path: 'integrations/oauth/callback', element: <OAuthCallbackPage /> },
              { path: 'integrations/:connectionId', element: <IntegrationDetailPage /> },
              // Sections not built yet show an honest "coming soon" page.
              ...NAV_ITEMS.filter((item) => !item.available).map((item) => ({
                path: item.path.replace(/^\//, ''),
                element: <ComingSoonPage item={item} />,
              })),
              { path: '*', element: <NotFoundPage /> },
            ],
          },
        ],
      },
    ],
  },
]
