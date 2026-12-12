import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AxiosError, AxiosHeaders } from 'axios'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { ActivitiesPage } from '../../pages/activities/ActivitiesPage'
import * as activityService from '../../services/activityService'
import * as crmService from '../../services/crmService'
import * as organizationService from '../../services/organizationService'
import { makeAuth, membership, renderWithAuth } from '../../test/renderWithAuth'
import type { Activity, Member, Page } from '../../types/api'
import { ActivityForm } from './ActivityForm'
import { ActivityTimeline, TIMELINE_PAGE_SIZE } from './ActivityTimeline'

vi.mock('../../services/activityService')
vi.mock('../../services/crmService')
vi.mock('../../services/organizationService')

const MEMBERS: Member[] = [
  { membership_id: 'm1', user_id: 'user-1', email: 'ada@example.com', first_name: 'Ada', last_name: 'Lovelace', role: 'member', status: 'active', joined_at: null, created_at: '' },
  { membership_id: 'm2', user_id: 'user-2', email: 'bob@example.com', first_name: 'Bob', last_name: 'Builder', role: 'member', status: 'active', joined_at: null, created_at: '' },
]
const MEMBER_PERMISSIONS = [
  'activities:read',
  'activities:create',
  'activities:update_own',
  'activities:delete_own',
]
const MANAGER_PERMISSIONS = [...MEMBER_PERMISSIONS, 'activities:update_any', 'activities:delete_any', 'records:assign']

function activity(overrides: Partial<Activity> = {}): Activity {
  return {
    id: 'a1',
    organization_id: 'org-1',
    activity_type: 'call',
    title: 'Discovery call',
    description: 'Talked about budget',
    occurred_at: '2026-11-20T10:00:00Z',
    direction: 'outbound',
    duration_minutes: 30,
    owner_user_id: 'user-1',
    company_id: null,
    contact_id: null,
    lead_id: null,
    opportunity_id: null,
    source: 'manual',
    integration_connection_id: null,
    created_by_user_id: 'user-1',
    updated_by_user_id: 'user-1',
    created_at: '2026-11-20T10:05:00Z',
    updated_at: '2026-11-20T10:05:00Z',
    is_scheduled: false,
    ...overrides,
  }
}

function page(items: Activity[], total = items.length): Page<Activity> {
  return { items, total, page: 1, page_size: TIMELINE_PAGE_SIZE }
}

function auth(permissions: string[]) {
  return makeAuth({ memberships: [membership({ permissions })] })
}

beforeEach(() => {
  vi.mocked(organizationService.listMembers).mockResolvedValue(MEMBERS)
  vi.mocked(crmService.listCompanies).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 100 })
  vi.mocked(crmService.listContacts).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 100 })
  vi.mocked(crmService.listLeads).mockResolvedValue({ items: [], total: 0, page: 1, page_size: 100 })
})

afterEach(() => {
  vi.resetAllMocks()
})

describe('ActivityTimeline', () => {
  it('shows activities newest first with their details and a scheduled marker', async () => {
    vi.mocked(activityService.listActivities).mockResolvedValue(
      page([
        activity({ id: 'a2', title: 'Quarterly review', activity_type: 'meeting', direction: null, is_scheduled: true, description: null,
          occurred_at: '2027-01-15T15:00:00Z', duration_minutes: 60 }),
        activity(),
      ]),
    )
    renderWithAuth(<ActivityTimeline />, { auth: auth(MEMBER_PERMISSIONS) })
    expect(await screen.findByText('Discovery call')).toBeInTheDocument()
    const [first, second] = screen.getAllByRole('listitem')
    if (!first || !second) throw new Error('expected two timeline entries')
    expect(within(first).getByText('Quarterly review')).toBeInTheDocument()
    expect(within(first).getByText('Scheduled')).toBeInTheDocument()
    expect(within(second).getByText(/Outbound · 30 min · Owner: Ada Lovelace/)).toBeInTheDocument()
    expect(within(second).queryByText('Scheduled')).not.toBeInTheDocument()
    expect(screen.getByText('Talked about budget')).toBeInTheDocument()
  })

  it('is scoped to the record it is shown on and filters on the server', async () => {
    const user = userEvent.setup()
    vi.mocked(activityService.listActivities).mockResolvedValue(page([activity()]))
    renderWithAuth(<ActivityTimeline links={{ company_id: 'c1' }} />, { auth: auth(MEMBER_PERMISSIONS) })
    await screen.findByText('Discovery call')
    expect(activityService.listActivities).toHaveBeenLastCalledWith(
      expect.objectContaining({ company_id: 'c1', page: 1, page_size: TIMELINE_PAGE_SIZE }),
      expect.anything(),
    )
    await user.selectOptions(screen.getByLabelText('Type'), 'email')
    await waitFor(() => {
      expect(activityService.listActivities).toHaveBeenLastCalledWith(
        expect.objectContaining({ company_id: 'c1', activity_type: 'email' }),
        expect.anything(),
      )
    })
    await user.type(screen.getByLabelText('From'), '2026-11-01')
    await waitFor(() => {
      const [filters] = vi.mocked(activityService.listActivities).mock.lastCall ?? []
      expect(filters?.occurred_from).toMatch(/Z$/) // sent with a timezone (UTC)
    })
    // The owner filter belongs to the organization-wide page only.
    expect(screen.queryByLabelText('Owner')).not.toBeInTheDocument()
  })

  it('pages through long histories without loading everything', async () => {
    const user = userEvent.setup()
    vi.mocked(activityService.listActivities).mockResolvedValue(page([activity()], 45))
    renderWithAuth(<ActivityTimeline />, { auth: auth(MEMBER_PERMISSIONS) })
    await screen.findByText('Discovery call')
    await user.click(screen.getByRole('button', { name: /next/i }))
    await waitFor(() => {
      expect(activityService.listActivities).toHaveBeenLastCalledWith(
        expect.objectContaining({ page: 2, page_size: TIMELINE_PAGE_SIZE }),
        expect.anything(),
      )
    })
  })

  it('shows empty and error states', async () => {
    vi.mocked(activityService.listActivities).mockResolvedValueOnce(page([]))
    const { unmount } = renderWithAuth(<ActivityTimeline />, { auth: auth(MEMBER_PERMISSIONS) })
    expect(await screen.findByText('No activities yet')).toBeInTheDocument()
    unmount()
    vi.mocked(activityService.listActivities).mockRejectedValueOnce(
      new AxiosError('x', 'ERR_BAD_RESPONSE', undefined, undefined, {
        data: { error: { code: 'internal_error', message: 'Boom' } },
        status: 500,
        statusText: '',
        headers: {},
        config: { headers: new AxiosHeaders() },
      }),
    )
    renderWithAuth(<ActivityTimeline />, { auth: auth(MEMBER_PERMISSIONS) })
    expect(await screen.findByRole('button', { name: /try again|retry/i })).toBeInTheDocument()
  })

  it('members change only their own activities; managers change any', async () => {
    vi.mocked(activityService.listActivities).mockResolvedValue(
      page([activity(), activity({ id: 'a3', title: "Bob's call", owner_user_id: 'user-2', created_by_user_id: 'user-2' })]),
    )
    const { unmount } = renderWithAuth(<ActivityTimeline />, { auth: auth(MEMBER_PERMISSIONS) })
    await screen.findByText("Bob's call")
    expect(screen.getByRole('button', { name: 'Edit Discovery call' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Delete Discovery call' })).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: "Edit Bob's call" })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: "Delete Bob's call" })).not.toBeInTheDocument()
    unmount()
    renderWithAuth(<ActivityTimeline />, { auth: auth(MANAGER_PERMISSIONS) })
    expect(await screen.findByRole('button', { name: "Delete Bob's call" })).toBeInTheDocument()
  })

  it('read-only users see no logging or editing controls', async () => {
    vi.mocked(activityService.listActivities).mockResolvedValue(page([activity()]))
    renderWithAuth(<ActivityTimeline />, { auth: auth(['activities:read']) })
    await screen.findByText('Discovery call')
    expect(screen.queryByRole('button', { name: /log activity/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /edit/i })).not.toBeInTheDocument()
  })

  it('deletes only after confirmation', async () => {
    const user = userEvent.setup()
    vi.mocked(activityService.listActivities).mockResolvedValue(page([activity()]))
    vi.mocked(activityService.deleteActivity).mockResolvedValue()
    renderWithAuth(<ActivityTimeline />, { auth: auth(MEMBER_PERMISSIONS) })
    await user.click(await screen.findByRole('button', { name: 'Delete Discovery call' }))
    expect(activityService.deleteActivity).not.toHaveBeenCalled()
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }))
    expect(activityService.deleteActivity).toHaveBeenCalledWith('a1')
  })

  it('reports activity changes so a score can refresh', async () => {
    const user = userEvent.setup()
    const onChanged = vi.fn()
    vi.mocked(activityService.listActivities).mockResolvedValue(page([activity()]))
    vi.mocked(activityService.deleteActivity).mockResolvedValue()
    renderWithAuth(<ActivityTimeline onChanged={onChanged} />, { auth: auth(MEMBER_PERMISSIONS) })
    await user.click(await screen.findByRole('button', { name: 'Delete Discovery call' }))
    expect(onChanged).not.toHaveBeenCalled()
    await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }))
    await waitFor(() => {
      expect(onChanged).toHaveBeenCalledTimes(1)
    })
  })

  it('logs an activity linked to the record being viewed', async () => {
    const user = userEvent.setup()
    vi.mocked(activityService.listActivities).mockResolvedValue(page([]))
    vi.mocked(activityService.createActivity).mockResolvedValue(activity({ id: 'new' }))
    renderWithAuth(<ActivityTimeline links={{ lead_id: 'l1' }} />, { auth: auth(MEMBER_PERMISSIONS) })
    await user.click(await screen.findByRole('button', { name: /log activity/i }))
    const form = screen.getByRole('form', { name: 'Activity form' })
    expect(within(form).queryByLabelText('Company')).not.toBeInTheDocument() // fixed by the page
    await user.type(within(form).getByLabelText(/Title/), 'Intro call')
    await user.click(within(form).getByRole('button', { name: 'Log activity' }))
    await waitFor(() => {
      expect(activityService.createActivity).toHaveBeenCalledWith(
        expect.objectContaining({ lead_id: 'l1', title: 'Intro call', activity_type: 'call' }),
      )
    })
    expect(vi.mocked(crmService.listContacts)).not.toHaveBeenCalled() // no pickers loaded
  })

  it('the organization page offers the owner filter', async () => {
    vi.mocked(activityService.listActivities).mockResolvedValue(page([]))
    renderWithAuth(<ActivitiesPage />, { auth: auth(MEMBER_PERMISSIONS) })
    expect(await screen.findByRole('heading', { name: 'Activities' })).toBeInTheDocument()
    expect(screen.getByLabelText('Owner')).toBeInTheDocument()
  })
})

/** A request whose answer the test releases itself. */
function deferred<T>() {
  let resolve!: (value: T) => void
  const promise = new Promise<T>((res) => {
    resolve = res
  })
  return { promise, resolve }
}

function serverError() {
  return new AxiosError('x', 'ERR_BAD_RESPONSE', undefined, undefined, {
    data: { error: { code: 'internal_error', message: 'Boom' } },
    status: 500,
    statusText: '',
    headers: {},
    config: { headers: new AxiosHeaders() },
  })
}

/**
 * N6-B: an in-memory activity list behind listActivities / deleteActivity, so
 * deleting really shrinks the total. Records every list request (page and type
 * filter); the next list request can be held open or made to fail.
 */
function fakeActivityApi(count: number) {
  const store = Array.from({ length: count }, (_, index) =>
    activity({ id: `a${String(index + 1)}`, title: `Activity ${String(index + 1)}`, description: null }),
  )
  const calls: { page: number | undefined; type: string }[] = []
  let failNext = false
  let holdNext: ReturnType<typeof deferred<undefined>> | null = null
  vi.mocked(activityService.listActivities).mockImplementation((filters) => {
    const pageNumber = filters.page ?? 1
    calls.push({ page: filters.page, type: filters.activity_type ?? '' })
    if (failNext) {
      failNext = false
      return Promise.reject(serverError())
    }
    const matching = store.filter((item) => !filters.activity_type || item.activity_type === filters.activity_type)
    const answer: Page<Activity> = {
      items: matching.slice((pageNumber - 1) * TIMELINE_PAGE_SIZE, pageNumber * TIMELINE_PAGE_SIZE),
      total: matching.length,
      page: pageNumber,
      page_size: TIMELINE_PAGE_SIZE,
    }
    const held = holdNext
    holdNext = null
    return held ? held.promise.then(() => answer) : Promise.resolve(answer)
  })
  vi.mocked(activityService.deleteActivity).mockImplementation((id) => {
    const index = store.findIndex((item) => item.id === id)
    if (index === -1) return Promise.reject(new Error(`unknown activity ${id}`))
    store.splice(index, 1)
    return Promise.resolve()
  })
  return {
    calls,
    failNextList: () => {
      failNext = true
    },
    holdNextList: () => {
      const held = deferred<undefined>()
      holdNext = held
      return held
    },
  }
}

type User = ReturnType<typeof userEvent.setup>

async function goToPage(user: User, firstTitleOnPage: string) {
  await user.click(screen.getByRole('button', { name: 'Next page' }))
  await screen.findByText(firstTitleOnPage)
}

async function deleteActivityNamed(user: User, title: string) {
  await user.click(await screen.findByRole('button', { name: `Delete ${title}` }))
  await user.click(within(screen.getByRole('dialog')).getByRole('button', { name: 'Delete' }))
}

/** A recorded list request: page and type filter ('' = all types). */
const at = (page: number, type = '') => ({ page, type })

describe('ActivityTimeline page recovery and loading states (N6-B)', () => {
  function renderTimeline(onChanged: () => void = vi.fn()) {
    return renderWithAuth(<ActivityTimeline onChanged={onChanged} />, { auth: auth(MEMBER_PERMISSIONS) })
  }

  it('page 2, 21 → 20: deleting its only activity goes to page 1 and shows it', async () => {
    const user = userEvent.setup()
    const onChanged = vi.fn()
    const api = fakeActivityApi(21)
    renderTimeline(onChanged)
    await screen.findByText('Activity 1')
    await goToPage(user, 'Activity 21')
    await deleteActivityNamed(user, 'Activity 21')

    expect(await screen.findByText('Activity 1')).toBeInTheDocument()
    expect(screen.getByText('Activity 20')).toBeInTheDocument()
    expect(screen.queryByText('Activity 21')).not.toBeInTheDocument()
    expect(screen.queryByText('No activities yet')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Next page' })).not.toBeInTheDocument() // 20 fit on one page
    expect(activityService.deleteActivity).toHaveBeenCalledWith('a21')
    expect(onChanged).toHaveBeenCalledTimes(1)
    // Exactly one corrective request, for page 1.
    expect(api.calls).toEqual([at(1), at(2), at(2), at(1)])
  })

  it('page 3, 41 → 40: goes to page 2, the new last page', async () => {
    const user = userEvent.setup()
    const api = fakeActivityApi(41)
    renderTimeline()
    await screen.findByText('Activity 1')
    await goToPage(user, 'Activity 21')
    await goToPage(user, 'Activity 41')
    await deleteActivityNamed(user, 'Activity 41')

    expect(await screen.findByText('Activity 21')).toBeInTheDocument()
    expect(screen.getByText('Activity 40')).toBeInTheDocument()
    expect(screen.getByText('Page 2 of 2')).toBeInTheDocument()
    expect(screen.queryByText(/Showing 41/)).not.toBeInTheDocument()
    expect(api.calls).toEqual([at(1), at(2), at(3), at(3), at(2)])
  })

  it('keeps the type filter while recovering the page', async () => {
    const user = userEvent.setup()
    const api = fakeActivityApi(21) // all calls
    renderTimeline()
    await screen.findByText('Activity 1')
    await user.selectOptions(screen.getByLabelText('Type'), 'call')
    await waitFor(() => {
      expect(api.calls.at(-1)).toEqual(at(1, 'call'))
    })
    await screen.findByText('Activity 1')
    await goToPage(user, 'Activity 21')
    await deleteActivityNamed(user, 'Activity 21')

    expect(await screen.findByText('Activity 1')).toBeInTheDocument()
    expect(screen.getByLabelText('Type')).toHaveValue('call')
    expect(api.calls).toEqual([at(1), at(1, 'call'), at(2, 'call'), at(2, 'call'), at(1, 'call')])
  })

  it('stays on a page that is still valid after the total decreases (page 2, 41 → 40)', async () => {
    const user = userEvent.setup()
    const api = fakeActivityApi(41)
    renderTimeline()
    await screen.findByText('Activity 1')
    await goToPage(user, 'Activity 21')
    await deleteActivityNamed(user, 'Activity 21')

    expect(await screen.findByText('Activity 41')).toBeInTheDocument() // page 2 now starts at the next activity
    expect(screen.getByText('Page 2 of 2')).toBeInTheDocument()
    expect(api.calls).toEqual([at(1), at(2), at(2)])
  })

  it('page 1 becoming empty shows the normal empty state without an extra request', async () => {
    const user = userEvent.setup()
    const api = fakeActivityApi(1)
    renderTimeline()
    await deleteActivityNamed(user, 'Activity 1')

    expect(await screen.findByText('No activities yet')).toBeInTheDocument()
    expect(screen.queryByText('Activity 1')).not.toBeInTheDocument()
    expect(api.calls).toEqual([at(1), at(1)])
  })

  it('does not correct the page while the reload is still loading; the old list is dimmed', async () => {
    const user = userEvent.setup()
    const api = fakeActivityApi(21)
    renderTimeline()
    await screen.findByText('Activity 1')
    await goToPage(user, 'Activity 21')
    expect(screen.getByText('Activity 21').closest('[aria-busy]')).toHaveAttribute('aria-busy', 'false')
    const held = api.holdNextList()
    await deleteActivityNamed(user, 'Activity 21')
    await waitFor(() => {
      expect(api.calls).toEqual([at(1), at(2), at(2)])
    })
    // The page-2 list shown meanwhile is the previous answer: no page change from it.
    expect(screen.getByText('Activity 21').closest('[aria-busy]')).toHaveAttribute('aria-busy', 'true')
    expect(screen.queryByText('No activities yet')).not.toBeInTheDocument()
    expect(api.calls).toHaveLength(3)

    held.resolve(undefined)
    expect(await screen.findByText('Activity 1')).toBeInTheDocument()
    expect(api.calls).toEqual([at(1), at(2), at(2), at(1)])
  })

  it('does not correct the page after a failed reload, shows no stale rows; retry then recovers', async () => {
    const user = userEvent.setup()
    const api = fakeActivityApi(21)
    renderTimeline()
    await screen.findByText('Activity 1')
    await goToPage(user, 'Activity 21')
    api.failNextList()
    await deleteActivityNamed(user, 'Activity 21')

    const retry = await screen.findByRole('button', { name: /try again|retry/i })
    expect(screen.queryByText('Activity 21')).not.toBeInTheDocument()
    expect(screen.queryByRole('listitem')).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'Next page' })).not.toBeInTheDocument()
    expect(screen.queryByText('No activities yet')).not.toBeInTheDocument()
    expect(api.calls).toEqual([at(1), at(2), at(2)])

    await user.click(retry)
    expect(await screen.findByText('Activity 1')).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /try again|retry/i })).not.toBeInTheDocument()
    expect(api.calls).toEqual([at(1), at(2), at(2), at(2), at(1)])
  })

  it('a failed filter change shows only the error, never the previous rows', async () => {
    const user = userEvent.setup()
    const api = fakeActivityApi(3)
    renderTimeline()
    await screen.findByText('Activity 1')
    api.failNextList()
    await user.selectOptions(screen.getByLabelText('Type'), 'email')

    expect(await screen.findByRole('button', { name: /try again|retry/i })).toBeInTheDocument()
    expect(screen.queryByText('Activity 1')).not.toBeInTheDocument()
    expect(screen.queryByRole('listitem')).not.toBeInTheDocument()
    expect(screen.queryByText('No activities yet')).not.toBeInTheDocument()
  })

  it('never shows the empty state while a new filter is loading', async () => {
    const user = userEvent.setup()
    const api = fakeActivityApi(2) // calls only: the email filter matches nothing
    renderTimeline()
    await screen.findByText('Activity 1')
    await user.selectOptions(screen.getByLabelText('Type'), 'email')
    expect(await screen.findByText('No activities yet')).toBeInTheDocument()

    const held = api.holdNextList()
    await user.selectOptions(screen.getByLabelText('Type'), 'call')
    await waitFor(() => {
      expect(api.calls.at(-1)).toEqual(at(1, 'call'))
    })
    // The previous (empty) answer belongs to the email filter: show loading instead.
    expect(screen.queryByText('No activities yet')).not.toBeInTheDocument()
    expect(screen.getByRole('status')).toHaveTextContent('Loading activities…')

    held.resolve(undefined)
    expect(await screen.findByText('Activity 1')).toBeInTheDocument()
    expect(screen.queryByText('No activities yet')).not.toBeInTheDocument()
  })

  it('a failed delete keeps the current page and does not report a change', async () => {
    const user = userEvent.setup()
    const onChanged = vi.fn()
    const api = fakeActivityApi(21)
    renderTimeline(onChanged)
    await screen.findByText('Activity 1')
    await goToPage(user, 'Activity 21')
    vi.mocked(activityService.deleteActivity).mockRejectedValueOnce(serverError())
    await deleteActivityNamed(user, 'Activity 21')

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })
    expect(screen.getByText('Activity 21')).toBeInTheDocument()
    expect(screen.getByText('Page 2 of 2')).toBeInTheDocument()
    expect(onChanged).not.toHaveBeenCalled()
    expect(api.calls).toEqual([at(1), at(2)])
  })
})

describe('ActivityForm', () => {
  it('shows direction and duration only where they apply', async () => {
    const user = userEvent.setup()
    renderWithAuth(<ActivityForm fixedLinks={{}} onSaved={vi.fn()} onCancel={vi.fn()} />, {
      auth: auth(MEMBER_PERMISSIONS),
    })
    const type = screen.getByLabelText('Type')
    expect(screen.getByLabelText('Direction')).toBeInTheDocument() // call
    expect(screen.getByLabelText('Duration (minutes)')).toBeInTheDocument()
    await user.selectOptions(type, 'email')
    expect(screen.getByLabelText('Direction')).toBeInTheDocument()
    expect(screen.queryByLabelText('Duration (minutes)')).not.toBeInTheDocument()
    await user.selectOptions(type, 'meeting')
    expect(screen.queryByLabelText('Direction')).not.toBeInTheDocument()
    expect(screen.getByLabelText('Duration (minutes)')).toBeInTheDocument()
    await user.selectOptions(type, 'note')
    expect(screen.queryByLabelText('Direction')).not.toBeInTheDocument()
    expect(screen.queryByLabelText('Duration (minutes)')).not.toBeInTheDocument()
  })

  it('validates, converts the time to UTC and never sends stale details', async () => {
    const user = userEvent.setup()
    const onSaved = vi.fn()
    vi.mocked(activityService.createActivity).mockResolvedValue(activity())
    renderWithAuth(<ActivityForm fixedLinks={{ contact_id: 'p1' }} onSaved={onSaved} onCancel={vi.fn()} />, {
      auth: auth(MEMBER_PERMISSIONS),
    })
    await user.click(screen.getByRole('button', { name: 'Log activity' }))
    expect(await screen.findByText(/Title is required/i)).toBeInTheDocument()
    expect(activityService.createActivity).not.toHaveBeenCalled()

    await user.selectOptions(screen.getByLabelText('Direction'), 'inbound')
    await user.type(screen.getByLabelText('Duration (minutes)'), '2000')
    await user.type(screen.getByLabelText(/Title/), 'Call back')
    await user.click(screen.getByRole('button', { name: 'Log activity' }))
    expect(await screen.findByText(/between 0 and 1440/)).toBeInTheDocument()

    await user.selectOptions(screen.getByLabelText('Type'), 'note') // direction/duration no longer apply
    const when = screen.getByLabelText(/Date and time/)
    await user.clear(when)
    await user.type(when, '2026-11-20T09:30')
    await user.click(screen.getByRole('button', { name: 'Log activity' }))
    await waitFor(() => {
      expect(activityService.createActivity).toHaveBeenCalledTimes(1)
    })
    const input = vi.mocked(activityService.createActivity).mock.calls[0]?.[0]
    expect(input).toMatchObject({ activity_type: 'note', title: 'Call back', direction: null, duration_minutes: null, contact_id: 'p1' })
    expect(input?.occurred_at).toBe(new Date('2026-11-20T09:30').toISOString())
    expect(onSaved).toHaveBeenCalled()
  })

  it('shows the server explanation when the links do not match', async () => {
    const user = userEvent.setup()
    vi.mocked(activityService.createActivity).mockRejectedValue(
      new AxiosError('x', 'ERR_BAD_REQUEST', undefined, undefined, {
        data: { error: { code: 'inconsistent_associations', message: 'The linked records belong to different companies; link them separately.' } },
        status: 422,
        statusText: '',
        headers: {},
        config: { headers: new AxiosHeaders() },
      }),
    )
    renderWithAuth(<ActivityForm onSaved={vi.fn()} onCancel={vi.fn()} />, { auth: auth(MEMBER_PERMISSIONS) })
    await user.type(screen.getByLabelText(/Title/), 'Mixed')
    await user.click(screen.getByRole('button', { name: 'Log activity' }))
    expect(await screen.findByText(/belong to different companies/)).toBeInTheDocument()
    expect(screen.getByLabelText('Company')).toBeInTheDocument() // pickers on the organization page
  })
})
