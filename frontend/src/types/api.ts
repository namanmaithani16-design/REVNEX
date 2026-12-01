/** TypeScript mirrors of the backend schemas (backend/app/modules/<module>/schemas.py). */

export interface Page<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

export interface MessageResponse {
  message: string
}

// --- identity -----------------------------------------------------------------

export interface User {
  id: string
  email: string
  first_name: string
  last_name: string
  is_active: boolean
  is_verified: boolean
  created_at: string
  last_login_at: string | null
}

export interface AuthTokenResponse {
  access_token: string
  token_type: 'bearer'
  expires_in: number
  user: User
}

export type OrganizationRole = 'owner' | 'admin' | 'manager' | 'member'
export type MembershipStatus = 'active' | 'invited' | 'suspended'

export interface MembershipSummary {
  membership_id: string
  organization_id: string
  organization_name: string
  organization_slug: string
  role: OrganizationRole
  status: MembershipStatus
  permissions: string[]
}

export interface MeResponse {
  user: User
  memberships: MembershipSummary[]
}

export type EmailDelivery = 'disabled' | 'dev_outbox'

export interface ForgotPasswordResponse {
  message: string
  delivery: EmailDelivery
}

export interface OutboxMessage {
  to: string
  subject: string
  body: string
  created_at: string
}

/** One signed-in device (GET /auth/sessions). Never contains tokens. */
export interface AuthSessionInfo {
  id: string
  created_at: string
  last_used_at: string | null
  expires_at: string
  user_agent: string | null
  current: boolean
}

export interface RegisterInput {
  email: string
  password: string
  first_name: string
  last_name: string
  organization_name: string
}

// --- organizations ----------------------------------------------------------------

export interface Organization {
  id: string
  name: string
  slug: string
  description: string | null
  website: string | null
  industry: string | null
  company_size: string | null
  country: string | null
  timezone: string
  logo_url: string | null
  is_active: boolean
  created_at: string
  updated_at: string
}

export interface OrganizationMembershipView {
  organization: Organization
  membership_id: string
  role: OrganizationRole
  status: MembershipStatus
  permissions: string[]
}

export interface Member {
  membership_id: string
  user_id: string
  email: string
  first_name: string
  last_name: string
  role: OrganizationRole
  status: MembershipStatus
  joined_at: string | null
  created_at: string
}

export interface AuditEvent {
  id: string
  event_type: string
  actor_user_id: string | null
  resource_type: string | null
  resource_id: string | null
  metadata: Record<string, unknown>
  created_at: string
}

// --- CRM ----------------------------------------------------------------------------

export type CompanyLifecycleStage = 'prospect' | 'customer' | 'former_customer'

export interface Company {
  id: string
  organization_id: string
  name: string
  domain: string | null
  website: string | null
  industry: string | null
  employee_count: number | null
  /** Decimal serialized as a string, e.g. "1250000.50". */
  annual_revenue: string | null
  annual_revenue_currency: string
  country: string | null
  state: string | null
  city: string | null
  description: string | null
  linkedin_url: string | null
  lifecycle_stage: CompanyLifecycleStage
  /** Account owner (Sprint 4A-1); null = none. */
  owner_user_id: string | null
  created_by_user_id: string | null
  created_at: string
  updated_at: string
}

export type ContactLifecycleStage = 'lead' | 'prospect' | 'customer' | 'former_customer'

export interface Contact {
  id: string
  organization_id: string
  company_id: string | null
  first_name: string
  last_name: string
  email: string | null
  phone: string | null
  job_title: string | null
  department: string | null
  linkedin_url: string | null
  lifecycle_stage: ContactLifecycleStage
  owner_user_id: string | null
  created_by_user_id: string | null
  created_at: string
  updated_at: string
}

export type LeadStatus = 'new' | 'contacted' | 'qualified' | 'disqualified' | 'converted'
export type LeadSource =
  | 'website'
  | 'referral'
  | 'linkedin'
  | 'outbound'
  | 'event'
  | 'import'
  | 'other'
export type LeadRating = 'hot' | 'warm' | 'cold'

export interface Lead {
  id: string
  organization_id: string
  company_id: string | null
  contact_id: string | null
  first_name: string
  last_name: string
  email: string | null
  phone: string | null
  job_title: string | null
  company_name: string | null
  source: LeadSource
  status: LeadStatus
  rating: LeadRating | null
  owner_user_id: string | null
  notes: string | null
  created_by_user_id: string | null
  converted_at: string | null
  converted_by_user_id: string | null
  created_at: string
  updated_at: string
}

export interface LeadConvertInput {
  contact_id?: string
  company_id?: string
  create_company?: { name: string; domain?: string; website?: string }
}

export interface LeadConvertResponse {
  lead: Lead
  contact: Contact
  company: Company | null
  created_contact: boolean
  created_company: boolean
}

export interface DashboardSummary {
  companies_total: number
  companies_by_stage: Record<string, number>
  contacts_total: number
  leads_total: number
  leads_open: number
  leads_by_status: Record<string, number>
  active_members: number
}

// --- Integrations (Sprint 3) ------------------------------------------------------

export type IntegrationObjectType = 'company' | 'contact' | 'lead' | 'deal'
export type ConnectionStatus = 'connected' | 'error' | 'reauth_required' | 'disconnected'
export type SyncStatus =
  | 'pending'
  | 'running'
  | 'completed'
  | 'completed_with_errors'
  | 'failed'
  | 'cancelled'
export type SyncType = 'full' | 'incremental'
export type SyncTrigger = 'manual' | 'scheduled' | 'webhook'

export interface IntegrationProviderInfo {
  key: string
  display_name: string
  description: string
  /** False until the server has OAuth client credentials for this provider. */
  configured: boolean
  encryption_configured: boolean
  supports_webhooks: boolean
  objects: {
    object_type: IntegrationObjectType
    external_name: string
    maps_to: string
    description: string
  }[]
}

export interface SyncJob {
  id: string
  integration_connection_id: string
  object_type: IntegrationObjectType
  sync_type: SyncType
  trigger: SyncTrigger
  status: SyncStatus
  attempts: number
  max_attempts: number
  run_after: string
  created_at: string
  started_at: string | null
  completed_at: string | null
  records_fetched: number
  records_created: number
  records_updated: number
  records_unchanged: number
  records_skipped: number
  records_failed: number
  conflicts: number
  error_code: string | null
  error_summary: string | null
  cancel_requested: boolean
}

/** Never contains tokens: credentials stay on the server. */
export interface IntegrationConnection {
  id: string
  provider: string
  provider_name: string
  connection_name: string
  external_account_id: string
  external_account_name: string | null
  status: ConnectionStatus
  connected_by_user_id: string | null
  connected_at: string | null
  disconnected_at: string | null
  last_synced_at: string | null
  last_error_at: string | null
  last_error_code: string | null
  last_error_message: string | null
  sync_interval_minutes: number | null
  created_at: string
  updated_at: string
  details: Record<string, unknown>
  records_synced: number
  active_jobs: number
  latest_job: SyncJob | null
  /** Salesforce: per-connection change-notification URL (never returned here). */
  supports_webhook_endpoint: boolean
  webhook_endpoint_configured: boolean
  webhook_endpoint_created_at: string | null
}

/** Returned once when the notification URL is created/rotated; not stored by the UI. */
export interface WebhookEndpointCreated {
  url: string
  created_at: string
  replaced_previous: boolean
}

/** Sprint 4: a deal. `status` is the outcome; `stage`/`pipeline` are labels only. */
export type OpportunityStatus = 'open' | 'won' | 'lost'

export interface Opportunity {
  id: string
  organization_id: string
  name: string
  company_id: string | null
  contact_id: string | null
  owner_user_id: string | null
  stage: string | null
  pipeline: string | null
  status: OpportunityStatus
  /** Exact decimal string. */
  amount: string | null
  /** ISO 4217; null = unknown (never assumed, excluded from totals). */
  currency: string | null
  probability: string | null
  expected_close_date: string | null
  actual_close_date: string | null
  description: string | null
  source: 'manual' | 'hubspot' | 'salesforce'
  integration_connection_id: string | null
  created_by_user_id: string | null
  /** Creation time in the CRM (Sprint 4D-3); null for manual or when the CRM did not say. */
  external_created_at: string | null
  /** +1 per applied change (Sprint 4D-3, read-only). */
  change_revision: number
  created_at: string
  updated_at: string
}

export interface IntegrationEventItem {
  id: string
  event_type: string
  level: 'info' | 'warning' | 'error'
  message: string
  created_at: string
  metadata: Record<string, unknown>
}

export interface IntegrationObjectStatus {
  object_type: IntegrationObjectType
  external_name: string
  maps_to: string
  description: string
  records_linked: number
  cursor: string | null
  last_successful_sync_at: string | null
}

export interface ExternalRecordItem {
  id: string
  object_type: IntegrationObjectType
  external_record_id: string
  name: string | null
  data: Record<string, unknown>
  external_updated_at: string | null
  last_synced_at: string
}

export interface SyncRequestResult {
  jobs: SyncJob[]
  already_queued: IntegrationObjectType[]
}

export interface ConnectionTestResult {
  ok: boolean
  status: ConnectionStatus
  external_account_name: string | null
  message: string
}

// --- Activities (Sprint 4B) ---------------------------------------------------------------

export type ActivityType = 'call' | 'meeting' | 'email' | 'note'
export type ActivityDirection = 'inbound' | 'outbound'

/** A customer interaction. Separate from the audit log (security/admin). */
export interface Activity {
  id: string
  organization_id: string
  activity_type: ActivityType
  title: string
  description: string | null
  /** ISO 8601 with timezone (UTC from the API). May be in the future. */
  occurred_at: string
  direction: ActivityDirection | null
  duration_minutes: number | null
  owner_user_id: string | null
  company_id: string | null
  contact_id: string | null
  lead_id: string | null
  opportunity_id: string | null
  source: 'manual' | 'hubspot' | 'salesforce'
  integration_connection_id: string | null
  created_by_user_id: string | null
  updated_by_user_id: string | null
  created_at: string
  updated_at: string
  /** occurred_at is in the future: planned, not completed. */
  is_scheduled: boolean
}

// --- Engagement (Sprint 4C, engagement-v1) -------------------------------------------------

export type EngagementStatus = 'scored' | 'insufficient_data'
export type EngagementCategory = 'low' | 'medium' | 'high'
export type EngagementFactorKey = 'volume' | 'recency' | 'consistency' | 'breadth'

export interface EngagementFactor {
  key: EngagementFactorKey
  /** Rounded to one decimal; the score rounds the unrounded sum. */
  points: number
  max_points: number
  explanation: string
  inputs: Record<string, unknown>
}

export interface EngagementCoverage {
  counted_touches: number
  activities_in_window: number
  excluded_scheduled: number
  excluded_notes: number
  sources: string[]
  confidence: 'low' | 'normal'
  note: string
}

export interface EngagementChange {
  previous_status: EngagementStatus
  previous_score: number | null
  previous_category: EngagementCategory | null
  previous_computed_at: string
  /** Current minus previous points, only for factors that moved. */
  factor_deltas: Partial<Record<EngagementFactorKey, number>>
}

/** Computed fresh from the company's activities on every request. */
export interface Engagement {
  company_id: string
  model_version: string
  status: EngagementStatus
  /** null exactly when status is insufficient_data (never a fake 0). */
  score: number | null
  category: EngagementCategory | null
  as_of: string
  window_start: string
  last_activity_at: string | null
  factors: EngagementFactor[]
  coverage: EngagementCoverage
  reason: string | null
  parameters: Record<string, unknown>
  change: EngagementChange | null
}

// --- Revenue intelligence (Sprint 4D-1) ---------------------------------------------------
// Amounts are decimal strings (exact) and always belong to ONE currency.

export interface RevenueStatusTotals {
  count: number
  amount: string
  without_amount: number
}

export interface RevenueClosedTotals extends RevenueStatusTotals {
  /** No actual close date: in all-time figures only (excluded when a period is set). */
  without_close_date: number
}

export interface WeightedPipeline {
  amount: string
  included_count: number
  excluded_missing_probability: number
  excluded_missing_amount: number
}

export interface CurrencyRevenue {
  currency: string
  open: RevenueStatusTotals
  weighted_open: WeightedPipeline
  won: RevenueClosedTotals
  lost: RevenueClosedTotals
}

export interface UnknownCurrencyStatus {
  count: number
  with_amount: number
}

export interface UnknownCurrencyClosed extends UnknownCurrencyStatus {
  without_close_date: number
}

export interface RevenuePeriod {
  closed_from: string | null
  closed_to: string | null
}

export interface RevenueSummary {
  currencies: CurrencyRevenue[]
  /** Counts only: amounts without a currency are never summed. */
  unknown_currency: { open: UnknownCurrencyStatus; won: UnknownCurrencyClosed; lost: UnknownCurrencyClosed }
  period: RevenuePeriod
  company_id: string | null
  totals_note: string
}

export interface CompanyRevenueRow {
  company_id: string
  company_name: string
  count: number
  amount: string
  without_amount: number
}

/** StageRow: open opportunities of one (pipeline, stage label, currency). */
export interface RevenueStageRow {
  pipeline: string | null
  stage: string | null
  /** null = unknown currency (amount is then null). */
  currency: string | null
  count: number
  with_amount: number
  /** Exact decimal string; null for an unknown currency. */
  amount: string | null
}

/** PipelineByStage: GET /revenue/by-stage (open pipeline; stage labels have no order). */
export interface PipelineByStage {
  items: RevenueStageRow[]
  truncated: boolean
  totals_note: string
}

export interface RevenueByCompany {
  currency: string
  status: 'open' | 'won' | 'lost'
  period: RevenuePeriod
  items: CompanyRevenueRow[]
  total: number
  page: number
  page_size: number
  without_company: { count: number; amount: string }
}

// --- Buying signals (Sprint 4D-2) ---------------------------------------------------------

export type SignalType =
  | 'budget_confirmed'
  | 'champion_identified'
  | 'expansion_interest'
  | 'competitor_evaluation'
  | 'executive_engagement'
  | 'hiring'
  | 'funding'
  | 'other'
export type SignalLevel = 'low' | 'medium' | 'high'
export type SignalStatus = 'active' | 'dismissed' | 'resolved'
/** "expired" is computed by the API (an active signal past its expiry); never stored. */
export type SignalEffectiveStatus = SignalStatus | 'expired'
export type SignalStatusFilter = SignalEffectiveStatus | 'all'
export type SignalAction = 'dismiss' | 'resolve' | 'reactivate'
/** manual = entered by a person; derived = detected by a versioned rule from REVNEX data. */
export type SignalSource = 'manual' | 'derived'

/** A buying signal. Its facts never change; only the lifecycle does. */
export interface BuyingSignal {
  id: string
  organization_id: string
  company_id: string
  company_name: string
  opportunity_id: string | null
  opportunity_name: string | null
  source: SignalSource
  /** One of SignalType for manual signals; a signals-v1 rule name for derived ones (Sprint 4D-3). */
  signal_type: string
  model_version: string | null
  severity: SignalLevel
  confidence: SignalLevel
  status: SignalStatus
  effective_status: SignalEffectiveStatus
  is_expired: boolean
  reason: string
  evidence: Record<string, unknown>
  evidence_url: string | null
  observed_at: string
  expires_at: string | null
  status_changed_at: string | null
  status_changed_by_user_id: string | null
  status_reason: string | null
  created_by_user_id: string | null
  /** Derived pattern signals: the latest qualifying fact (Sprint 4D-3). */
  last_observed_at: string | null
  created_at: string
  updated_at: string
}

export interface BuyingSignalEvent {
  id: string
  signal_id: string
  event_type:
    | 'created'
    | 'dismissed'
    | 'resolved'
    | 'reactivated'
    | 'opportunity_unlinked'
    | 'detected'
    | 'refreshed'
    | 'auto_resolved'
  from_status: SignalStatus | null
  to_status: SignalStatus | null
  actor_user_id: string | null
  reason: string | null
  details: Record<string, unknown>
  created_at: string
}

// --- intelligence (Sprint 4E; backend/app/modules/intelligence/schemas.py) -----------

/** priority-v1 vocabularies (rules.TIERS, URGENCY_LEVELS, ...). */
export type PriorityTier = 'P1' | 'P2' | 'P3' | 'none'
export type UrgencyLevel = 'now' | 'soon' | 'later' | 'none'
export type ImportanceLevel = 'high' | 'medium' | 'low' | 'unknown' | 'none'
export type EngagementLevel = 'high' | 'medium' | 'low' | 'insufficient' | 'unknown'
export type ConfidenceLevel = 'high' | 'medium' | 'low'

/** EvidenceRead */
export interface PriorityEvidence {
  /** opportunity | signal | snapshot | company */
  type: string
  id: string
  field: string | null
  value: string | null
}

/** ReasonRead */
export interface PriorityReason {
  code: string
  dimension: string
  level: string
  text: string
  evidence: PriorityEvidence[]
  observed_at: string | null
  /** manual | derived for signal reasons */
  source: string | null
  signal_type: string | null
  /** false = context only, does not set the level */
  contributes: boolean
  /** Missing commercial inputs, e.g. amount_unknown, probability_unknown */
  incomplete: string[]
}

/** DimensionRead (urgency / importance) */
export interface PriorityDimension<L extends string = string> {
  level: L
  reasons: PriorityReason[]
  notes: string[]
}

/** FreshEngagementRead: engagement-v1 computed now (detail endpoints only). */
export interface FreshEngagement {
  status: string
  score: number | null
  category: string | null
  computed_at: string
}

/** EngagementRead */
export interface PriorityEngagement {
  level: EngagementLevel
  score: number | null
  rising: boolean
  possibly_stale: boolean
  /** true = lifts the tier to at least P3 */
  floor: boolean
  reasons: PriorityReason[]
  notes: string[]
  fresh: FreshEngagement | null
}

/** ConfidenceRead */
export interface PriorityConfidence {
  level: ConfidenceLevel
  notes: string[]
}

/** ActionRead: a suggestion; REVNEX never executes it. */
export interface PriorityAction {
  code: string
  entity_type: string
  entity_id: string
  company_id: string | null
  text: string
  reason: string
  evidence: PriorityEvidence[]
  suggestion_only: boolean
}

/** OpportunitySummaryRead */
export interface OpportunityPrioritySummary {
  opportunity_id: string
  name: string
  tier: PriorityTier
  urgency: UrgencyLevel
  importance: ImportanceLevel
  confidence: ConfidenceLevel
}

/** CompanyPriorityRead: GET /intelligence/companies/{id} (evaluated live). */
export interface CompanyPriority {
  company_id: string
  name: string
  model_version: string
  evaluated_at: string
  tier: PriorityTier
  urgency: PriorityDimension<UrgencyLevel>
  importance: PriorityDimension<ImportanceLevel>
  engagement: PriorityEngagement
  confidence: PriorityConfidence
  actions: PriorityAction[]
  latest_fact_at: string | null
  /** Its open opportunities, in priority order. */
  opportunities: OpportunityPrioritySummary[]
}

/** OpportunityPriorityRead: GET /intelligence/opportunities/{id} (evaluated live; 409 when closed). */
export interface OpportunityPriority {
  opportunity_id: string
  company_id: string | null
  name: string
  model_version: string
  evaluated_at: string
  tier: PriorityTier
  urgency: PriorityDimension<UrgencyLevel>
  importance: PriorityDimension<ImportanceLevel>
  /** The company's engagement (inherited). */
  engagement: PriorityEngagement
  confidence: PriorityConfidence
  actions: PriorityAction[]
  days_overdue: number
  expected_close_date: string | null
  /** Decimal serialized as a string. */
  probability: string | null
  latest_fact_at: string | null
}

/**
 * Freshness of a STORED priority (Sprint 4E-3b.3). Only `current` is up to
 * date; `dirty` / `expired` carry the LAST stored metrics; `pending`,
 * `missing` and `outdated_model` carry none.
 */
export type PriorityFreshness = 'current' | 'dirty' | 'expired' | 'pending' | 'outdated_model' | 'missing'

/** StoredPriorityRead. `refresh_failing` is independent of `freshness`. */
export interface StoredPriority {
  freshness: PriorityFreshness
  /** The last recompute attempts failed; retries continue with back-off. */
  refresh_failing: boolean
  evaluated_at: string | null
  valid_until: string | null
  tier: PriorityTier | null
  urgency: UrgencyLevel | null
  importance: ImportanceLevel | null
  confidence: ConfidenceLevel | null
}

/** StoredCompanyPriorityRead */
export interface StoredCompanyPriority extends StoredPriority {
  engagement_level: EngagementLevel | null
  engagement_score: number | null
}

/** StoredOpportunityPriorityRead */
export type StoredOpportunityPriority = StoredPriority

/**
 * CompanyListItem (GET /companies): the company plus its stored priority;
 * null without read access to companies + opportunities + signals.
 */
export interface CompanyListItem extends Company {
  priority: StoredCompanyPriority | null
}

/** OpportunityListItem (GET /opportunities): null for closed opportunities and without access. */
export interface OpportunityListItem extends Opportunity {
  priority: StoredOpportunityPriority | null
}

// --- next actions (Sprint 5.2; backend intelligence/schemas.py NextAction*) --------------

/** actions.ActionCategory: display groups of the priority-v1 action codes. */
export type NextActionCategory = 'customer_response' | 'deal_hygiene' | 'engagement' | 'signals' | 'ownership'

/** actions.ActionEntityType (rules.Action.entity_type). */
export type NextActionEntityType = 'company' | 'opportunity'

/**
 * NextActionSource: the stored priority result an action comes from (the
 * company row, or an orphan opportunity's row). Only results WITH metrics
 * carry actions, so freshness is current / dirty / expired, never the others.
 */
export interface NextActionSource {
  type: NextActionEntityType
  tier: PriorityTier
  urgency: UrgencyLevel
  freshness: Extract<PriorityFreshness, 'current' | 'dirty' | 'expired'>
  /** The last recompute attempts failed; retries continue with back-off. */
  refresh_failing: boolean
  evaluated_at: string
  valid_until: string
}

/**
 * NextActionRead: one read-only suggested action (priority-v1 ACTION_CATALOG).
 * No due date / status / dismissal exists: dates appear only as evidence.
 */
export interface NextAction {
  /** Stable: {code}:{entity_type}:{entity_id} */
  id: string
  code: string
  category: NextActionCategory
  entity_type: NextActionEntityType
  entity_id: string
  company_id: string | null
  company_name: string | null
  opportunity_name: string | null
  text: string
  reason: string
  evidence: PriorityEvidence[]
  suggestion_only: boolean
  source: NextActionSource
}

/** NextActionsPage: GET /intelligence/actions. */
export interface NextActionsPage extends Page<NextAction> {
  /** Companies / open orphan opportunities without a usable result yet (no actions from them). */
  not_computed: number
}
