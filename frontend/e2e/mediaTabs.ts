import { expect, type Locator, type Page } from '@playwright/test'

import { expectPickedTab, pickTab } from './tabPicker'

// Tools shares the Transcribe tab (as its Tools fold) and Credits the Details tab; each keeps its own panel, so a spec
// can still say which. Going to 'tools' or 'credits' opens that fold (Credits starts folded).
export type MediaTabName = 'add' | 'transcribe' | 'tools' | 'details' | 'credits'
export const TAB_LABEL: Record<MediaTabName, string> = { add: 'Add media', transcribe: 'Run', tools: 'Run', details: 'Details', credits: 'Details' }

/** Opens a title's Media stage on one sub-tab through the deep link. */
export async function gotoMedia(page: Page, tab: MediaTabName, id = 1) {
  await page.goto(`/#/drama/${id}/source?tab=${tab}`)
  // A phone shows the sections as a picker, not a tab row.
  await expectPickedTab(page, 'Media sections', new RegExp(`^${TAB_LABEL[tab]}( \\(unsaved changes\\))?$`))
  if (tab === 'tools') await openFold(mediaPanel(page, 'tools'), 'Tools')
  if (tab === 'credits') await openCreditsFold(page)
}

// A tab with unsaved edits carries "(unsaved changes)" in its name.
export const mediaTab = (page: Page, tab: MediaTabName) =>
  page.getByRole('tablist', { name: 'Media sections' }).getByRole('tab', { name: new RegExp(`^${TAB_LABEL[tab]}( \\(unsaved changes\\))?$`) })

/** Opens one sub-tab: a click on the tab row, or the picker a phone shows instead. */
export async function selectMediaTab(page: Page, tab: MediaTabName) {
  await pickTab(page, new RegExp(`^${TAB_LABEL[tab]}( \\(unsaved changes\\))?$`), 'Media sections')
  if (tab === 'tools') await openFold(mediaPanel(page, 'tools'), 'Tools')
  if (tab === 'credits') await openCreditsFold(page)
}

/** Opens one of a sub-tab's top folds by its title, leaving it open if it already is (the state is remembered). */
export async function openFold(panel: Locator, title: string) {
  const fold = panel.locator(':scope > details.section').filter({ has: panel.page().locator(':scope > summary > .section-title', { hasText: new RegExp(`^${title}$`) }) })
  if ((await fold.getAttribute('open')) === null) await fold.locator(':scope > summary').click()
  await expect(fold).toHaveAttribute('open', '')
}

/** Opens the Credits card (it sits in its own panel section, not directly under the tab body, and starts folded). */
export async function openCreditsFold(page: Page) {
  const fold = mediaPanel(page, 'credits').locator('details.section').filter({ has: page.locator(':scope > summary > .section-title', { hasText: /^Credits$/ }) })
  if ((await fold.getAttribute('open')) === null) await fold.locator(':scope > summary').click()
  await expect(fold).toHaveAttribute('open', '')
}

/** The visible body of one sub-tab. */
export const mediaPanel = (page: Page, tab: MediaTabName) => page.locator(`#media-panel-${tab}`)

/** Opens every fold in a sub-tab: their state is remembered, so a plain click could as well close one. */
export async function openAllFolds(scope: Locator) {
  const folds = scope.locator('details.section')
  // The Advanced options folds appear once the saved options load, ahead of the folds already there.
  if ((await scope.getAttribute('id')) === 'media-panel-tools') await scope.getByRole('region', { name: 'Advanced options' }).waitFor()
  // A tab may have no folds at all (Transcribe).
  await folds.first().waitFor({ state: 'visible', timeout: 3000 }).catch(() => undefined)
  for (let i = 0; i < (await folds.count()); i++) {
    const fold = folds.nth(i)
    if ((await fold.getAttribute('open')) !== null) continue
    await fold.locator(':scope > summary').click()
    await expect(fold).toHaveAttribute('open', '')
  }
}

/**
 * Holds a sub-tab to about one desktop screen (1.25 x the 800px viewport). Transcribe and Details each hold two
 * sections (with Tools and Credits under them), so the limit is applied per section: the page chrome plus that
 * section's own height must stay within it, and the whole page within one limit per section. One section growing
 * past the old limit still fails.
 */
export async function expectFitsScreens(page: Page, tab: MediaTabName, sections: MediaTabName[] = [tab], viewportHeight = 800) {
  const limit = viewportHeight * 1.25
  const { page: total, heights } = await page.evaluate((ids) => ({
    page: document.documentElement.scrollHeight,
    heights: ids.map((id) => document.getElementById(`media-panel-${id}`)?.getBoundingClientRect().height ?? 0),
  }), sections)
  const chrome = total - heights.reduce((a, b) => a + b, 0)
  heights.forEach((h, i) => expect(chrome + h, `${sections[i]}: page chrome plus this section`).toBeLessThanOrEqual(limit))
  expect(total, `${tab}: page height`).toBeLessThanOrEqual(limit * sections.length)
}

export async function expectNoSidewaysScroll(page: Page, what: string) {
  const { scroll, client } = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth,
    client: document.documentElement.clientWidth,
  }))
  expect(scroll, `${what}: page scrolls sideways`).toBeLessThanOrEqual(client)
}

/**
 * The titles of a sub-tab's top-level cards (folds not inside another fold) and whether each is open. The Run tab's
 * Tools fold only wraps the Tools panel, so the folds inside it count as that panel's top level.
 */
export async function topCards(panel: Locator): Promise<{ title: string; open: boolean }[]> {
  return panel.locator('details.section').evaluateAll((all) =>
    all
      .filter((d) => d.parentElement?.id !== 'media-panel-tools')
      .filter((d) => {
        const outer = d.parentElement?.closest('details.section')
        return !outer || outer.parentElement?.id === 'media-panel-tools'
      })
      .map((d) => ({ title: d.querySelector(':scope > summary > .section-title')?.textContent ?? '', open: (d as HTMLDetailsElement).open })))
}
