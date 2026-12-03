import { useEffect, type RefObject } from 'react'

/** Tailwind `xl` (1280px): from here the sidebar is permanent, never a drawer. */
export const PERMANENT_SIDEBAR_QUERY = '(min-width: 80rem)'

const FOCUSABLE = 'a[href], button:not([disabled])'

/**
 * Modal behaviour of the navigation drawer while it is open: focus moves in
 * and stays in (Tab / Shift+Tab), Escape closes, the page behind does not
 * scroll, and closing returns focus to the menu button. The caller makes the
 * page behind `inert`.
 *
 * * `onClose` must be stable (useCallback): a new one would restart the effect.
 * * Focus returns to `triggerRef`, not to "the previously focused element":
 *   StrictMode runs effects twice, and Safari does not focus clicked buttons.
 * * Growing the window to the permanent-sidebar width closes the drawer, so
 *   the page is never left inert next to a permanent sidebar.
 */
export function useModalDrawer({
  open,
  onClose,
  drawerRef,
  triggerRef,
}: {
  open: boolean
  onClose: () => void
  drawerRef: RefObject<HTMLElement | null>
  triggerRef: RefObject<HTMLElement | null>
}) {
  useEffect(() => {
    if (!open) return
    const drawer = drawerRef.current
    const trigger = triggerRef.current
    const focusables = () => Array.from(drawer?.querySelectorAll<HTMLElement>(FOCUSABLE) ?? [])

    // preventScroll: the drawer is still sliding in.
    focusables()[0]?.focus({ preventScroll: true })

    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        onClose()
        return
      }
      if (event.key !== 'Tab') return
      const items = focusables()
      const first = items[0]
      const last = items.at(-1)
      if (!first || !last) return
      const active = document.activeElement
      const outside = !drawer?.contains(active)
      if (event.shiftKey && (active === first || outside)) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && (active === last || outside)) {
        event.preventDefault()
        first.focus()
      }
    }
    document.addEventListener('keydown', onKeyDown)

    const permanent = window.matchMedia(PERMANENT_SIDEBAR_QUERY)
    const onWidthChange = () => {
      if (permanent.matches) onClose()
    }
    permanent.addEventListener('change', onWidthChange)

    // Lock page scrolling; the padding replaces the scrollbar, so nothing shifts.
    const { overflow, paddingRight } = document.body.style
    const scrollbar = window.innerWidth - document.documentElement.clientWidth
    document.body.style.overflow = 'hidden'
    if (scrollbar > 0) document.body.style.paddingRight = `${String(scrollbar)}px`

    return () => {
      document.removeEventListener('keydown', onKeyDown)
      permanent.removeEventListener('change', onWidthChange)
      document.body.style.overflow = overflow
      document.body.style.paddingRight = paddingRight
      // Runs after the commit that removed `inert` from the page.
      trigger?.focus({ preventScroll: true })
    }
  }, [open, onClose, drawerRef, triggerRef])
}
