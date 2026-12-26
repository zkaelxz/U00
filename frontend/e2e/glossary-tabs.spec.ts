import { expect, test, type Page } from '@playwright/test'
import { glossaryTab, glossaryTermsFold, type GlossaryTabName } from './glossaryTabs'
import { glossarySetup, TERM } from './glossaryScanMocks'
import { mockLanguagePacks } from './languagePacksMocks'
import { gotoTranslate } from './translateTabs'

// The Glossary panel under one level of tabs: Terms | Find terms | Names | Re-translate, with Instructions and
// Word replacements as folds at the foot of Terms and the packs under Find terms. Terms, instructions and the
// scans are mocked.

test.use({ viewport: { width: 1280, height: 800 } })

test.afterEach(async ({ page }) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' })
})

const TABS: GlossaryTabName[] = ['Terms', 'Find terms', 'Names', 'Re-translate']
const region = (page: Page) => page.getByRole('region', { name: 'Glossary' })

async function open(page: Page, opts: Parameters<typeof glossarySetup>[1] = {}) {
  await glossarySetup(page, opts)
  await page.route('**/api/glossary/dramas/1/from-lines', (r) => r.fulfill({ json: { job_id: '', status: 'idle', progress: 0, message: '', proposals: null, run_id: null } }))
  await gotoTranslate(page, 'glossary')
  await expect(region(page).getByRole('tab', { name: 'Terms', exact: true })).toBeVisible()
}

test('four tabs in one row, and no other tab row inside the Glossary', async ({ page }) => {
  await open(page)
  await expect(region(page).getByRole('tablist')).toHaveCount(1)
  await expect(region(page).getByRole('tab')).toHaveText(TABS)
  await expect(region(page).getByRole('tab', { name: 'Terms', exact: true })).toHaveAttribute('aria-selected', 'true')
})

test('adding a term the glossary has opens that term with everything saved on it', async ({ page }) => {
  const saved = { ...TERM, notes: 'the priest', aliases: ['耶蘇'] }
  const posts: { id?: number }[] = []
  await open(page)
  await page.route('**/api/glossary/dramas/1/terms', (route) => {
    if (route.request().method() === 'GET') return route.fulfill({ json: [saved] })
    const body = route.request().postDataJSON() as { id?: number }
    posts.push(body)
    return body.id
      ? route.fulfill({ json: { ...saved, ...body } })
      : route.fulfill({ status: 409, json: { error: { code: 'conflict', message: 'The glossary already has that term.', details: { reason: 'term_exists', term_id: saved.id } } } })
  })
  await region(page).getByRole('searchbox').fill('nothing like it')
  await region(page).getByRole('button', { name: 'Add term' }).click()
  const add = page.getByRole('group', { name: 'Add term' })
  await add.getByRole('textbox', { name: 'Original', exact: true }).fill('ヤソ')
  await add.getByRole('textbox', { name: 'Translation', exact: true }).fill('Jesus')
  await add.getByRole('button', { name: 'Save term' }).click()
  await expect(add.getByRole('alert')).toHaveText('“ヤソ” is already in the glossary as “Yaso”.')

  await add.getByRole('button', { name: 'Edit the existing term' }).click()
  const edit = page.getByRole('group', { name: 'Edit term' })
  await expect(edit.getByRole('textbox', { name: 'Translation', exact: true })).toHaveValue('Jesus')
  await expect(edit.getByRole('textbox', { name: 'Notes' })).toHaveValue('the priest')
  expect(posts).toHaveLength(1)
  await edit.getByRole('button', { name: 'Save term' }).click()
  await expect(edit).toHaveCount(0)
  expect(posts[1]).toMatchObject({ id: saved.id, term_translation: 'Jesus', notes: 'the priest', aliases: ['耶蘇'] })
})

test('the last tab is remembered for the title, and another title starts on Terms', async ({ page }) => {
  await open(page)
  await glossaryTab(page, 'Names')
  await page.reload()
  await expect(region(page).getByRole('tab', { name: 'Names', exact: true })).toHaveAttribute('aria-selected', 'true')
  await expect(region(page).getByRole('button', { name: 'Find possible names' })).toBeVisible()
  const other = await page.evaluate(() => Object.keys(localStorage).filter((k) => k.startsWith('baihe.pref.glossary.ui.')))
  expect(other).toEqual(['baihe.pref.glossary.ui.1'])
})

test('Instructions: project and series are saved separately, each with a count and a set/not set line', async ({ page }) => {
  await glossarySetup(page)
  const saved: { scope: string; body: unknown }[] = []
  let project = ''
  let series = ''
  await page.route('**/api/glossary/dramas/1/instructions', (route) => route.fulfill({ json: { project_instructions: project, series_instructions: series } }))
  await page.route('**/api/glossary/dramas/1/instructions/*', (route) => {
    const scope = route.request().url().split('/').pop()!
    const body = route.request().postDataJSON() as { text: string }
    saved.push({ scope, body })
    if (scope === 'project') project = body.text
    else series = body.text
    return route.fulfill({ json: { project_instructions: project, series_instructions: series } })
  })
  await page.route('**/api/glossary/dramas/1/from-lines', (r) => r.fulfill({ json: { job_id: '', status: 'idle', progress: 0, message: '', proposals: null, run_id: null } }))
  await gotoTranslate(page, 'glossary')
  await glossaryTermsFold(page, 'Instructions')
  const state = page.getByTestId('instructions-state')
  await expect(state).toHaveText('Title: not set · Series: not set')

  await page.getByLabel('Title instructions').fill('Keep honorifics')
  await expect(page.getByTestId('project-instructions-count')).toHaveText('15 characters')
  // Typing alone claims nothing: the line follows what was saved.
  await expect(state).toHaveText('Title: not set · Series: not set')
  await page.getByRole('button', { name: 'Save title instructions' }).click()
  await expect(state).toHaveText('Title: set, 15 characters · Series: not set')
  expect(saved).toEqual([{ scope: 'project', body: { text: 'Keep honorifics' } }])

  await region(page).getByText('Series instructions', { exact: true }).first().click()
  await page.getByLabel('Series instructions').fill('Names stay in pinyin')
  await expect(page.getByTestId('series-instructions-count')).toHaveText('20 characters')
  await page.getByRole('button', { name: 'Save series instructions' }).click()
  await expect(state).toHaveText('Title: set, 15 characters · Series: set, 20 characters')
  expect(saved.map((s) => s.scope)).toEqual(['project', 'series'])
})

test('Instructions and Word replacements are closed folds at the foot of Terms, each with its state', async ({ page }) => {
  await open(page)
  const foldOf = (title: string) => region(page).locator('details.section', {
    has: page.locator('.section-title', { hasText: new RegExp(`^${title}$`) }),
  })
  await expect(foldOf('Instructions')).not.toHaveAttribute('open', '')
  await expect(foldOf('Instructions').locator(':scope > summary .section-summary')).toHaveText('Title: not set · Series: not set')
  await expect(foldOf('Word replacements')).not.toHaveAttribute('open', '')
  await expect(foldOf('Word replacements').locator(':scope > summary .section-summary')).toHaveText('None yet')
})

test('Instructions: the first card is open the first time and the rest closed', async ({ page }) => {
  await open(page)
  await glossaryTermsFold(page, 'Instructions')
  const sections = region(page).locator('details.section', { has: page.locator(':scope > summary .section-title', { hasText: / instructions$/ }) })
  await expect(sections).toHaveCount(2)
  await expect(sections.nth(0)).toHaveAttribute('open', '')
  await expect(sections.nth(1)).not.toHaveAttribute('open', '')
  await expect(sections.nth(1).locator('.section-summary')).toHaveText('Not set')
})

test('a row action on Terms opens its panel on Names', async ({ page }) => {
  await open(page)
  await region(page).getByRole('button', { name: 'Find similar spellings of ヤソ' }).click()
  await expect(region(page).getByRole('tab', { name: 'Names', exact: true })).toHaveAttribute('aria-selected', 'true')
  await expect(region(page).getByRole('region', { name: 'Similar spellings of ヤソ' })).toBeVisible()
})

test('tabs with nothing to act on say why', async ({ page }) => {
  await open(page, { terms: [], series: false })
  await expect(region(page).getByRole('note').filter({ hasText: "This title isn't in a series" })).toBeVisible()
  await expect(region(page).getByText('No terms yet. Add this title to a series first')).toHaveCount(0)
  await glossaryTab(page, 'Re-translate')
  await expect(region(page).getByRole('status').filter({ hasText: 'Add this title to a series first' })).toBeVisible()
  await glossaryTermsFold(page, 'Instructions')
  await expect(page.getByText('Series instructions need a series')).toBeVisible()
})

test('Re-translate shows the list button once the title has terms', async ({ page }) => {
  await open(page)
  await glossaryTab(page, 'Re-translate')
  await expect(region(page).getByRole('button', { name: 'Re-translate lines affected by the glossary…' })).toBeVisible()
})

for (const scheme of ['light', 'dark'] as const) {
  test(`each tab is about one screen and does not scroll sideways (${scheme})`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme })
    await open(page)
    for (const name of TABS) {
      await glossaryTab(page, name)
      const box = await region(page).boundingBox()
      expect(box!.height, `${name} tab height`).toBeLessThanOrEqual(800)
      const { scroll, client } = await page.evaluate(() => ({
        scroll: document.documentElement.scrollWidth,
        client: document.documentElement.clientWidth,
      }))
      expect(scroll, `${name} scrolls sideways`).toBeLessThanOrEqual(client)
    }
  })
}

test('Find terms holds Language packs and VTuber names after Import or export', async ({ page }) => {
  await mockLanguagePacks(page)
  await open(page)
  const packs = region(page).getByText('Language packs', { exact: true })
  const vtubers = region(page).getByText('VTuber names', { exact: true })
  await expect(packs).toBeHidden()
  await expect(vtubers).toBeHidden()
  await glossaryTab(page, 'Find terms')
  await expect(packs).toBeVisible()
  await expect(vtubers).toBeVisible()
  // Both cards start folded so the tab stays one screen; opening one shows its body.
  await expect(region(page).getByText('Starter packs, review them.')).toBeHidden()
  await packs.click()
  await expect(region(page).getByText('Starter packs, review them.')).toBeVisible()
  await expect(region(page).getByText('A personal list of VTuber names')).toBeHidden()
  await page.reload()
  await expect(region(page).getByRole('tab', { name: /^Find terms/ })).toHaveAttribute('aria-selected', 'true')
  await expect(packs).toBeVisible()
})

test('searching the Terms table narrows it and says how many match', async ({ page }) => {
  const t = (id: number, o: string, en: string) => ({ ...TERM, id, term_original: o, term_translation: en })
  await open(page, { terms: [t(11, '姑姑', 'Auntie'), t(12, '畢藍', 'Bi Lan')] })
  await expect(region(page).getByRole('status').filter({ hasText: '2 terms' })).toBeVisible()
  await region(page).getByLabel('Search terms').fill('auntie')
  await expect(region(page).getByRole('status').filter({ hasText: '1 of 2 terms' })).toBeVisible()
  await expect(region(page).getByLabel('Select 畢藍')).toHaveCount(0)
})
