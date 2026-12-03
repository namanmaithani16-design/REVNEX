import { screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { AxiosError, AxiosHeaders, type InternalAxiosRequestConfig } from 'axios'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as intelligenceService from '../../services/intelligenceService'
import * as organizationService from '../../services/organizationService'
import { actionsPageOf, nextAction } from '../../test/priorityFixtures'
import { makeAuth, membership, renderWithAuth } from '../../test/renderWithAuth'
import type { Member, NextActionsPage } from '../../types/api'
import { NextActionsPanel } from './NextActionsPanel'

vi.mock('../../services/intelligenceService')
vi.mock('../../services/organizationService')

const PRIORITY = ['companies:read', 'opportunities:read', 'signals:read']
const MEMBER_ID = '3bdda8cc-7619-4df7-ab60-a7aa517fea1c'

// The page's ONE member list, passed down (the panel never fetches members itself).
const GRACE: Member = {
  membership_id: 'm2',
  user_id: MEMBER_ID,
  email: 'grace@example.com',
  first_name: 'Grace',
  last_name: 'Hopper',
  role: 'member',
  status: 'active',
  joined_at: null,
  created_at: '2026-11-01T00:00:00Z',
}

function renderPanel(path = '/', permissions: string[] = PRIORITY, members: Member[] | null = [GRACE]) {
  const auth = makeAuth({ memberships: [membership({ permissions })] })
  return renderWithAuth(<NextActionsPanel members={members} />, { auth, path, route: '/' })
}

function page(overrides: Partial<NextActionsPage> = {}): NextActionsPage {
  const items = [
    nextAction('reply_to_customer', 'company', 'c1', 'Reply to Acme', 'current', { company_name: 'Acme' }),
    nextAction('update_close_date', 'opportunity', 'o1', 'Update the close date of Renewal', 'dirty', {
      company_name: 'Acme',
      opportunity_name: 'Renewal',
    }),
  ]
  return { ...actionsPageOf(items, 12), page_size: 10, ...overrides }
}

function lastParams() {
  return vi.mocked(intelligenceService.getNextActions).mock.lastCall?.[0]
}

function httpError(status: number, body: unknown): AxiosError {
  const config = { headers: new AxiosHeaders() } as InternalAxiosRequestConfig
  return new AxiosError('failed', 'ERR_BAD_REQUEST', config, undefined, {
    data: body,
    status,
    statusText: '',
    headers: {},
    config,
  })
}

beforeEach(() => {
  vi.mocked(intelligenceService.getNextActions).mockResolvedValue(page())
})

afterEach(() => {
  vi.resetAllMocks()
})

describe('NextActionsPanel', () => {
  it('lists the stored suggestions in the API order, 10 per page, with the total', async () => {
    renderPanel()
    const list = await screen.findByRole('list', { name: 'Suggested next actions' })
    const texts = within(list)
      .getAllByRole('listitem')
      .map((item) => item.querySelector('p')?.textContent)
    expect(texts).toEqual(['Reply to Acme', 'Update the close date of Renewal'])
    expect(screen.getByText('12 suggestions')).toBeInTheDocument()
    expect(screen.getByText('Showing 1–10 of 12')).toBeInTheDocument()
    expect(intelligenceService.getNextActions).toHaveBeenCalledWith({ page: 1, page_size: 10 }, expect.any(AbortSignal))
    expect(screen.getByText(/doesn't track, complete or carry them out/)).toBeInTheDocument()
  })

  it('pages through the API (never slices in the browser)', async () => {
    renderPanel()
    await screen.findByText('Reply to Acme')
    await userEvent.click(screen.getByRole('button', { name: 'Next page' }))
    await waitFor(() => {
      expect(lastParams()).toEqual({ page: 2, page_size: 10 })
    })
  })

  it('filters a category by sending its codes, and goes back to page 1', async () => {
    renderPanel('/?actions_page=2')
    await screen.findByText('Reply to Acme')
    expect(lastParams()).toEqual({ page: 2, page_size: 10 })
    await userEvent.selectOptions(screen.getByLabelText('Category'), 'deal_hygiene')
    await waitFor(() => {
      expect(lastParams()).toEqual({
        page: 1,
        page_size: 10,
        code: ['update_close_date', 'confirm_probability', 'set_close_date', 'link_company'],
      })
    })
  })

  it('reads the filters from the URL', async () => {
    renderPanel(`/?actions_category=signals&actions_owner=${MEMBER_ID}&actions_page=3`)
    await screen.findByText('Reply to Acme')
    expect(lastParams()).toEqual({ page: 3, page_size: 10, code: ['review_signal'], owner_user_id: MEMBER_ID })
  })

  it('"Mine" sends the signed-in user; the semantics of owner are spelled out', async () => {
    renderPanel()
    await screen.findByText('Reply to Acme')
    expect(screen.getByText(/account owner for account actions and deals of an account, and the deal owner for deals without a company/)).toBeInTheDocument()
    await userEvent.selectOptions(screen.getByLabelText('Owner'), 'me')
    await waitFor(() => {
      expect(lastParams()).toEqual({ page: 1, page_size: 10, owner_user_id: 'user-1' })
    })
  })

  it('offers members only with members:read, from the page list (never fetching them itself)', async () => {
    const { unmount } = renderPanel()
    await screen.findByText('Reply to Acme')
    expect(within(screen.getByLabelText('Owner')).queryByText('Grace Hopper')).not.toBeInTheDocument()
    unmount()

    renderPanel('/', [...PRIORITY, 'members:read'])
    const owner = screen.getByLabelText('Owner')
    expect(await within(owner).findByText('Grace Hopper')).toBeInTheDocument()
    await userEvent.selectOptions(owner, MEMBER_ID)
    await waitFor(() => {
      expect(lastParams()).toEqual({ page: 1, page_size: 10, owner_user_id: MEMBER_ID })
    })
    expect(organizationService.listMembers).not.toHaveBeenCalled()
  })

  it('labels an owner from the URL that is not a known member honestly', async () => {
    renderPanel('/?actions_owner=00000000-0000-4000-8000-000000000000')
    await screen.findByText('Reply to Acme')
    expect(within(screen.getByLabelText('Owner')).getByText('Selected owner')).toBeInTheDocument()
  })

  it('says how many accounts or deals contribute nothing yet', async () => {
    vi.mocked(intelligenceService.getNextActions).mockResolvedValue(page({ not_computed: 3 }))
    renderPanel()
    expect(await screen.findByText(/3 accounts or deals have no computed priority yet/)).toBeInTheDocument()
  })

  it('empty: nothing computed yet', async () => {
    vi.mocked(intelligenceService.getNextActions).mockResolvedValue(page({ items: [], total: 0, not_computed: 4 }))
    renderPanel()
    expect(await screen.findByText('No suggestions yet')).toBeInTheDocument()
    expect(screen.getByText(/4 accounts or deals have no computed priority yet/)).toBeInTheDocument()
  })

  it('empty: everything computed, no suggestion', async () => {
    vi.mocked(intelligenceService.getNextActions).mockResolvedValue(page({ items: [], total: 0, not_computed: 0 }))
    renderPanel()
    expect(await screen.findByText('No suggestions right now')).toBeInTheDocument()
  })

  it('empty: nothing matches the filters, which can be cleared', async () => {
    vi.mocked(intelligenceService.getNextActions).mockResolvedValue(page({ items: [], total: 0, not_computed: 2 }))
    renderPanel('/?actions_category=ownership')
    expect(await screen.findByText('No suggestions match these filters')).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Clear filters' }))
    await waitFor(() => {
      expect(lastParams()).toEqual({ page: 1, page_size: 10 })
    })
  })

  it('empty page beyond the end: offers the first page instead of claiming "none"', async () => {
    vi.mocked(intelligenceService.getNextActions).mockResolvedValue(page({ items: [], total: 5, page: 4 }))
    renderPanel('/?actions_page=4')
    expect(await screen.findByText(/This page is now empty/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Go to first page' }))
    await waitFor(() => {
      expect(lastParams()).toEqual({ page: 1, page_size: 10 })
    })
  })

  it('shows an error with a working retry', async () => {
    vi.mocked(intelligenceService.getNextActions)
      .mockRejectedValueOnce(new Error('down'))
      .mockResolvedValueOnce(page())
    renderPanel()
    await userEvent.click(await screen.findByRole('button', { name: 'Try again' }))
    expect(await screen.findByText('Reply to Acme')).toBeInTheDocument()
  })

  it('explains an unsupported code (422) and offers to clear the filters', async () => {
    vi.mocked(intelligenceService.getNextActions).mockRejectedValue(
      httpError(422, { error: { code: 'invalid_action_code', message: 'Unsupported action code.' } }),
    )
    renderPanel('/?actions_category=signals')
    expect(await screen.findByText("This filter isn't supported by the server.")).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Clear filters' })).toBeInTheDocument()
  })

  it('says "not available" on a 403', async () => {
    vi.mocked(intelligenceService.getNextActions).mockRejectedValue(
      httpError(403, { error: { code: 'forbidden', message: 'Forbidden' } }),
    )
    renderPanel()
    expect(await screen.findByText('Not available for your role')).toBeInTheDocument()
  })
})
