/**
 * Touch-target sizes (Sprint 5.3e, tablets / touch screens). Small text
 * controls are at least 24px tall for a mouse (WCAG 2.2 AA target size) and
 * 40px on coarse pointers (`pointer-coarse:`, i.e. touch), so desktop layouts
 * stay compact. Loading placeholders use the matching line height, so rows do
 * not change height when the real controls appear (CLS).
 *
 * Tailwind reads these literal class names from this file.
 */

/** A text-only control (e.g. a <summary> "Why?"): taller hit area, same text size. */
export const TOUCH_TEXT_CONTROL = 'min-h-6 leading-6 pointer-coarse:min-h-10 pointer-coarse:leading-10'

/** The placeholder line that stands in for one TOUCH_TEXT_CONTROL while loading. */
export const TOUCH_LINE_PLACEHOLDER = 'h-6 pointer-coarse:h-10'

/** A compact pill / inline control (e.g. the suggestions chip). */
export const TOUCH_PILL = 'min-h-6 pointer-coarse:min-h-10 pointer-coarse:px-3'

/** An icon-only button (16px icon): 28px with a mouse, 40px on touch. */
export const TOUCH_ICON_BUTTON = 'p-1.5 pointer-coarse:p-3'
