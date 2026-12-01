/** Test-only buying-signal fixtures (never used by production code). */
import type { BuyingSignal, Page } from '../types/api'

export function buyingSignal(overrides: Partial<BuyingSignal> = {}): BuyingSignal {
  return {
    id: 's1',
    organization_id: 'org-1',
    company_id: 'c1',
    company_name: 'Acme',
    opportunity_id: null,
    opportunity_name: null,
    source: 'manual',
    signal_type: 'budget_confirmed',
    model_version: null,
    severity: 'high',
    confidence: 'medium',
    status: 'active',
    effective_status: 'active',
    is_expired: false,
    reason: 'CFO confirmed the 2027 budget',
    evidence: {},
    evidence_url: null,
    observed_at: '2026-11-28T10:00:00Z',
    expires_at: '2027-02-26T10:00:00Z',
    status_changed_at: null,
    status_changed_by_user_id: null,
    status_reason: null,
    created_by_user_id: 'user-1',
    last_observed_at: null,
    created_at: '2026-11-28T10:00:00Z',
    updated_at: '2026-11-28T10:00:00Z',
    ...overrides,
  }
}

export function signalPage(items: BuyingSignal[], total = items.length, page = 1): Page<BuyingSignal> {
  return { items, total, page, page_size: 10 }
}
