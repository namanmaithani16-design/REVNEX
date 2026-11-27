import { useSearchParams } from 'react-router'

import { PageHeader } from '../../components/PageHeader'
import { AccountSettings } from './AccountSettings'
import { MembersSettings } from './MembersSettings'
import { OrganizationSettings } from './OrganizationSettings'
import { OrganizationsSettings } from './OrganizationsSettings'

const TABS = [
  { key: 'organization', label: 'Organization' },
  { key: 'members', label: 'Members & roles' },
  { key: 'account', label: 'Account' },
  { key: 'organizations', label: 'Organizations' },
] as const

type TabKey = (typeof TABS)[number]['key']

export function SettingsPage() {
  const [searchParams, setSearchParams] = useSearchParams()
  const requested = searchParams.get('tab')
  const tab: TabKey = TABS.some((t) => t.key === requested) ? (requested as TabKey) : 'organization'

  return (
    <>
      <PageHeader title="Settings" description="Organization, members, roles and your account." />
      <div role="tablist" aria-label="Settings sections" className="mb-6 flex flex-wrap gap-1 border-b border-navy-700">
        {TABS.map((t) => (
          <button
            key={t.key}
            type="button"
            role="tab"
            aria-selected={tab === t.key}
            onClick={() => {
              setSearchParams({ tab: t.key })
            }}
            className={`-mb-px border-b-2 px-4 py-2 text-sm font-medium ${
              tab === t.key ? 'border-blue-400 text-white' : 'border-transparent text-slate-400 hover:text-slate-200'
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>
      <div role="tabpanel">
        {tab === 'organization' && <OrganizationSettings />}
        {tab === 'members' && <MembersSettings />}
        {tab === 'account' && <AccountSettings />}
        {tab === 'organizations' && <OrganizationsSettings />}
      </div>
    </>
  )
}
