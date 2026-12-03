import {
  BarChart3,
  Bot,
  Building2,
  CalendarClock,
  Cable,
  CalendarCheck,
  CircleUserRound,
  KanbanSquare,
  LayoutDashboard,
  Settings,
  ShieldAlert,
  Users,
  Workflow,
  type LucideIcon,
} from 'lucide-react'

export interface NavItem {
  key: string
  label: string
  path: string
  icon: LucideIcon
  /** True only when the screen is implemented (its route is defined in routes.tsx). */
  available: boolean
  /** Sprint in docs/roadmap.md where this screen is planned. */
  plannedSprint: number
  description: string
}

export interface NavGroup {
  label: string
  items: readonly NavItem[]
}

/** Single source of truth for the sidebar and the routes. */
export const NAV_GROUPS: readonly NavGroup[] = [
  {
    label: 'Revenue',
    items: [
      {
        key: 'overview',
        label: 'Command Center',
        path: '/',
        icon: LayoutDashboard,
        available: true,
        plannedSprint: 1,
        description: 'Revenue, priorities, next actions and buying signals at a glance.',
      },
      {
        key: 'companies',
        label: 'Companies',
        path: '/companies',
        icon: Building2,
        available: true,
        plannedSprint: 2,
        description: 'Accounts you sell to, with firmographics and ownership.',
      },
      {
        key: 'leads-contacts',
        label: 'Leads & Contacts',
        path: '/leads',
        icon: Users,
        available: true,
        plannedSprint: 2,
        description: 'People at those companies, from first touch through qualification.',
      },
      {
        key: 'activities',
        label: 'Activities',
        path: '/activities',
        icon: CalendarCheck,
        available: true,
        plannedSprint: 4,
        description: 'Calls, meetings, emails and notes with your customers, newest first.',
      },
      {
        key: 'pipeline',
        label: 'Sales Pipeline',
        path: '/pipeline',
        icon: KanbanSquare,
        available: false,
        plannedSprint: 4,
        description: 'Opportunities by stage, with deal intelligence and forecasting.',
      },
      {
        key: 'customer-360',
        label: 'Customer 360',
        path: '/customer-360',
        icon: CircleUserRound,
        available: false,
        plannedSprint: 6,
        description: 'One unified timeline of every interaction with a customer.',
      },
    ],
  },
  {
    label: 'Intelligence',
    items: [
      {
        key: 'integrations',
        label: 'Data & Integrations',
        path: '/integrations',
        icon: Cable,
        available: true,
        plannedSprint: 3,
        description: 'Connect CRM, email, billing, support and product analytics sources.',
      },
      {
        key: 'ai-agents',
        label: 'AI Agents',
        path: '/ai-agents',
        icon: Bot,
        available: false,
        plannedSprint: 7,
        description: 'Research and outreach agents with human-in-the-loop approval.',
      },
      {
        key: 'workflows',
        label: 'Automation Workflows',
        path: '/workflows',
        icon: Workflow,
        available: false,
        plannedSprint: 8,
        description: 'Event-driven automations across the customer lifecycle.',
      },
    ],
  },
  {
    label: 'Retention',
    items: [
      {
        key: 'customer-risk',
        label: 'Customer Risk',
        path: '/customer-risk',
        icon: ShieldAlert,
        available: false,
        plannedSprint: 9,
        description: 'Customer health scores and early churn-risk signals.',
      },
      {
        key: 'renewals',
        label: 'Renewals',
        path: '/renewals',
        icon: CalendarClock,
        available: false,
        plannedSprint: 9,
        description: 'Upcoming renewals, expansion opportunities and renewal risk.',
      },
    ],
  },
  {
    label: 'Insights',
    items: [
      {
        key: 'analytics',
        label: 'Analytics & Reports',
        path: '/analytics',
        icon: BarChart3,
        available: false,
        plannedSprint: 10,
        description: 'Revenue analytics, funnel conversion and team reports.',
      },
    ],
  },
  {
    label: 'Workspace',
    items: [
      {
        key: 'settings',
        label: 'Settings',
        path: '/settings',
        icon: Settings,
        available: true,
        plannedSprint: 2,
        description: 'Organization, members, roles and account settings.',
      },
    ],
  },
]

export const NAV_ITEMS: readonly NavItem[] = NAV_GROUPS.flatMap((group) => group.items)
