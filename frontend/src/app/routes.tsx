import type { ComponentType } from 'react'
import type { RouteObject } from 'react-router'

import { RedirectIfAuthenticated, RequireAuth, RequireOrganization } from '../components/auth/RouteGuards'
import { RouteErrorPage } from '../components/RouteErrorPage'
import { LoadingBlock } from '../components/ui/Spinner'
import { AppLayout } from '../layouts/AppLayout'
import { AuthLayout } from '../layouts/AuthLayout'
import { ComingSoonPage } from '../pages/ComingSoonPage'
import { LoginPage } from '../pages/auth/LoginPage'
import { NotFoundPage } from '../pages/NotFoundPage'
import { OAuthCallbackPage } from '../pages/integrations/OAuthCallbackPage'
import { CommandCenterPage } from '../pages/CommandCenterPage'
import { NAV_ITEMS } from './navigation'

/**
 * Route-level code splitting (Sprint 5.3e). Pages load on first visit from
 * their own chunk; a module with several pages (e.g. CompanyPages) is ONE
 * chunk. EAGER on purpose: the Command Center (the landing page), Login (the
 * signed-out landing page), the OAuth callback (no flash during the provider
 * redirect), layouts, guards, Not Found and Coming Soon.
 *
 * A chunk that cannot be fetched (e.g. after a redeploy) is caught by the
 * `errorElement` next to it: `RouteErrorPage` offers a reload, inside the
 * layout, so navigation stays usable.
 */
function lazyPage<K extends string, M extends Record<K, ComponentType>>(load: () => Promise<M>, name: K) {
  return async () => ({ Component: (await load())[name] })
}

const companies = () => import('../pages/companies/CompanyPages')
const contacts = () => import('../pages/contacts/ContactPages')
const leads = () => import('../pages/leads/LeadPages')

/** Shown while a directly opened (or refreshed) lazy page is fetched for the first time. */
const initialLoading = <LoadingBlock label="Loading REVNEX…" />

export const routes: RouteObject[] = [
  {
    element: <AuthLayout />,
    errorElement: <RouteErrorPage />,
    hydrateFallbackElement: initialLoading,
    children: [
      {
        errorElement: <RouteErrorPage />,
        children: [
          // Signed-in users are sent on to the app from these two.
          {
            element: <RedirectIfAuthenticated />,
            children: [
              { path: 'login', element: <LoginPage /> },
              { path: 'register', lazy: lazyPage(() => import('../pages/auth/RegisterPage'), 'RegisterPage') },
            ],
          },
          // Reachable signed in or not (a reset link can be opened anywhere).
          {
            path: 'forgot-password',
            lazy: lazyPage(() => import('../pages/auth/ForgotPasswordPage'), 'ForgotPasswordPage'),
          },
          {
            path: 'reset-password',
            lazy: lazyPage(() => import('../pages/auth/ResetPasswordPage'), 'ResetPasswordPage'),
          },
          { path: 'dev/outbox', lazy: lazyPage(() => import('../pages/auth/DevOutboxPage'), 'DevOutboxPage') },
        ],
      },
    ],
  },
  {
    element: <RequireAuth />,
    errorElement: <RouteErrorPage />,
    hydrateFallbackElement: initialLoading,
    children: [
      {
        element: <AuthLayout />,
        children: [
          {
            errorElement: <RouteErrorPage />,
            children: [{ path: 'onboarding', lazy: lazyPage(() => import('../pages/OnboardingPage'), 'OnboardingPage') }],
          },
        ],
      },
      {
        element: <RequireOrganization />,
        children: [
          {
            path: '/',
            element: <AppLayout />,
            children: [
              {
                // Errors (including a failed page chunk) render INSIDE the app layout.
                errorElement: <RouteErrorPage />,
                children: [
                  { index: true, element: <CommandCenterPage /> },
                  { path: 'companies', lazy: lazyPage(() => import('../pages/companies/CompaniesPage'), 'CompaniesPage') },
                  { path: 'companies/new', lazy: lazyPage(companies, 'NewCompanyPage') },
                  { path: 'companies/:companyId', lazy: lazyPage(companies, 'CompanyDetailPage') },
                  { path: 'companies/:companyId/edit', lazy: lazyPage(companies, 'EditCompanyPage') },
                  { path: 'leads', lazy: lazyPage(leads, 'LeadsPage') },
                  { path: 'leads/new', lazy: lazyPage(leads, 'NewLeadPage') },
                  { path: 'leads/contacts', lazy: lazyPage(contacts, 'ContactsPage') },
                  { path: 'leads/contacts/new', lazy: lazyPage(contacts, 'NewContactPage') },
                  { path: 'leads/contacts/:contactId', lazy: lazyPage(contacts, 'ContactDetailPage') },
                  { path: 'leads/contacts/:contactId/edit', lazy: lazyPage(contacts, 'EditContactPage') },
                  { path: 'leads/:leadId', lazy: lazyPage(leads, 'LeadDetailPage') },
                  { path: 'leads/:leadId/edit', lazy: lazyPage(leads, 'EditLeadPage') },
                  {
                    path: 'activities',
                    lazy: lazyPage(() => import('../pages/activities/ActivitiesPage'), 'ActivitiesPage'),
                  },
                  { path: 'settings', lazy: lazyPage(() => import('../pages/settings/SettingsPage'), 'SettingsPage') },
                  {
                    path: 'integrations',
                    lazy: lazyPage(() => import('../pages/integrations/IntegrationsPage'), 'IntegrationsPage'),
                  },
                  { path: 'integrations/oauth/callback', element: <OAuthCallbackPage /> },
                  {
                    path: 'integrations/:connectionId',
                    lazy: lazyPage(() => import('../pages/integrations/IntegrationDetailPage'), 'IntegrationDetailPage'),
                  },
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
    ],
  },
]
