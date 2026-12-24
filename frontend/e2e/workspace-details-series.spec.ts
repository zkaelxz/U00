import { expect, test, type Page } from '@playwright/test'
import { openCreditsTab, openDetailsTab } from './source-groups'
import { gotoTranslate } from './translateTabs'

// Parity P10 (the rest of Edit details), P11 ("+ New series…") and X09 (the
// series picker in the glossary box). The drama read is the real seeded
// drama 2, served as stubbed copies; the metadata save is mocked so the
// seeded library is never changed.

async function stubTitle(page: Page, patch: Record<string, unknown>, asksToShare = false) {
  const drama = await (await page.request.get('/api/library/dramas/2')).json()
  const state = { current: { ...drama, ...patch } as Record<string, unknown> }
  await page.route('**/api/library/dramas/2', (r) => r.fulfill({ json: state.current }))
  const bodies: Record<string, unknown>[] = []
  // Series changes have their own route so a phone can still make them.
  await page.route(/\/api\/dramas\/2\/(metadata|series)$/, (r) => {
    const body = r.request().postDataJSON() as Record<string, unknown>
    bodies.push(body)
    const { expected = {}, confirm_share, ...fields } = body
    const refuse = (status: number, code: string, message: string, details: unknown) =>
      r.fulfill({ status, json: { error: { code, message, details } } })
    const changed = Object.entries(expected as Record<string, unknown>)
      .filter(([k, v]) => (state.current[k] || (typeof v === 'number' ? 0 : '')) !== v).map(([k]) => k)
    if (changed.length) return refuse(409, 'conflict', "This title's details changed since you opened them.", { fields: changed })
    if (asksToShare && fields.series_id === 7 && !confirm_share) {
      return refuse(422, 'invalid_input', 'This title is private.', { reason: 'confirm_share' })
    }
    const next: Record<string, unknown> = { ...state.current, ...fields }
    if ('new_series_name' in body) {
      delete next.new_series_name
      next.series_id = 41
    }
    if (body.series_id === 0) next.series_id = null
    state.current = next
    return r.fulfill({ json: next })
  })
  const item = (id: number, name: string) =>
    ({ id, name, is_private: false, owned_by_me: true, title_count: 0, glossary_term_count: 0 })
  await page.route('**/api/series', (r) =>
    r.fulfill({
      json: { items: [item(7, 'Seven'), ...(state.current.series_id === 41 ? [item(41, 'Saga')] : [])] },
    }),
  )
  return { bodies, state }
}
const stubDrama = async (page: Page, patch: Record<string, unknown>) => (await stubTitle(page, patch)).bodies

test('Edit details shows and saves genre, status, counts, source URL and episode summary', async ({ page }) => {
  const bodies = await stubDrama(page, {
    genre: 'xianxia', publication_status: 'ongoing', chapter_count: 120, episode_number: 2,
    source_url: 'https://example.com/d/2', episode_summary: 'Before.',
  })
  await page.goto('/#/drama/2/source')
  await openDetailsTab(page)
  await page.locator('.section-title', { hasText: 'More details' }).click()
  await expect(page.getByLabel('Chapter count', { exact: true })).toHaveValue('120')
  await expect(page.getByLabel('Source link (where you got it)', { exact: true })).toHaveValue('https://example.com/d/2')
  // Genre is on Credits; one draft covers both tabs, so the single Save below sends it too.
  await openCreditsTab(page)
  await expect(page.getByLabel('Genre', { exact: true })).toHaveValue('xianxia')
  await page.getByLabel('Genre', { exact: true }).fill('romance')
  await openDetailsTab(page)
  await page.getByLabel('Publication status', { exact: true }).selectOption('completed')
  await page.getByLabel('Chapter count', { exact: true }).fill('')
  await page.getByLabel('Episode number', { exact: true }).fill('3')
  await page.getByLabel('Running episode summary', { exact: true }).fill('After.')
  // A malformed count is caught, never read as "" (which would clear it).
  await page.getByLabel('Episode number', { exact: true }).fill('12e')
  await page.getByRole('button', { name: 'Save details' }).click()
  await expect(page.getByText('Enter a whole number, or leave it empty.')).toBeVisible()
  expect(bodies).toEqual([])
  await page.getByLabel('Episode number', { exact: true }).fill('3')
  await page.getByLabel('Source link (where you got it)', { exact: true }).fill('ftp://nope')
  await page.getByRole('button', { name: 'Save details' }).click()
  await expect(page.getByText('Start the link with http:// or https://.')).toBeVisible()
  expect(bodies).toEqual([])
  await page.getByLabel('Source link (where you got it)', { exact: true }).fill('https://example.org/d/2')
  await page.getByRole('button', { name: 'Save details' }).click()
  await expect.poll(() => bodies).toEqual([{
    genre: 'romance', source_url: 'https://example.org/d/2', episode_summary: 'After.',
    chapter_count: 0, episode_number: 3, publication_status: 'completed',
    expected: {
      genre: 'xianxia', source_url: 'https://example.com/d/2', episode_summary: 'Before.',
      chapter_count: 120, episode_number: 2, publication_status: 'ongoing',
    },
  }])
  await expect(page.getByRole('status').filter({ hasText: 'Details saved.' })).toBeVisible()
})

test('Details has the stream / release date and the source link outside the folded card', async ({ page }) => {
  const bodies = await stubDrama(page, { release_date: '2025-03-04', source_url: 'https://example.com/d/2' })
  await page.goto('/#/drama/2/source')
  await openDetailsTab(page)
  const date = page.getByLabel('Stream / release date', { exact: true })
  await expect(date).toHaveValue('2025-03-04')
  await expect(page.getByLabel('Source link (where you got it)', { exact: true })).toBeVisible()
  await expect(page.locator('.field-help-text', { hasText: 'The full link is kept for the PC owner' })).toHaveCount(1)
  await date.fill('2025-04-05')
  await page.getByRole('button', { name: 'Save details' }).click()
  await expect.poll(() => bodies).toEqual([{ release_date: '2025-04-05', expected: { release_date: '2025-03-04' } }])
  await date.fill('')
  await page.getByRole('button', { name: 'Save details' }).click()
  await expect.poll(() => bodies.at(-1)).toEqual({ release_date: '', expected: { release_date: '2025-04-05' } })
})

test('Edit details never saves over newer text unseen: it shows both, and either one can win', async ({ page }) => {
  const { bodies, state } = await stubTitle(page, { summary: 'First', author: 'Alex Example' })
  await page.goto('/#/drama/2/source')
  await openDetailsTab(page)
  const summary = page.getByLabel('Summary', { exact: true })
  const save = page.getByRole('button', { name: 'Save details' })
  await summary.fill('Mine')
  await page.getByLabel('English title', { exact: true }).fill('My title')
  state.current = { ...state.current, summary: 'Theirs', title_en: 'Their title' }
  await save.click()
  await expect(page.getByRole('alert')).toContainText('These details changed after you started editing.')
  await expect(page.getByTestId('details-changed-summary')).toContainText('Theirs')
  await expect(summary).toHaveValue('Mine')
  // The newer title is taken over; the summary typed here replaces the other one on the second Save.
  await page.getByRole('button', { name: 'Use this instead: English title' }).click()
  await expect(page.getByLabel('English title', { exact: true })).toHaveValue('Their title')
  await save.click()
  await expect(page.getByRole('status').filter({ hasText: 'Details saved.' })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  expect(bodies.at(-1)).toEqual({ summary: 'Mine', expected: { summary: 'Theirs' } })
  expect(bodies).toHaveLength(2)
})

test('Edit details asks before a private title joins a shared series, and Cancel changes nothing', async ({ page }) => {
  const { bodies } = await stubTitle(page, { series_id: null, summary: 'First' }, true)
  await page.goto('/#/drama/2/source')
  await openDetailsTab(page)
  const series = page.getByLabel('Series', { exact: true })
  await series.selectOption('7')
  await page.getByLabel('Summary', { exact: true }).fill('Second')
  await page.getByRole('button', { name: 'Save details' }).click()
  const question = page.getByTestId('share-confirm')
  await expect(question.getByRole('alert')).toHaveText('This title is private. Adding it to a shared series lets everyone see it.')
  await question.getByRole('button', { name: 'Cancel' }).click()
  await expect(question).toHaveCount(0)
  await expect(series).toHaveValue('7')
  expect(bodies.every((b) => !('confirm_share' in b))).toBe(true)

  await page.getByRole('button', { name: 'Save details' }).click()
  await question.getByRole('button', { name: 'Add and share' }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Details saved.' })).toBeVisible()
  expect(bodies.at(-1)).toEqual({
    summary: 'Second', series_id: 7, expected: { summary: 'First', series_id: 0 }, confirm_share: true,
  })
  await expect(page.getByRole('button', { name: 'Save details' })).toBeDisabled()
})

test('Edit details "+ New series…" sends the name and then shows the new series', async ({ page }) => {
  const bodies = await stubDrama(page, { series_id: null })
  await page.goto('/#/drama/2/source')
  await openDetailsTab(page)
  const series = page.getByLabel('Series', { exact: true })
  await series.selectOption('new')
  await page.getByRole('button', { name: 'Save details' }).click()
  await expect(page.getByText('Enter a name for the new series.')).toBeVisible()
  await page.getByLabel('New series name', { exact: true }).fill(' Saga ')
  await page.getByRole('button', { name: 'Save details' }).click()
  await expect.poll(() => bodies).toEqual([{ new_series_name: 'Saga', expected: { series_id: 0 } }])
  await expect(series).toHaveValue('41')
  await expect(page.getByLabel('New series name', { exact: true })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Save details' })).toBeDisabled()
})

test('the glossary box explains a title without a series and creates one in one tap', async ({ page }) => {
  const bodies = await stubDrama(page, { series_id: null })
  await gotoTranslate(page, 'glossary', 2)
  const box = page.getByTestId('series-assign')
  await expect(box).toContainText("isn't in a series")
  await expect(page.getByRole('button', { name: 'Add term' })).toBeEnabled()
  await box.getByRole('button', { name: /^Create series/ }).click()
  await expect.poll(() => bodies).toEqual([{ new_series_name: "Heaven Official's Blessing" }])
  await expect(page.getByTestId('series-assign-current')).toContainText('Saga')
  await expect(page.getByRole('button', { name: /^Add (a )?term$/ })).toBeEnabled()
})

test('the glossary box can move the title to another series', async ({ page }) => {
  const bodies = await stubDrama(page, { series_id: 41 })
  await gotoTranslate(page, 'glossary', 2)
  const box = page.getByTestId('series-assign')
  await expect(box.getByLabel('Series', { exact: true })).toHaveValue('41')
  await box.getByLabel('Series', { exact: true }).selectOption('7')
  await box.getByRole('button', { name: 'Move to this series' }).click()
  await expect.poll(() => bodies).toEqual([{ series_id: 7 }])
  await expect(page.getByTestId('series-assign-current')).toContainText('Seven')
})

test('the header shows Source when a link exists, else a muted "Add a source link" that opens Details', async ({ page }) => {
  await stubDrama(page, { source_url: 'https://example.com/d/2' })
  await page.goto('/#/drama/2/source')
  await expect(page.locator('.ws-source')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Add a source link' })).toHaveCount(0)
  await page.unroute('**/api/library/dramas/2')
  await stubDrama(page, { source_url: null })
  await page.reload()
  await expect(page.locator('.ws-source')).toHaveCount(0)
  await expect(page.getByRole('link', { name: 'Add a source link' })).toHaveAttribute('href', '#/drama/2/source?focus=sourceLink&tab=details')
})

test('without lines.edit the details are read-only, but the series still saves', async ({ page }) => {
  const bodies = await stubDrama(page, { series_id: null, author: 'Alex Example' })
  await page.route('**/api/auth/me', (r) => r.fulfill({ json: {
    auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'lan',
    permissions: ['library.read', 'library.create'],
    user: { id: 2, email: 'member@example.com', display_name: 'Member', is_admin: false, is_local_owner: false },
  } }))
  await page.goto('/#/drama/2/source')
  await openDetailsTab(page)
  await expect(page.getByText('You can look at these details but not change them.')).toBeVisible()
  await expect(page.getByLabel('Publication status', { exact: true })).toBeDisabled()
  await page.getByLabel('Series', { exact: true }).selectOption('7')
  await page.getByRole('button', { name: 'Save details' }).click()
  await expect.poll(() => bodies).toEqual([{ series_id: 7, expected: { series_id: 0 } }])
  await openCreditsTab(page)
  await expect(page.getByLabel('Genre', { exact: true })).toBeDisabled()
  await expect(page.getByRole('button', { name: 'Save credits' })).toHaveCount(0)
  await expect(page.getByRole('button', { name: 'Romanize credits' })).toHaveCount(0)
})

test('a Manga title offers no video or audio tools', async ({ page }) => {
  await stubDrama(page, { media_type: 'manga', has_cover_art: false })
  await page.goto('/#/drama/2/source')
  await openCreditsTab(page, true)
  await expect(page.getByRole('button', { name: 'Pick a page and crop' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Make cover from video' })).toHaveCount(0)
  await page.locator('summary', { has: page.locator(':scope > .section-title', { hasText: /^Fill in details$/ }) }).click()
  await expect(page.getByRole('radio', { name: 'From a page or text' })).toBeVisible()
  await expect(page.getByRole('radio', { name: 'From the audio' })).toHaveCount(0)
})

test('a Manga title can read its chapter count and status from the site', async ({ page }) => {
  await stubDrama(page, { media_type: 'manga', source_url: 'https://example.com/d/2', publication_status: 'unknown' })
  let calls = 0
  await page.route('**/api/dramas/2/source-progress', (r) => {
    calls += 1
    return r.fulfill({ json: { drama_id: 2, outcome: 'updated', chapter_count: 30, publication_status: 'ongoing' } })
  })
  await page.goto('/#/drama/2/source')
  await openDetailsTab(page)
  await expect.poll(() => calls).toBe(1) // opening checks once
  await page.getByRole('button', { name: 'Refresh chapters and status from site' }).click()
  await expect(page.getByText('Chapter count and status updated from the site.')).toBeVisible()
  expect(calls).toBe(2)
})
