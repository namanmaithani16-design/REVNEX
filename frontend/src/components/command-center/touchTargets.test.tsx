import { render, screen } from '@testing-library/react'
import { describe, expect, it, vi } from 'vitest'

import {
  TOUCH_ICON_BUTTON,
  TOUCH_LINE_PLACEHOLDER,
  TOUCH_PILL,
  TOUCH_TEXT_CONTROL,
} from '../../lib/touchTargets'
import { nextAction } from '../../test/priorityFixtures'
import { renderWithAuth } from '../../test/renderWithAuth'
import { buyingSignal } from '../../test/signalFixtures'
import { Pagination } from '../ui/Pagination'
import { PriorityRowsSkeleton } from './LayoutSkeletons'
import { NextActionItem } from './NextActionItem'
import { PriorityWhy } from './PriorityWhy'
import { SignalItem } from './SignalItem'
import { SuggestionsChip } from './priorityPanelParts'

vi.mock('../../services/intelligenceService')
vi.mock('../../services/signalService')

/** Every class of `contract` is on the element (order-independent). */
function expectClasses(element: HTMLElement, contract: string) {
  for (const name of contract.split(' ')) expect(element.classList.contains(name), name).toBe(true)
}

/** "min-h-6 … pointer-coarse:min-h-10" -> { base: '6', coarse: '10' } (heights in Tailwind units). */
function heights(contract: string, prefix: 'min-h' | 'h') {
  const token = (variant: string) =>
    contract
      .split(' ')
      .find((name) => name.startsWith(`${variant}${prefix}-`))
      ?.slice(`${variant}${prefix}-`.length)
  return { base: token(''), coarse: token('pointer-coarse:') }
}

describe('touch targets (Sprint 5.3e, tablets)', () => {
  it('controls are 24px tall with a mouse and 40px on touch; placeholders use the SAME heights (CLS)', () => {
    expect(heights(TOUCH_TEXT_CONTROL, 'min-h')).toEqual({ base: '6', coarse: '10' })
    expect(heights(TOUCH_LINE_PLACEHOLDER, 'h')).toEqual(heights(TOUCH_TEXT_CONTROL, 'min-h'))
    expect(heights(TOUCH_PILL, 'min-h')).toEqual({ base: '6', coarse: '10' })
    // 16px icon + 2 x 12px padding = 40px on touch.
    expect(TOUCH_ICON_BUTTON).toContain('pointer-coarse:p-3')
  })

  it('"Why?" keeps its accessible name and gets the larger hit area; its placeholder line matches', () => {
    render(<PriorityWhy kind="company" id="c1" name="Acme" />)
    const summary = screen.getByText('Why?')
    expect(summary).toHaveAccessibleName('Why: Acme')
    expectClasses(summary, TOUCH_TEXT_CONTROL)

    render(<PriorityRowsSkeleton label="Loading priority accounts…" rows={1} />)
    expectClasses(screen.getByTestId('why-line-placeholder'), TOUCH_LINE_PLACEHOLDER)
  })

  it('Next actions: "Evidence" and "Why? (live)" have the larger hit area', () => {
    renderWithAuth(
      <ul>
        <NextActionItem
          action={nextAction('update_close_date', 'opportunity', 'o1', 'Update the close date', 'current', {
            evidence: [{ type: 'opportunity', id: 'o1', field: 'expected_close_date', value: '2026-11-21' }],
          })}
        />
      </ul>,
    )
    expectClasses(screen.getByText('Evidence (1)'), TOUCH_TEXT_CONTROL)
    expectClasses(screen.getByText('Why? (live)'), TOUCH_TEXT_CONTROL)
  })

  it('Signals: "Show history" is a button with the larger hit area and the same name', () => {
    renderWithAuth(
      <ul>
        <SignalItem signal={buyingSignal()} canOpenCompany members={null} />
      </ul>,
    )
    const button = screen.getByRole('button', { name: 'Show history' })
    expect(button).toHaveAttribute('aria-expanded', 'false')
    expectClasses(button, TOUCH_TEXT_CONTROL)
  })

  it('the suggestions chip and the pagination arrows keep their names and get larger hit areas', () => {
    renderWithAuth(<SuggestionsChip actions={[nextAction('schedule_meeting', 'company', 'c1', 'Meet')]} name="Acme" />)
    expectClasses(screen.getByRole('link', { name: '1 suggestion for Acme: see Next actions' }), TOUCH_PILL)

    render(<Pagination page={2} pageSize={10} total={30} onPageChange={vi.fn()} />)
    for (const name of ['Previous page', 'Next page']) {
      expectClasses(screen.getByRole('button', { name }), TOUCH_ICON_BUTTON)
    }
  })
})
