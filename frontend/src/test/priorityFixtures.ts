/** Test-only priority fixtures (never used by production code). */
import { ACTION_CATEGORY_CODES, ACTION_CATEGORY_ORDER } from '../lib/actionLabels'
import type {
  CompanyListItem,
  NextAction,
  NextActionsPage,
  OpportunityListItem,
  Page,
  PriorityFreshness,
  StoredCompanyPriority,
} from '../types/api'

export function storedPriority(
  freshness: PriorityFreshness = 'current',
  overrides: Partial<StoredCompanyPriority> = {},
): StoredCompanyPriority {
  const withMetrics = freshness === 'current' || freshness === 'dirty' || freshness === 'expired'
  return {
    freshness,
    refresh_failing: false,
    evaluated_at: withMetrics ? '2026-12-01T00:00:00Z' : null,
    valid_until: withMetrics ? '2026-12-02T00:00:00Z' : null,
    tier: withMetrics ? 'P1' : null,
    urgency: withMetrics ? 'now' : null,
    importance: withMetrics ? 'high' : null,
    confidence: withMetrics ? 'high' : null,
    engagement_level: withMetrics ? 'medium' : null,
    engagement_score: withMetrics ? 62 : null,
    ...overrides,
  }
}

export function companyItem(id: string, name: string, overrides: Partial<CompanyListItem> = {}): CompanyListItem {
  return {
    id,
    organization_id: 'org-1',
    name,
    domain: null,
    website: null,
    industry: null,
    employee_count: null,
    annual_revenue: null,
    annual_revenue_currency: 'USD',
    country: null,
    state: null,
    city: null,
    description: null,
    linkedin_url: null,
    lifecycle_stage: 'customer',
    owner_user_id: null,
    created_by_user_id: null,
    created_at: '2026-11-01T00:00:00Z',
    updated_at: '2026-11-01T00:00:00Z',
    priority: storedPriority(),
    ...overrides,
  }
}

export function dealItem(id: string, name: string, overrides: Partial<OpportunityListItem> = {}): OpportunityListItem {
  return {
    id,
    organization_id: 'org-1',
    name,
    company_id: 'c1',
    contact_id: null,
    owner_user_id: null,
    stage: 'Proposal',
    pipeline: 'Sales',
    status: 'open',
    amount: '13000.00',
    currency: 'USD',
    probability: '80.00',
    expected_close_date: '2099-01-31',
    actual_close_date: null,
    description: null,
    source: 'manual',
    integration_connection_id: null,
    created_by_user_id: null,
    external_created_at: null,
    change_revision: 1,
    created_at: '2026-11-01T00:00:00Z',
    updated_at: '2026-11-01T00:00:00Z',
    priority: storedPriority(),
    ...overrides,
  }
}

export function pageOf<T>(items: T[], total = items.length): Page<T> {
  return { items, total, page: 1, page_size: 8 }
}

export function nextAction(
  code: string,
  entityType: 'company' | 'opportunity',
  entityId: string,
  text: string,
  freshness: 'current' | 'dirty' | 'expired' = 'current',
  overrides: Partial<NextAction> = {},
): NextAction {
  // The real category of the code (the same copy the UI filters with).
  const category = ACTION_CATEGORY_ORDER.find((name) => ACTION_CATEGORY_CODES[name].includes(code)) ?? 'deal_hygiene'
  return {
    id: `${code}:${entityType}:${entityId}`,
    code,
    category,
    entity_type: entityType,
    entity_id: entityId,
    company_id: entityType === 'company' ? entityId : 'c1',
    company_name: null,
    opportunity_name: null,
    text,
    reason: 'because',
    evidence: [],
    suggestion_only: true,
    source: {
      type: 'company',
      tier: 'P1',
      urgency: 'now',
      freshness,
      refresh_failing: false,
      evaluated_at: '2026-12-01T00:00:00Z',
      valid_until: '2026-12-02T00:00:00Z',
    },
    ...overrides,
  }
}

export function actionsPageOf(items: NextAction[], total = items.length): NextActionsPage {
  return { items, total, page: 1, page_size: 100, not_computed: 0 }
}
