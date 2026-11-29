import type { BadgeTone } from '../components/ui/Badge'
import type {
  CompanyLifecycleStage,
  ContactLifecycleStage,
  LeadRating,
  LeadSource,
  LeadStatus,
  Member,
  OrganizationRole,
} from '../types/api'

interface Option<T extends string> {
  value: T
  label: string
}

export const COMPANY_STAGES: readonly Option<CompanyLifecycleStage>[] = [
  { value: 'prospect', label: 'Prospect' },
  { value: 'customer', label: 'Customer' },
  { value: 'former_customer', label: 'Former customer' },
]

export const CONTACT_STAGES: readonly Option<ContactLifecycleStage>[] = [
  { value: 'lead', label: 'Lead' },
  { value: 'prospect', label: 'Prospect' },
  { value: 'customer', label: 'Customer' },
  { value: 'former_customer', label: 'Former customer' },
]

export const LEAD_STATUSES: readonly Option<LeadStatus>[] = [
  { value: 'new', label: 'New' },
  { value: 'contacted', label: 'Contacted' },
  { value: 'qualified', label: 'Qualified' },
  { value: 'disqualified', label: 'Disqualified' },
  { value: 'converted', label: 'Converted' },
]

/** Statuses a user may pick in the lead form ("converted" needs the convert action). */
export const EDITABLE_LEAD_STATUSES = LEAD_STATUSES.filter((s) => s.value !== 'converted')

export const LEAD_SOURCES: readonly Option<LeadSource>[] = [
  { value: 'website', label: 'Website' },
  { value: 'referral', label: 'Referral' },
  { value: 'linkedin', label: 'LinkedIn' },
  { value: 'outbound', label: 'Outbound' },
  { value: 'event', label: 'Event' },
  { value: 'import', label: 'Import' },
  { value: 'other', label: 'Other' },
]

export const LEAD_RATINGS: readonly Option<LeadRating>[] = [
  { value: 'hot', label: 'Hot' },
  { value: 'warm', label: 'Warm' },
  { value: 'cold', label: 'Cold' },
]

export const ROLES: readonly Option<OrganizationRole>[] = [
  { value: 'owner', label: 'Owner' },
  { value: 'admin', label: 'Admin' },
  { value: 'manager', label: 'Manager' },
  { value: 'member', label: 'Member' },
]

export const COMPANY_SIZES = ['1-10', '11-50', '51-200', '201-500', '501-1000', '1001-5000', '5001+']

export function labelOf<T extends string>(options: readonly Option<T>[], value: T | null): string {
  if (value === null) return '—'
  return options.find((option) => option.value === value)?.label ?? value
}

export const STATUS_TONE: Record<LeadStatus, BadgeTone> = {
  new: 'info',
  contacted: 'warning',
  qualified: 'success',
  disqualified: 'neutral',
  converted: 'success',
}

export const STAGE_TONE: Record<CompanyLifecycleStage, BadgeTone> = {
  prospect: 'info',
  customer: 'success',
  former_customer: 'neutral',
}

export function fullName(person: { first_name: string; last_name: string }): string {
  return `${person.first_name} ${person.last_name}`.trim()
}

export function memberName(members: Member[] | null, userId: string | null): string {
  if (!userId) return 'Unassigned'
  const member = members?.find((m) => m.user_id === userId)
  return member ? fullName(member) : 'Former member'
}

const dateFormat = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium' })
const dateTimeFormat = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' })

export function formatDate(value: string | null): string {
  return value ? dateFormat.format(new Date(value)) : '—'
}

export function formatDateTime(value: string | null): string {
  return value ? dateTimeFormat.format(new Date(value)) : '—'
}

export function formatMoney(amount: string | null, currency: string): string {
  if (amount === null) return '—'
  const value = Number(amount)
  try {
    return new Intl.NumberFormat('en-US', { style: 'currency', currency, maximumFractionDigits: 0 }).format(value)
  } catch {
    return `${amount} ${currency}`
  }
}

/**
 * Exact money from an API decimal string (e.g. "48000.50", "USD"): Intl formats
 * the STRING, so large amounts never pass through a float. Always two decimals.
 */
export function formatExactMoney(amount: string, currency: string): string {
  if (!/^-?\d+(\.\d+)?$/.test(amount)) return `${amount} ${currency}`
  try {
    return new Intl.NumberFormat('en-US', {
      style: 'currency',
      currency,
      minimumFractionDigits: 2,
      maximumFractionDigits: 2,
    }).format(amount as `${number}`)
  } catch {
    return `${amount} ${currency}`
  }
}

const BROWSERS: readonly (readonly [RegExp, string])[] = [
  [/Edg\//, 'Edge'],
  [/OPR\//, 'Opera'],
  [/Firefox\//, 'Firefox'],
  [/Chrome\//, 'Chrome'],
  [/Safari\//, 'Safari'],
]
const SYSTEMS: readonly (readonly [RegExp, string])[] = [
  [/Windows/, 'Windows'],
  [/Android/, 'Android'],
  [/iPhone|iPad/, 'iOS'],
  [/Mac OS X/, 'macOS'],
  [/Linux/, 'Linux'],
]

/** A short, readable device name from a User-Agent string (best effort, display only). */
export function describeDevice(userAgent: string | null): string {
  if (!userAgent) return 'Unknown device'
  const browser = BROWSERS.find(([pattern]) => pattern.test(userAgent))?.[1]
  const system = SYSTEMS.find(([pattern]) => pattern.test(userAgent))?.[1]
  if (browser && system) return `${browser} on ${system}`
  return browser ?? system ?? 'Other client'
}

/** "1 lead", "2 leads" (English plural with an s). */
export function plural(count: number, noun: string): string {
  return `${String(count)} ${noun}${count === 1 ? '' : 's'}`
}
