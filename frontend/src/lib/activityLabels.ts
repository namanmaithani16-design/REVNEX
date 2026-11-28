import { CalendarDays, Mail, Phone, StickyNote, type LucideIcon } from 'lucide-react'

import type { ActivityDirection, ActivityType } from '../types/api'

export const ACTIVITY_TYPES: readonly { value: ActivityType; label: string }[] = [
  { value: 'call', label: 'Call' },
  { value: 'meeting', label: 'Meeting' },
  { value: 'email', label: 'Email' },
  { value: 'note', label: 'Note' },
]

export const ACTIVITY_TYPE_LABEL: Record<ActivityType, string> = {
  call: 'Call',
  meeting: 'Meeting',
  email: 'Email',
  note: 'Note',
}

export const ACTIVITY_ICON: Record<ActivityType, LucideIcon> = {
  call: Phone,
  meeting: CalendarDays,
  email: Mail,
  note: StickyNote,
}

export const DIRECTION_OPTIONS: readonly { value: ActivityDirection | ''; label: string }[] = [
  { value: '', label: 'Not specified' },
  { value: 'outbound', label: 'Outbound' },
  { value: 'inbound', label: 'Inbound' },
]

/** Same rules as the API: direction for calls and emails, duration for calls and meetings. */
export function allowsDirection(type: ActivityType): boolean {
  return type === 'call' || type === 'email'
}

export function allowsDuration(type: ActivityType): boolean {
  return type === 'call' || type === 'meeting'
}

/** ISO (UTC) -> value for <input type="datetime-local"> in the browser's timezone. */
export function toLocalInput(iso: string): string {
  const date = new Date(iso)
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${String(date.getFullYear())}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}T${pad(date.getHours())}:${pad(date.getMinutes())}`
}

/** <input type="datetime-local"> value (browser timezone) -> ISO 8601 UTC with "Z". */
export function fromLocalInput(value: string): string {
  return new Date(value).toISOString()
}
