import { screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import * as signalService from '../../services/signalService'
import { buyingSignal } from '../../test/signalFixtures'
import { renderWithAuth } from '../../test/renderWithAuth'
import type { BuyingSignal, Member } from '../../types/api'
import { SignalItem } from './SignalItem'

vi.mock('../../services/signalService')

afterEach(() => {
  vi.resetAllMocks()
})

const ADA: Member = {
  membership_id: 'm1',
  user_id: 'user-1',
  email: 'ada@example.com',
  first_name: 'Ada',
  last_name: 'Lovelace',
  role: 'member',
  status: 'active',
  joined_at: null,
  created_at: '',
}

function renderItem(signal: BuyingSignal, { canOpenCompany = true, members = null as Member[] | null } = {}) {
  return renderWithAuth(
    <ul>
      <SignalItem signal={signal} canOpenCompany={canOpenCompany} members={members} />
    </ul>,
  )
}

describe('SignalItem', () => {
  it('shows a manual signal exactly as returned, read-only', () => {
    renderItem(
      buyingSignal({
        opportunity_id: 'o1',
        opportunity_name: 'Renewal',
        evidence_url: 'https://acme.com/news',
      }),
    )
    expect(screen.getByText('Budget confirmed')).toBeInTheDocument()
    expect(screen.getByText('high severity')).toBeInTheDocument()
    expect(screen.getByText('medium confidence')).toBeInTheDocument()
    expect(screen.getByText('Active')).toBeInTheDocument()
    expect(screen.getByText('Manual')).toBeInTheDocument()
    expect(screen.getByText('CFO confirmed the 2027 budget')).toBeInTheDocument()
    expect(screen.getByRole('link', { name: 'Acme' })).toHaveAttribute('href', '/companies/c1')
    expect(screen.getByText('Renewal')).toBeInTheDocument() // the deal: text, no deal page
    expect(screen.getByText(/Observed Nov 28, 2026 · Expires Feb 26, 2027/)).toBeInTheDocument()
    const evidence = screen.getByRole('link', { name: 'Evidence: acme.com' })
    expect(evidence).toHaveAttribute('target', '_blank')
    expect(evidence).toHaveAttribute('rel', 'noreferrer noopener')
    // A manual signal has no evidence block.
    expect(screen.queryByRole('list', { name: 'Evidence' })).not.toBeInTheDocument()
    // Read-only: no dismiss / resolve / reactivate here.
    for (const name of ['Dismiss', 'Resolve', 'Reactivate']) {
      expect(screen.queryByRole('button', { name })).not.toBeInTheDocument()
    }
  })

  it('summarizes automatic evidence from known keys and names the rule version', () => {
    renderItem(
      buyingSignal({
        source: 'derived',
        signal_type: 'meeting_momentum',
        model_version: 'signals-v1',
        created_by_user_id: null,
        reason: '3 meetings in 14 days',
        evidence: { days: ['2026-11-20', '2026-11-28'], counts: { meeting: 3 }, secret_field: 'never shown' },
        last_observed_at: '2026-11-30T09:00:00Z',
      }),
    )
    const evidence = screen.getByRole('list', { name: 'Evidence' })
    expect(within(evidence).getByText('On Nov 20, Nov 28 (UTC)')).toBeInTheDocument()
    expect(within(evidence).getByText('3 meetings')).toBeInTheDocument()
    expect(within(evidence).getByText(/Detected automatically by signals-v1/)).toBeInTheDocument()
    expect(screen.queryByText(/never shown/)).not.toBeInTheDocument()
    expect(screen.getByText('Automatic')).toBeInTheDocument()
    expect(screen.getByText(/Last seen Nov 30, 2026/)).toBeInTheDocument()
  })

  it('labels expired and dismissed signals as the API says, never as active', () => {
    const { unmount } = renderItem(
      buyingSignal({ effective_status: 'expired', is_expired: true, expires_at: '2026-11-29T12:00:00Z' }),
    )
    expect(screen.getByText('Expired')).toBeInTheDocument()
    expect(screen.getByText(/Expired Nov 29, 2026/)).toBeInTheDocument()
    expect(screen.queryByText('Active')).not.toBeInTheDocument()
    unmount()

    renderItem(
      buyingSignal({ status: 'dismissed', effective_status: 'dismissed', status_reason: 'Wrong company' }),
    )
    expect(screen.getByText('Dismissed: “Wrong company”')).toBeInTheDocument()
  })

  it('never renders a non-http evidence link', () => {
    renderItem(buyingSignal({ evidence_url: 'javascript:alert(1)' }))
    expect(screen.queryByText(/Evidence:/)).not.toBeInTheDocument()
  })

  it('shows the company as text without companies:read', () => {
    renderItem(buyingSignal(), { canOpenCompany: false })
    expect(screen.getByText('Acme')).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: 'Acme' })).not.toBeInTheDocument()
  })

  it('loads the history only when opened, naming actors only when members are known', async () => {
    vi.mocked(signalService.listSignalEvents).mockResolvedValue({
      items: [
        {
          id: 'e1',
          signal_id: 's1',
          event_type: 'created',
          from_status: null,
          to_status: 'active',
          actor_user_id: 'user-1',
          reason: null,
          details: {},
          created_at: '2026-11-28T10:00:00Z',
        },
      ],
      total: 1,
      page: 1,
      page_size: 100,
    })
    const { unmount } = renderItem(buyingSignal())
    expect(signalService.listSignalEvents).not.toHaveBeenCalled()
    await userEvent.click(screen.getByRole('button', { name: 'Show history' }))
    const history = await screen.findByRole('list', { name: 'Signal history' })
    expect(within(history).getByText('Created')).toBeInTheDocument()
    expect(within(history).queryByText(/Former member/)).not.toBeInTheDocument() // members unknown: no guess
    expect(signalService.listSignalEvents).toHaveBeenCalledWith('s1', expect.any(AbortSignal))
    unmount()

    renderItem(buyingSignal(), { members: [ADA] })
    await userEvent.click(screen.getByRole('button', { name: 'Show history' }))
    expect(await screen.findByText(/Ada Lovelace/)).toBeInTheDocument()
    await userEvent.click(screen.getByRole('button', { name: 'Hide history' }))
    expect(screen.queryByRole('list', { name: 'Signal history' })).not.toBeInTheDocument()
  })
})
