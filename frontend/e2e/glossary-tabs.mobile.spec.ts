import { expect, test } from '@playwright/test'
import { glossaryTab, type GlossaryTabName } from './glossaryTabs'
import { glossarySetup, heldScan, prop } from './glossaryScanMocks'
import { mockLanguagePacks } from './languagePacksMocks'
import { gotoTranslate } from './translateTabs'

// Phone project (390x844): the four tabs stay one row with 44px targets, every tab fits the width,
// and the scan banner fits.

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

const TABS: GlossaryTabName[] = ['Terms', 'Find terms', 'Names', 'Re-translate']

for (const scheme of ['light', 'dark'] as const) {
  test(`every Glossary tab fits the phone (${scheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme })
    await glossarySetup(page)
    const lines = heldScan({ status: 'done', progress: 1, proposals: [prop('魏婴', 'Wei Ying')] })
    await page.route('**/api/glossary/dramas/1/from-lines', lines.handler)
    await gotoTranslate(page, 'translate')
    const banner = page.getByTestId('glossary-scan-banner')
    await expect(banner).toContainText('Scan finished: 1 proposal to review')
    const bannerBox = await banner.getByRole('button').boundingBox()
    expect(bannerBox!.height).toBeGreaterThanOrEqual(44)
    for (const name of TABS) {
      await glossaryTab(page, name)
      const { scroll, client } = await page.evaluate(() => ({
        scroll: document.documentElement.scrollWidth,
        client: document.documentElement.clientWidth,
      }))
      expect(scroll, `${name} scrolls sideways`).toBeLessThanOrEqual(client)
    }
    // Four sections stay one row of tabs on a phone, each a full-height target.
    const glossary = page.getByRole('region', { name: 'Glossary' })
    await expect(glossary.locator('.ui-tab-picker-btn')).toHaveCount(0)
    for (const tab of await glossary.getByRole('tab').all()) {
      expect((await tab.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    }
  })
}

test('a running scan survives a reload on the phone', async ({ page }) => {
  await glossarySetup(page)
  const lines = heldScan({ status: 'running' })
  await page.route('**/api/glossary/dramas/1/from-lines', lines.handler)
  await gotoTranslate(page, 'translate')
  await expect(page.getByTestId('glossary-scan-banner')).toContainText('A glossary scan is running')
  await page.reload()
  await expect(page.getByTestId('glossary-scan-banner')).toContainText('A glossary scan is running')
})

test('Find terms shows both pack cards and fits the phone', async ({ page }) => {
  await mockLanguagePacks(page)
  await glossarySetup(page)
  await page.route('**/api/glossary/dramas/1/from-lines', (r) => r.fulfill({ json: { job_id: '', status: 'idle', progress: 0, message: '', proposals: null, run_id: null } }))
  await gotoTranslate(page, 'glossary')
  await glossaryTab(page, 'Find terms')
  const region = page.getByRole('region', { name: 'Glossary' })
  await expect(region.getByText('Language packs', { exact: true })).toBeVisible()
  await expect(region.getByText('VTuber names', { exact: true })).toBeVisible()
  const { scroll, client } = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth,
    client: document.documentElement.clientWidth,
  }))
  expect(scroll, 'Find terms scrolls sideways').toBeLessThanOrEqual(client)
})

test('the Terms tick boxes are drawn and big enough to tap, "Select all" included', async ({ page }) => {
  await glossarySetup(page)
  await gotoTranslate(page, 'translate')
  await glossaryTab(page, 'Terms')
  const glossary = page.getByRole('region', { name: 'Glossary' })
  await expect(glossary.locator('.glossary-table .glossary-check').last()).toBeVisible()
  await expect(glossary.getByText('Select all', { exact: true })).toBeVisible()
  for (const box of await glossary.locator('.glossary-table .glossary-check').all()) {
    const b = (await box.boundingBox())!
    expect(Math.min(b.width, b.height)).toBeGreaterThanOrEqual(44)
  }
  await glossary.getByRole('checkbox', { name: 'Select all terms' }).check()
  await expect(glossary.locator('tbody').getByRole('checkbox')).toBeChecked()
})
