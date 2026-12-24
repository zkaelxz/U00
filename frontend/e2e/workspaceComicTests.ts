import type { Page, Route } from '@playwright/test'

import { pagePng } from './comicMocks'
import { expect, test } from './fixtures'
import { shot } from './shots'

// Registered by workspace-comic.spec.ts (desktop) and workspace-comic.mobile.spec.ts (phone).

// Comic titles have no lines: the line stages point to Scanlate instead.
// The drama read is the seeded one with only its media type replaced.

const progress = {
  drama_id: 1, stage_index: 1, stage: 'source', line_count: 0, untranslated_count: 0,
  flagged_count: 0, has_audio: false, has_dub_track: false, exported: false,
  stages: [
    { key: 'source', state: 'current' }, { key: 'translate', state: 'blocked' }, { key: 'review', state: 'blocked' },
    { key: 'export', state: 'blocked' },
  ],
}

async function openAs(page: Page, mediaType: string, stage: string, seriesOf?: { seriesId: number | null }) {
  await page.route('**/api/workflow/dramas/1/progress', (route) => route.fulfill({ json: progress }))
  await page.route('**/api/library/dramas/1', async (route) => {
    const res = await route.fetch()
    await route.fulfill({ response: res, json: { ...(await res.json()), media_type: mediaType, ...(seriesOf && { series_id: seriesOf.seriesId }) } })
  })
  await page.goto(`/#/drama/1/${stage}`)
}

// The header actions sit behind More, and on a phone behind the Title actions button.
async function showActions(page: Page) {
  if ((page.viewportSize()?.width ?? 1000) <= 640) await page.getByRole('button', { name: 'Title actions' }).tap()
  else await page.locator('.ws-more-menu > summary').click()
}

// A comic that gets its series on request, and that series' cast with the pictures cut from its pages.
async function mockCast(page: Page) {
  const s = { seriesId: null as number | null, refusals: 0, cuts: [] as unknown[] }
  type Person = Record<'character_name' | 'pronouns' | 'aliases' | 'notes' | 'picture_version', string> & { id: number }
  const people: Person[] = []
  const reply = (route: Route, p: Person | undefined) => (p ? route.fulfill({ json: p }) : route.fulfill({ status: 404, json: { error: { code: 'not_found', message: 'No such person.' } } }))
  await page.route('**/api/dramas/1/series', (route) => {
    s.seriesId = 7
    return route.fulfill({ json: {} })
  })
  await page.route('**/api/characters/series/7/characters', (route) => {
    if (route.request().method() !== 'POST') return route.fulfill({ json: people })
    people.push({ aliases: '', notes: '', pronouns: '', ...route.request().postDataJSON(), id: 11 + people.length, picture_version: '' })
    return reply(route, people.at(-1))
  })
  await page.route(/\/api\/characters\/series\/7\/characters\/\d+\/picture/, (route) => {
    const method = route.request().method()
    const person = people.find((p) => p.id === Number(new URL(route.request().url()).pathname.split('/').at(-2)))
    if (method === 'GET') return route.fulfill({ contentType: 'image/png', body: pagePng(2, 96, 96, [], false) })
    if (method === 'POST' && s.refusals > 0) {
      s.refusals -= 1
      return route.fulfill({ status: 422, json: { error: { code: 'invalid_input', message: 'The box reaches outside the page.' } } })
    }
    if (method === 'POST') s.cuts.push(route.request().postDataJSON())
    if (person) person.picture_version = method === 'POST' ? `v${s.cuts.length}` : ''
    return reply(route, person)
  })
  await page.route('**/api/scanlate/dramas/1/pages', (route) =>
    route.fulfill({ json: {
      drama_id: 1, media_type: 'manhua', reading_mode_default: 'vertical', page_count: 3, chapters: [],
      pages: [1, 2, 3].map((n) => ({ id: 100 + n, ordinal: n, width: 800, height: 1200, has_rendered: false, has_regions: true, image_version: null })),
    } }))
  await page.route(/\/api\/scanlate\/dramas\/1\/pages\/\d+\/image/, (route) =>
    route.fulfill({ contentType: 'image/png', body: pagePng(Number(new URL(route.request().url()).pathname.split('/').at(-2)) - 100, 800, 1200, [], false) }))
  return s
}

export function defineComicWorkspaceTests() {
  for (const stage of ['translate', 'review', 'export']) {
    test(`comic title: ${stage} shows the Scanlate notice instead of the line controls`, async ({ page }) => {
      await openAs(page, 'manhua', stage)
      const open = page.getByTestId('open-in-scanlate')
      await expect(open).toHaveText('Start reading')
      await expect(page.getByText('Comics are translated bubble by bubble in the reader, not as text lines.')).toBeVisible()
      await expect(open).toHaveAttribute('href', /#\/comic\/1$/)
      expect((await open.boundingBox())!.height).toBeGreaterThanOrEqual(44)
      await expect(page.getByText('Go to Media')).toHaveCount(0)
    })
  }

  test('comic title: the header link is Start reading, the unused tabs are dimmed, Media stays', async ({ page }) => {
    await openAs(page, 'manhua', 'source')
    const header = page.locator('.workspace-header')
    await showActions(page)
    const link = page.locator('.ws-actions').getByRole('link', { name: 'Start reading' })
    await expect(link).toBeVisible()
    await expect(link).toHaveAttribute('href', /#\/comic\/1$/)
    await expect(link).toHaveClass(/btn-secondary/)
    await expect(header.getByRole('link', { name: 'Read', exact: true })).toHaveCount(0)
    const nav = page.getByRole('navigation', { name: 'Stages' })
    await expect(nav.locator('a[href$="/drama/1/translate"]')).toHaveAttribute('data-comic-skipped', 'true')
    await expect(nav.locator('a[href$="/drama/1/translate"]')).toHaveAttribute('title', 'Translate: Comics are translated in Scanlate')
    await expect(nav.locator('a[href$="/drama/1/source"]')).not.toHaveAttribute('data-comic-skipped', 'true')
    await expect(page.getByTestId('open-in-scanlate')).toHaveCount(0)
    if ((page.viewportSize()?.width ?? 1000) <= 640) {
      const box = (await link.boundingBox())!
      expect(box.height).toBeGreaterThanOrEqual(44)
      expect(box.x + box.width).toBeLessThanOrEqual(page.viewportSize()!.width)
    }
  })

  test('comic title: the cast gives a person a picture cut from a page', async ({ page }) => {
    const s = await mockCast(page)
    await openAs(page, 'manhua', 'translate', s)
    await page.getByTestId('open-comic-cast').click()
    const tab = page.getByRole('tabpanel', { name: 'Characters' })
    // A cast is a series', so a comic without one gets it here.
    await expect(tab.getByText('A cast belongs to a series')).toBeVisible()
    await tab.getByRole('button', { name: /^Create series/ }).click()
    await expect(tab.getByText('No one yet.')).toBeVisible()
    await shot(page, `cast-empty-${page.viewportSize()!.width}`, true)

    const add = tab.getByRole('group', { name: 'Add a person to the series' })
    await add.getByLabel('Name', { exact: true }).fill('Mira')
    await add.getByLabel('Pronouns', { exact: true }).selectOption('she/her')
    await add.getByLabel('Aliases', { exact: true }).fill('米拉')
    await add.getByRole('button', { name: 'Add person' }).click()
    const row = tab.getByTestId('series-cast').locator('li')
    await expect(row).toContainText('No picture')

    await row.getByRole('button', { name: 'Add picture of Mira' }).click()
    const dialog = page.getByRole('dialog', { name: 'Picture of Mira' })
    const box = dialog.getByTestId('cast-crop-box')
    await expect(box).toBeVisible()
    await dialog.getByLabel('Page', { exact: true }).fill('2')
    await expect(dialog.getByRole('img', { name: 'Page 2' })).toBeVisible()
    await expect(box).toBeVisible()
    await shot(page, `cast-crop-${page.viewportSize()!.width}`)
    // Tap near the page's top right corner: the box (a 280 pixel square) goes there and stops at the edges.
    const stage = (await dialog.getByTestId('cast-crop-stage').boundingBox())!
    await dialog.getByTestId('cast-crop-stage').click({ position: { x: stage.width * 0.95, y: stage.width * 0.05 } })
    const drag = async (testId: string, to: { x: number }) => {
      const at = (await dialog.getByTestId(testId).boundingBox())!
      const y = at.y + at.height / 2
      await page.mouse.move(at.x + at.width / 2, y)
      await page.mouse.down()
      await page.mouse.move(to.x, y, { steps: 4 })
      await page.mouse.up()
    }
    // Dragged past the page's left edge it stops there, and its corner past the right edge makes it as wide as the page.
    await drag('cast-crop-box', { x: 1 })
    await drag('cast-crop-se', { x: page.viewportSize()!.width - 1 })
    await box.press('ArrowDown')
    await box.press('Shift+ArrowLeft')

    s.refusals = 1
    await dialog.getByRole('button', { name: 'Use this picture' }).click()
    await expect(dialog.getByRole('alert')).toContainText('The box reaches outside the page.')
    await dialog.getByRole('button', { name: 'Use this picture' }).click()
    await expect(dialog).toHaveCount(0)
    expect(s.cuts).toEqual([{ drama_id: 1, page_id: 102, x: 0, y: 16, w: 784, h: 280 }])
    await expect(row.getByRole('img', { name: 'Picture of Mira' })).toBeVisible()
    await expect(tab.getByRole('status').filter({ hasText: 'Saved the picture of Mira.' })).toBeVisible()
    const change = row.getByRole('button', { name: 'Change picture of Mira' })
    await expect(change).toBeFocused()
    await shot(page, `cast-list-${page.viewportSize()!.width}`, true)
    if ((page.viewportSize()?.width ?? 1000) <= 640) {
      expect((await change.boundingBox())!.height).toBeGreaterThanOrEqual(44)
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0)
    }

    // It opens on the page the last picture came from, and offers to remove the one in use.
    await change.click()
    await expect(dialog.getByLabel('Page', { exact: true })).toHaveValue('2')
    // A drag that leaves the dialog is no click beside it, which is what closes it.
    const page2 = (await dialog.getByRole('img', { name: 'Page 2' }).boundingBox())!
    await page.mouse.move(page2.x + page2.width / 2, page2.y + 4)
    await page.mouse.down()
    await page.mouse.move(2, 2, { steps: 4 })
    await page.mouse.up()
    await expect(dialog).toBeVisible()
    await page.mouse.click(2, 2)
    await expect(dialog).toHaveCount(0)
    await change.click()
    await dialog.getByRole('button', { name: /^Remove picture/ }).click()
    await dialog.getByRole('button', { name: 'Confirm remove picture' }).click()
    await expect(dialog).toHaveCount(0)
    await expect(row).toContainText('No picture')
  })

  test('non-comic title: Read link and the Translate stage are unchanged', async ({ page }) => {
    await openAs(page, 'audio_drama', 'translate')
    await expect(page.getByRole('navigation', { name: 'Stages' }).locator('[data-comic-skipped]')).toHaveCount(0)
    await expect(page.getByTestId('open-in-scanlate')).toHaveCount(0)
    await expect(page.getByRole('region', { name: 'Translate run' })).toBeVisible()
    await showActions(page)
    await expect(page.locator('.ws-actions').getByRole('link', { name: 'Read', exact: true })).toHaveAttribute('href', /#\/read\/1/)
  })
}
