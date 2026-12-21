import { expect, test } from './fixtures'

// The Workspace shell on a desktop: the stepper's marks and the header. The
// drama read hits the seeded API; only the progress read is mocked.

const progress = (states: Record<string, string>) => ({
  drama_id: 1, stage_index: 3, stage: 'translate', line_count: 12, untranslated_count: 2,
  flagged_count: 1, has_audio: true, has_dub_track: false, exported: false,
  stages: Object.entries(states).map(([key, state]) => ({ key, state })),
})

test('stage tabs show a tick, a dot or a ring by state, with the reason as the description', async ({ page }) => {
  await page.route('**/api/workflow/dramas/1/progress', (route) =>
    route.fulfill({ json: progress({ source: 'done', translate: 'current', review: 'pending', export: 'optional' }) }))
  await page.goto('/#/drama/1/translate')
  const nav = page.getByRole('navigation', { name: 'Stages' })
  const mark = (stage: string) => nav.locator(`a[href$="/drama/1/${stage}"] .stage-mark`)
  await expect(mark('source')).toHaveText('✓')
  await expect(mark('translate')).toHaveText('●')
  await expect(mark('review')).toHaveText('○')
  await expect(mark('export')).toHaveText('○')
  // The state is also written under each tab, in words.
  const word = (stage: string) => nav.locator(`a[href$="/drama/1/${stage}"] .stage-state`)
  await expect(word('source')).toHaveText('Done')
  await expect(word('translate')).toHaveText('Next')
  await expect(word('review')).toHaveText('To do')
  await expect(word('export')).toHaveText('Optional')
  // The mark is decoration: the link's name is still its label.
  await expect(nav.getByRole('link', { name: 'Transcribe', exact: true })).toBeVisible()
  await expect(nav.getByRole('link', { name: /^Review/ })).toHaveAttribute('title', 'Review: Not done yet · 1 flagged')
})

test('with no progress read there are no marks and no counts', async ({ page }) => {
  await page.route('**/api/workflow/dramas/1/progress', (route) =>
    route.fulfill({ status: 500, json: { error: { code: 'internal', message: 'boom' } } }))
  await page.goto('/#/drama/1/source')
  await expect(page.getByRole('navigation', { name: 'Stages' }).getByRole('link', { name: 'Transcribe', exact: true })).toBeVisible()
  await expect(page.locator('nav.stage-tabs .stage-mark')).toHaveCount(0)
  await expect(page.locator('nav.stage-tabs .stage-count:not(:empty)')).toHaveCount(0)
})

test('header: Back to Library, status, media type, line count and Read are all shown', async ({ page }) => {
  await page.route('**/api/workflow/dramas/1/progress', (route) =>
    route.fulfill({ json: progress({ source: 'done', translate: 'current', review: 'pending', dub: 'optional', export: 'pending' }) }))
  await page.goto('/#/drama/1/translate')
  const header = page.locator('.workspace-header')
  await expect(header.getByRole('link', { name: 'Back to Library' })).toContainText('Library')
  await expect(header.locator('.ws-media')).toBeVisible()
  await expect(header.getByTestId('stage-counts')).toHaveText('12 lines')
  await header.locator('.ws-more-menu > summary').click()
  await expect(page.locator('.ws-actions').getByRole('link', { name: 'Read', exact: true })).toBeVisible()
  await expect(page.locator('.ws-actions').getByRole('link', { name: 'Read', exact: true })).toHaveClass(/btn-secondary/)
  await header.getByRole('link', { name: 'Back to Library' }).click()
  await expect(page).toHaveURL(/#\/library$|#\/$|\/$/)
})

test('a title the API hides from this user reads as not found and no stage loads', async ({ page }) => {
  const notFound = { error: { code: 'not_found', message: 'No title with id 77.' } }
  await page.route('**/api/**/dramas/77**', (route) => route.fulfill({ status: 404, json: notFound }))
  await page.goto('/#/drama/77/review')
  await expect(page.getByRole('alert').first()).toContainText('could not be found')
  await expect(page.getByTestId('drama-title')).toHaveText('Title #77')
  await expect(page.getByRole('region', { name: 'Review' })).toHaveCount(0)
})

test('the four stage tabs are the same width and there is one way back', async ({ page }) => {
  await page.goto('/#/drama/1/translate')
  const tabs = page.getByRole('navigation', { name: 'Stages' }).getByRole('link')
  await expect(tabs).toHaveCount(4)
  const widths = await tabs.evaluateAll((els) => els.map((el) => Math.round(el.getBoundingClientRect().width)))
  expect(Math.max(...widths) - Math.min(...widths)).toBeLessThanOrEqual(1)
  await expect(page.getByRole('navigation', { name: 'Breadcrumb' })).toHaveCount(0)
  await expect(page.getByRole('link', { name: 'Back to Library' })).toHaveCount(1)
})

test('Review with no lines hides the Check, Fix and Coverage tools until a link asks for them', async ({ page }) => {
  await page.route('**/api/review/dramas/1/lines?*', (route) =>
    route.fulfill({ json: { lines: [], page: 1, page_size: 40, total: 0, flagged_count: 0, untranslated_count: 0 } }))
  await page.goto('/#/drama/1/review')
  await expect(page.getByRole('region', { name: 'Review' })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Checks and tools' })).toHaveCount(0)
  await page.goto('/#/drama/1/review?tools=problems')
  await expect(page.getByRole('region', { name: 'Checks and tools' })).toBeVisible()
})

const LONG = 'A title long enough to fill the header many times over, about the heaven official and every one of his blessings'

test('the header stays one row: a long title ends in "…" and More holds the title actions, each with its hint', async ({ page }) => {
  await page.route('**/api/workflow/dramas/1/progress', (route) =>
    route.fulfill({ json: progress({ source: 'done', translate: 'current', review: 'pending', export: 'pending' }) }))
  await page.route('**/api/library/dramas/1', async (route) => {
    const res = await route.fetch()
    await route.fulfill({ response: res, json: { ...(await res.json()), title_en: LONG } })
  })
  await page.goto('/#/drama/1/translate')
  const header = page.locator('.workspace-header')
  const title = header.getByTestId('drama-title')
  // Cut short on screen, whole in its name and its tooltip.
  await expect(title).toHaveText(LONG)
  await expect(title).toHaveAttribute('title', LONG)
  expect(await title.evaluate((el) => el.scrollWidth > el.clientWidth)).toBe(true)
  const more = header.locator('.ws-more-menu > summary')
  await expect(more).toHaveText('More')
  const [headBox, moreBox] = [(await header.boundingBox())!, (await more.boundingBox())!]
  expect(headBox.height, 'header height').toBeLessThan(2 * moreBox.height)
  await expect(page.getByRole('radio', { name: 'All tools' })).toBeChecked()

  await more.click()
  const panel = page.locator('.ws-more-panel')
  const rows = [
    page.getByRole('link', { name: 'Read', exact: true }),
    page.getByRole('link', { name: 'Follow along', exact: true }),
    page.getByRole('button', { name: 'Open folder' }),
    page.getByRole('link', { name: 'Add a source link' }).or(page.getByRole('link', { name: 'Open original page' })),
    page.getByTestId('open-in-window'),
  ]
  for (const row of rows) {
    await expect(panel.locator(row)).toBeVisible()
    expect((await row.boundingBox())!.height).toBeGreaterThanOrEqual(44)
  }
  // The hint is written out, not left to a hover tooltip, and is the row's description rather than part of its name.
  await expect(rows[2]).toHaveAccessibleDescription("Show this title's files on the PC")
  await expect(panel.getByText("Show this title's files on the PC")).toBeVisible()
  const panelBox = (await panel.boundingBox())!
  expect(panelBox.x + panelBox.width).toBeLessThanOrEqual(page.viewportSize()!.width)

  await page.keyboard.press('Escape')
  await expect(panel).toBeHidden()
  await expect(more).toBeFocused()

  await more.click()
  await rows[1].click()
  await expect(page).toHaveURL(/#\/follow\/1$/)
})
