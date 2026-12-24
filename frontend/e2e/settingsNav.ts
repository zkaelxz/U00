import type { Locator, Page } from '@playwright/test'
import { pickTab } from './tabPicker'

export type SettingsTabName =
  | 'Engines and keys'
  | 'Costs'
  | 'Transcription and jobs'
  | 'Alerts and connections'
  | 'Updates'
  | 'My account and look'
  | 'Advanced'

// Settings shows one tab at a time (the choice is remembered per browser); a spec for a card opens the tab that holds it.
// It also presses Expand all, so a spec can use any card of the tab however the tab starts; the starting
// state and the remembered state are covered by settings-tabs.spec.ts.
export async function openSettingsGroups(page: Page, tab: SettingsTabName) {
  // Members see no tab row at all (they get the My account and look cards only); the tabs (a picker on a phone) also wait for the settings call.
  // A tab's name goes on with "1 to look at" while a card on it needs a look, so only its start is matched.
  const name = new RegExp(`^${tab}`)
  const bar = page.getByRole('tab', { name }).or(page.locator('.ui-tab-picker-btn')).or(page.locator('.ui-phone-back-btn'))
  if ((await bar.first().waitFor({ state: 'visible', timeout: 4000 }).then(() => true, () => false))) {
    await pickTab(page, name, 'Settings')
    await page.locator('.settings-panel:not([hidden])').waitFor()
  }
  // On a phone the two buttons sit in a small menu.
  // The one button reads "Collapse all" when the tab is already fully open, so there is nothing to press.
  const expandAll = page.getByRole('button', { name: 'Expand all' })
  const collapseAll = page.getByRole('button', { name: 'Collapse all' })
  if (!(await expandAll.or(collapseAll).first().isVisible())) await page.getByText('Expand / collapse', { exact: true }).click()
  if (await expandAll.isVisible()) await expandAll.click()
  // A card's help icon can land under the pointer, which opens its tooltip.
  await page.mouse.move(0, 0)
}

// Every page link lives in the same registry-driven <nav aria-label="Main">: in the rail from 641px up, inside the
// drawer below that (only while the drawer is open).
export const navLink = (page: Page, name: string): Locator =>
  page.getByRole('navigation', { name: 'Main' }).getByRole('link', { name, exact: true })

// Opens the drawer when there is a Menu button (the header's) or a More button (the phone bar), at 640px and below; a no-op beside the rail,
// whose own Menu button on tablet widths is not needed to reach its links.
export async function openMenu(page: Page) {
  // The header (and with it the Menu button) only renders once the session has answered.
  await page.locator('.app-header').waitFor()
  if ((await page.locator('.app-rail').count()) > 0) return
  const button = page.getByRole('button', { name: /^(Menu|More)$/ })
  if ((await button.count()) === 0) return
  if ((await button.getAttribute('aria-expanded')) !== 'true') await button.click()
  await page.getByRole('dialog', { name: 'Main menu' }).waitFor()
}
