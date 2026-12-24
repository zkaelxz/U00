import type { Page } from '@playwright/test'

import { expect, test } from './fixtures'
import { expectTargetsAtLeast44, installHitArea } from './hitArea'
import { animationsSettled, expectNoSidewaysScroll, guardWrites } from './mockHelpers'
import { ROUTE_SWEEP } from './routeSweep'

// Every page of the app on a phone, held to the few rules no page may break. A page's own behaviour has its own spec.

const SIZES = [{ width: 390, height: 844 }, { width: 360, height: 740 }]

// The controls of the header and the phone bar that something else lies over: a tap on their middle lands on that instead.
const covered = (page: Page) =>
  page.locator('.app-header :is(a, button, summary), .phone-bar :is(a, button)').evaluateAll((els) => els
    .filter((el) => (el as HTMLElement).offsetParent !== null)
    .filter((el) => {
      const box = el.getBoundingClientRect()
      return !el.contains(document.elementFromPoint(box.left + box.width / 2, box.top + box.height / 2))
    })
    .map((el) => (el.getAttribute('aria-label') ?? el.textContent ?? el.tagName).trim()))

// The page's last control once everything is scrolled to its end, and what lies over it (null: it can be tapped).
const lastControl = (page: Page) =>
  page.evaluate(() => {
    const pinned = (el: Element | null): boolean => !!el && (['fixed', 'sticky'].includes(getComputedStyle(el).position) || pinned(el.parentElement))
    const controls = [...document.querySelectorAll('main :is(a[href], button, input, select, textarea, summary, [tabindex="0"])')]
      .filter((el) => el.checkVisibility({ visibilityProperty: true }) && el.getBoundingClientRect().width > 1 && !el.matches(':disabled') && !el.closest('[inert]') && !pinned(el))
    window.scrollTo(0, document.documentElement.scrollHeight)
    const last = controls.at(-1)
    if (!last) return { name: null, over: null }
    last.scrollIntoView({ block: 'nearest' })
    const box = last.getBoundingClientRect()
    const at = document.elementFromPoint(box.left + box.width / 2, box.bottom - 2)
    const free = !!at && (last.contains(at) || at.contains(last) || !!at.closest('label')?.contains(last))
    return { name: (last.getAttribute('aria-label') ?? last.textContent ?? last.tagName).trim().slice(0, 60), over: free ? null : at?.outerHTML.slice(0, 120) ?? 'off screen' }
  })

for (const [name, entry] of Object.entries(ROUTE_SWEEP)) {
  test(`${name}: nothing breaks, scrolls sideways or hides under a bar`, async ({ page }) => {
    const errors: string[] = []
    page.on('pageerror', (e) => errors.push(e.message))
    // The seeded server refuses the push stream (429); the app polls instead.
    page.on('console', (m) => { if (m.type() === 'error' && !m.location().url.includes('/api/events')) errors.push(`${m.text()} ${m.location().url}`) })
    await installHitArea(page)
    await guardWrites(page)
    await entry.mocks?.(page)
    await page.setViewportSize(SIZES[0])
    await page.goto(`/${entry.hash}`)
    await page.waitForLoadState('networkidle')
    for (const size of SIZES) {
      await page.setViewportSize(size)
      const at = `${size.width}px`
      await page.evaluate(() => window.scrollTo(0, 0))
      await animationsSettled(page)
      await expect.soft(page.getByRole('heading', { level: 1 }), `${at}: heading`).toBeInViewport()
      await expectNoSidewaysScroll(page)
      await expectTargetsAtLeast44(page.locator('body'), '.app-header :is(a, button, summary), .phone-bar :is(a, button), main .btn-primary')
      expect.soft(await covered(page), `${at}: covered`).toEqual([])
      expect.soft((await lastControl(page)).over, `${at}: over the last control`).toBeNull()
    }
    expect.soft(errors).toEqual([])
  })
}
