import { Building2 } from 'lucide-react'

import { TopCompanies } from '../revenue/RevenuePanel'
import { Panel } from '../ui/Panel'

const NO_PERIOD = {} // open pipeline is never period-filtered

/** Top companies by OPEN pipeline in one currency (reuses the Revenue panel's list). */
export function TopCompaniesPanel({ currency }: { currency: string }) {
  return (
    <Panel headingLevel={3} title="Top companies by open pipeline" icon={Building2}>
      <TopCompanies currency={currency} filters={NO_PERIOD} />
    </Panel>
  )
}
