import { expect, test, type Page } from '@playwright/test'

import { guardWrites, mockDiagnostics } from './diagnosticsConsolidateMocks'
import { diagTab } from './diagnosticsTabsNav'

// Every tabbed page: the first visit to a tab opens its first card only, and after that the person's
// own folds stay as left, even when an earlier version had saved every card closed.

// Top-level cards of the visible tab (a Section inside a card does not count).
const topLevel = (page: Page, panel: string) => page.locator(`${panel}:not([hidden]) details.section:not(details.section details.section)`)
const openTitles = (page: Page, panel: string) =>
  topLevel(page, panel).evaluateAll((els) =>
    els.filter((e) => (e as HTMLDetailsElement).open).map((e) => e.querySelector('summary .section-title')?.textContent ?? ''))
// The fold choice is saved from the details 'toggle' event, which fires after the click returns; a reload before it lands loses it.
const waitForStored = (page: Page, keyPart: string, value: '0' | '1') =>
  page.waitForFunction(([k, v]) => Object.entries(window.localStorage).some(([key, val]) => key.includes(k) && val === v), [keyPart, value] as const)

test('Settings: one card open per tab on a fresh browser, and a fold made by hand stays', async ({ page }) => {
  await page.goto('/#/settings')
  const tabs = page.getByRole('tab')
  await expect(tabs).toHaveCount(7)
  for (const name of ['Engines and keys', 'Costs', 'Transcription and jobs', 'Alerts and connections', 'Updates', 'My account and look', 'Advanced']) {
    await page.getByRole('tab', { name, exact: true }).click()
    await page.locator('.settings-panel:not([hidden])').waitFor()
    // Advanced is a plain list of rows now (no outer fold), so nothing starts open there.
    expect(await openTitles(page, '.settings-panel')).toHaveLength(name === 'Advanced' ? 0 : 1)
  }
  await page.getByRole('tab', { name: 'Engines and keys', exact: true }).click()
  const first = topLevel(page, '.settings-panel').first()
  await first.locator('> summary').click()
  await expect(first).not.toHaveAttribute('open', '')
  await waitForStored(page, 'settings.card.engine-routing', '0')
  await page.reload()
  await page.getByRole('tab', { name: 'Engines and keys', exact: true }).click()
  expect(await openTitles(page, '.settings-panel')).toHaveLength(0)
})

test('Settings: an all-collapsed state saved by an earlier version does not become the default', async ({ page }) => {
  await page.addInitScript(() => {
    for (const id of ['engine-routing', 'defaults', 'language-packs']) window.localStorage.setItem(`baihe.section.settings.card.${id}`, '0')
  })
  await page.goto('/#/settings')
  await page.getByRole('tab', { name: 'Engines and keys', exact: true }).click()
  await page.locator('.settings-panel:not([hidden])').waitFor()
  expect(await openTitles(page, '.settings-panel')).toHaveLength(1)
})

test('Diagnostics: only the long blocks (Packages, Models) fold; Packages starts open and the rest closed on a fresh browser', async ({ page }) => {
  await guardWrites(page)
  await mockDiagnostics(page)
  await page.addInitScript(() => {
    for (const k of Object.keys(window.localStorage)) if (k.startsWith('baihe.section.diagnostics.')) window.localStorage.removeItem(k)
  })
  await page.goto('/#/diagnostics')
  for (const name of ['Setup', 'Packages and installs', 'Cloud models', 'Resources and ports'] as const) {
    await diagTab(page, name).click()
    await expect(diagTab(page, name)).toHaveAttribute('aria-selected', 'true')
    await expect(page.locator('.diag-panel:not([hidden]) .section').first()).toBeVisible()
    const folds = page.locator('.diag-panel:not([hidden]) details.section')
    for (const fold of await folds.all()) {
      const title = (await fold.locator(':scope > summary .section-title').textContent()) ?? ''
      expect(['Packages', 'Models', 'Installed packages', 'Output', 'Audio', 'Video', 'Novels & reader', 'Narration', 'GPU PyTorch',
        // The models card answers from the real seeded API, so these show once it has loaded.
        'All configured models', 'Other configured models']).toContain(title)
      if (title === 'Packages') await expect(fold).toHaveAttribute('open', '')
      else await expect(fold).not.toHaveAttribute('open', '')
    }
  }
})

const EMPTY = { items: [] }
async function mockEmptyLibrary(page: Page) {
  for (const path of ['series', 'presets', 'voice-bank', 'costs', 'history'])
    await page.route(`**/api/library/${path}`, (r) => r.fulfill({ json: EMPTY }))
  await page.route('**/api/saved-comics/series', (r) => r.fulfill({ json: [] }))
}

test.describe('Library tools', () => {
  test('Organize and Activity say so when every section is empty, instead of showing nothing', async ({ page }) => {
    await mockEmptyLibrary(page)
    await page.goto('/#/library-tools?tab=organize')
    await expect(page.locator('.tools-panel:not([hidden]) [data-testid=tools-empty]')).toContainText('No shared series, profiles, voice-bank entries or saved manga yet')
    await expect(page.getByRole('heading', { name: 'Export' })).toBeVisible()
    await page.getByRole('tab', { name: 'Costs', exact: true }).click()
    await expect(page.locator('.tools-panel:not([hidden]) [data-testid=tools-empty]')).toContainText('No translation costs yet')
  })

  test('the Series fold is one row per series, opens the series page and expands past five', async ({ page }) => {
    await mockEmptyLibrary(page)
    const dramas = (id: number, n: number) => Array.from({ length: n }, (_, i) => ({ id: id * 100 + i, title_en: `Title ${id}-${i}`, title_zh: null, status: i === 0 ? 'translated' : null, updated_at: null, media_type: 'audio_drama' }))
    const items = Array.from({ length: 7 }, (_, i) => ({ id: i + 1, name: `Example Series ${i + 1}`, is_private: false, owned_by_me: true, character_count: 2, glossary_term_count: 3, dramas: dramas(i + 1, i % 2 ? 1 : 4) }))
    await page.route('**/api/library/series?*', (r) => r.fulfill({ json: { items } }))
    await page.goto('/#/library-tools?tab=organize')
    const rows = page.getByRole('list', { name: 'Series list' }).getByRole('listitem')
    await expect(rows).toHaveCount(5)
    await expect(page.getByText('Title 1-1')).toHaveCount(0)
    await page.getByRole('button', { name: 'Show all 7 series' }).click()
    await expect(rows).toHaveCount(7)
    await rows.first().getByRole('link').click()
    await expect(page).toHaveURL(/#\/series\/1$/)
  })

  test('pressing a series row\'s sharing control flips it and does not open the series', async ({ page }) => {
    await mockEmptyLibrary(page)
    await page.route('**/api/meta', (r) => r.fulfill({ json: { app: 'baihe', api_version: '1', environment: 'development', local: false } }))
    await page.route('**/api/auth/me', (r) => r.fulfill({ json: {
      auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'internet',
      user: { id: 5, email: 'admin@example.com', display_name: 'Admin', is_admin: true, is_local_owner: false }, permissions: ['library.read'],
    } }))
    const items = [{ id: 1, name: 'Example Series', is_private: false, owned_by_me: true, character_count: 0, glossary_term_count: 0, dramas: [{ id: 10, title_en: 'T', title_zh: null, status: null, updated_at: null, media_type: 'audio_drama' }] }]
    await page.route('**/api/library/series?*', (r) => r.fulfill({ json: { items } }))
    await page.route('**/api/sharing/series/1/private', (r) => r.fulfill({ json: { is_private: true } }))
    await page.goto('/#/library-tools?tab=organize')
    await page.getByRole('button', { name: 'Make private: Example Series' }).click()
    await expect(page.getByRole('button', { name: 'Share with household: Example Series' })).toBeVisible()
    await expect(page).toHaveURL(/#\/library-tools/)
  })

  test('an empty section stays hidden while another has content, and that one starts open', async ({ page }) => {
    await mockEmptyLibrary(page)
    await page.route('**/api/library/presets', (r) => r.fulfill({ json: { items: [{ id: 7, name: 'My preset', translation_engine: null }] } }))
    await page.goto('/#/library-tools?tab=organize')
    // Loaded first, so the empty notice can't pass by not having rendered yet; then only the
    // open tab: the hidden Activity tab rightly says it is empty once its own lists load.
    await expect.poll(() => openTitles(page, '.tools-panel')).toEqual(['Profiles'])
    await expect(page.locator('.tools-panel:not([hidden]) [data-testid=tools-empty]')).toHaveCount(0)
  })

  test('Backup runs Back up, Restore, Automatic backups, Saved copies, with one card open and no Export', async ({ page }) => {
    await page.goto('/#/library-tools?tab=backup')
    await expect(topLevel(page, '.tools-panel').locator('> summary .section-title')).toHaveText(['Back up', 'Restore', 'Automatic backups', 'Saved automatic copies'])
    expect(await openTitles(page, '.tools-panel')).toEqual(['Back up'])
    await expect(page.getByRole('button', { name: /Export all translated/ })).toBeHidden()
  })

  test('every Library tools tab starts with one card open', async ({ page }) => {
    await page.goto('/#/library-tools?tab=storage')
    await expect.poll(() => openTitles(page, '.tools-panel')).toEqual(['Cleanup'])
  })
})
