/** A line's ⋯ actions in specs that run at both sizes: a menu under the button at 1280px and wider, a sheet below that. */
import type { Page } from '@playwright/test'

const wide = (page: Page) => (page.viewportSize()?.width ?? 0) >= 1280

export const lineActions = (page: Page, name: string | RegExp) => page.getByRole(wide(page) ? 'menu' : 'dialog', { name })

export const lineAction = (page: Page, sheet: string | RegExp, name: string | RegExp) =>
  lineActions(page, sheet).getByRole(wide(page) ? 'menuitem' : 'button', { name })
