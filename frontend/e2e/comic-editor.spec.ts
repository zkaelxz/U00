import { expect, test, type Page } from '@playwright/test'

import { pageIdOf } from './comicMocks'
import { mockEditor } from './comicEditorMocks'

// Comic text-box editor (#/comic/7/edit) at the desktop viewport, against the
// stubbed page detail / PATCH / undo / render routes (comicEditorMocks.ts).

const box = (page: Page, id: number) => page.getByTestId(`ce-box-${id}`)

async function open(page: Page) {
  const stub = await mockEditor(page)
  await page.goto('/#/comic/7/edit?page=1')
  await expect(box(page, 11)).toBeVisible()
  return stub
}

// Mouse path from the centre of a locator, by (dx, dy) screen pixels.
async function dragBy(page: Page, target: ReturnType<Page['getByTestId']>, dx: number, dy: number) {
  const b = (await target.boundingBox())!
  const x = b.x + b.width / 2
  const y = b.y + b.height / 2
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + dx / 2, y + dy / 2, { steps: 4 })
  await page.mouse.move(x + dx, y + dy, { steps: 4 })
  await page.mouse.up()
}

test('boxes are outlined and numbered without hover', async ({ page }) => {
  await open(page)
  await expect(box(page, 11)).not.toHaveCSS('border-top-color', 'rgba(0, 0, 0, 0)')
  await expect(box(page, 11)).not.toHaveCSS('box-shadow', 'none')
  await expect(box(page, 11)).toHaveText('1')
  await expect(box(page, 12)).toHaveText('2')
  await expect(page.getByText('No text boxes on this page.')).toHaveCount(0)
})

test('a page without boxes says how to add one', async ({ page }) => {
  const s = await mockEditor(page)
  s.regions = []
  await page.goto('/#/comic/7/edit?page=1')
  await expect(page.getByText('No text boxes on this page. Use Draw or Brush to add one.')).toBeVisible()
})

test('a failed drawing says so, and Retry draws the page again', async ({ page }) => {
  const s = await open(page)
  let fail = true
  await page.route(/\/api\/jobs\/scanlate_7$/, (route) => {
    if (!fail) return route.fallback()
    fail = false
    return route.fulfill({
      json: {
        job_id: 'scanlate_7', status: 'error', progress: 1, message: '', error: 'No font.', description: null, gpu_touching: false,
        started_at: 1, finished_at: 2, updated_at: 2,
      },
    })
  })
  const status = page.getByRole('status').filter({ hasText: /picture/i })
  await page.getByRole('button', { name: 'Save page' }).click()
  await expect(status).toContainText('The picture could not be drawn.')
  await status.getByRole('button', { name: 'Retry' }).click()
  await expect(status).toHaveText('Picture is up to date')
  expect(s.renders).toEqual([{ page_id: 701 }, { page_id: 701 }])
})

test('Apply sends one PATCH with the page rev, and Undo goes back', async ({ page }) => {
  const s = await open(page)
  await expect(page.getByText('Picture is up to date')).toBeVisible()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(/Page 1 of 4$/)
  await box(page, 12).click()
  await expect(page.getByLabel('Original')).toHaveValue('那你身后站着的是谁？')
  await expect(page.getByLabel('Original')).toBeEditable()
  await page.getByLabel('English').fill('Then who is behind you?')
  await page.getByLabel('Size').fill('24')
  await page.getByRole('button', { name: '#b3261e' }).click()
  expect(s.patches).toHaveLength(0)
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByRole('button', { name: 'Undo' })).toBeEnabled()
  expect(s.patches).toHaveLength(1)
  expect(s.patches[0].body).toEqual({
    expected_rev: 1,
    expected: { translated_text: 'Then who is standing behind you?', font_size: 18, text_color: null },
    changes: { translated_text: 'Then who is behind you?', font_size: 24, text_color: '#b3261e' },
  })
  await expect(page.getByLabel('English')).toHaveValue('Then who is behind you?')
  await expect(page.getByText('Edits not drawn yet. Save page to see them.')).toBeVisible()
  await page.getByRole('button', { name: 'Save page' }).click()
  await expect(page.getByText('Picture is up to date')).toBeVisible()

  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(page.getByLabel('English')).toHaveValue('Then who is standing behind you?')
  expect(s.undos).toEqual([{ expected_rev: 2 }])
  await expect(page.getByRole('button', { name: 'Undo' })).toBeDisabled()
  expect(s.comic.unmocked).toEqual([])
})

test('Effects send a shadow, a gradient and a stretch, and refuse a stretch out of range', async ({ page }) => {
  const s = await open(page)
  await box(page, 12).click()
  await page.getByLabel('Shadow').check()
  await page.getByLabel('Gradient', { exact: true }).check()
  await page.getByLabel('Stretch wide').fill('1.5')
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByRole('button', { name: 'Undo' })).toBeEnabled()
  expect(s.patches[0].body.changes).toEqual({ effects: { shadow: true, gradient: '#b3261e', stretch_x: 1.5, stretch_y: null } })
  await page.getByLabel('Stretch tall').fill('4')
  await expect(page.getByRole('button', { name: 'Apply' })).toBeDisabled()
})

test('Tilt sends degrees and refuses a turn past 45', async ({ page }) => {
  const s = await open(page)
  await box(page, 12).click()
  await page.getByLabel('Tilt (degrees)').fill('-12')
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByRole('button', { name: 'Undo' })).toBeEnabled()
  expect(s.patches[0].body.changes).toEqual({ tilt: -12 })
  await page.getByLabel('Tilt (degrees)').fill('60')
  await expect(page.getByRole('button', { name: 'Apply' })).toBeDisabled()
})

test('Translate again saves the corrected original, then redoes the box from it', async ({ page }) => {
  const s = await open(page)
  await box(page, 12).click()
  await page.getByLabel('Original').fill('那你身后站着谁？')
  // Typed English is dropped: the save carries the original only, so no kept fix is filed.
  await page.getByLabel('English').fill('Typed by hand')
  await page.getByRole('button', { name: 'Translate again' }).click()
  await expect(page.getByLabel('English')).toHaveValue('Who?')
  expect(s.patches).toHaveLength(1)
  expect(s.patches[0].body).toEqual({
    expected_rev: 1,
    expected: { source_text: '那你身后站着的是谁？' },
    changes: { source_text: '那你身后站着谁？' },
  })
  expect(s.redos).toEqual([{ expected_rev: 2, mode: 'translate' }])
  expect(s.comic.unmocked).toEqual([])
})

test('a drag and a corner resize each send one PATCH', async ({ page }) => {
  const s = await open(page)
  await dragBy(page, box(page, 11), 48, 24)
  await expect.poll(() => s.patches.length).toBe(1)
  const moved = s.patches[0].body
  expect(moved.expected_rev).toBe(1)
  expect(Object.keys(moved.changes).sort()).toEqual(['x', 'y'])
  // 48 and 24 screen px at about 0.48 scale are about 100 and 50 page px.
  expect(Number(moved.changes.x)).toBeGreaterThan(150)
  expect(Number(moved.changes.x)).toBeLessThan(250)

  await expect(box(page, 11).getByTestId('ce-handle-se')).toBeVisible()
  const handle = box(page, 11).getByTestId('ce-handle-se')
  await dragBy(page, handle, 24, 12)
  await expect.poll(() => s.patches.length).toBe(2)
  const resized = s.patches[1].body
  expect(resized.expected_rev).toBe(2)
  expect(Object.keys(resized.changes).sort()).toEqual(['h', 'w'])
  expect(Number(resized.changes.w)).toBeGreaterThan(300)
  expect(s.comic.unmocked).toEqual([])
})

test('a box dragged past the page edge stays inside it', async ({ page }) => {
  const s = await open(page)
  await dragBy(page, box(page, 11), -2000, -2000)
  await expect.poll(() => s.patches.length).toBe(1)
  expect(s.patches[0].body.changes).toEqual({ x: 0, y: 0 })
})

test('a click without moving sends nothing', async ({ page }) => {
  const s = await open(page)
  await box(page, 11).click()
  await expect(page.getByLabel('English')).toHaveValue('I told you not to open that door.')
  expect(s.patches).toHaveLength(0)
})

test('a refused write shows the error and reloads the page', async ({ page }) => {
  const s = await open(page)
  await box(page, 11).click()
  const before = s.pageGets
  s.conflictNext = true
  await page.getByLabel('English').fill('Changed');
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByRole('alert')).toBeVisible()
  await expect.poll(() => s.pageGets).toBeGreaterThan(before)
  await expect(page.getByLabel('English')).toHaveValue('Changed')
  // The reloaded rev (2) is what the next write carries.
  await page.getByLabel('English').fill('Changed again')
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByRole('alert')).toHaveCount(0)
  expect(s.patches.map((p) => p.body.expected_rev)).toEqual([1, 2])
})

test('Show Original swaps the picture; Save page starts the render', async ({ page }) => {
  const s = await open(page)
  const img = page.getByTestId('ce-stage').locator('img')
  await expect(img).toHaveAttribute('src', /variant=rendered/)
  await page.getByRole('button', { name: 'Show Original' }).click()
  await expect(img).toHaveAttribute('src', /variant=original/)
  await page.getByRole('button', { name: 'Show Original' }).click()
  await expect(img).toHaveAttribute('src', /variant=rendered/)
  await page.getByRole('button', { name: 'Save page' }).click()
  await expect.poll(() => s.renders.length).toBe(1)
  expect(s.renders[0]).toEqual({ page_id: 701 })
})

test('Preview text draws the lines over the page and follows an edit', async ({ page }) => {
  const s = await open(page)
  const button = page.getByRole('button', { name: 'Preview text' })
  const layer = page.getByTestId('ce-layout')
  await page.getByRole('button', { name: 'Show Original' }).click()
  await button.click()
  await expect(page.getByRole('button', { name: 'Show Original' })).toHaveAttribute('aria-pressed', 'false')
  await expect(page.getByText('Preview on: 2 boxes placed, 1 at a tiny size.')).toBeVisible()
  await expect(layer.locator('text')).toHaveText(['I told you not to open that door.', 'Then who is standing behind you?'])
  await page.getByRole('button', { name: 'Show next tiny box' }).click()
  await expect(box(page, 12)).toHaveAttribute('aria-pressed', 'true')

  await page.getByLabel('English').fill('Who is there?')
  await expect(layer).toHaveCount(0)
  await expect(button).toBeDisabled()
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect(button).toBeEnabled()
  s.layoutFails = true
  await button.click()
  await expect(page.getByRole('alert')).toBeVisible()
  await expect(button).toHaveAttribute('aria-pressed', 'false')
  await page.getByRole('button', { name: 'Retry' }).click()
  await expect(layer.locator('text').nth(1)).toHaveText('Who is there?')
  const before = s.layouts
  await dragBy(page, box(page, 11), 48, 24)
  await expect.poll(() => s.layouts).toBe(before + 1)
  expect(s.comic.unmocked).toEqual([])
})

test('Compare shows the original left of a divider without moving the stage', async ({ page }) => {
  await open(page)
  const stage = page.getByTestId('ce-stage')
  // Focusing the slider may scroll the page; the stage's place in the document is what must hold.
  const top = async () => (await stage.boundingBox())!.y + (await page.evaluate(() => window.scrollY))
  const before = await top()
  await page.getByRole('button', { name: 'Compare', exact: true }).click()
  await expect(stage.locator('img').nth(1)).toHaveAttribute('src', /variant=original/)
  await page.getByLabel('Compare position').fill('20')
  await expect(stage.locator('img').nth(1)).toHaveCSS('clip-path', /inset\(0px 80/)
  expect(await top()).toBe(before)
  await page.getByRole('button', { name: 'Compare', exact: true }).click()
  await expect(page.getByLabel('Compare position')).toHaveCount(0)
})

test('Previous and Next move between pages', async ({ page }) => {
  const s = await open(page)
  await expect(page.getByRole('button', { name: 'Previous' })).toBeDisabled()
  // An unchanged page leaves without a render.
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(page).toHaveURL(/#\/comic\/7\/edit\?page=2$/)
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(/Page 2 of 4$/)
  expect(s.renders).toEqual([])
})

test('leaving a changed page renders it, and unapplied text asks first', async ({ page }) => {
  const s = await open(page)
  await box(page, 12).click()
  await page.getByLabel('English').fill('Then who is behind you?')
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByRole('button', { name: 'Undo' })).toBeEnabled()
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(/Page 2 of 4$/)
  await expect.poll(() => s.renders.length).toBe(1)
  expect(s.renders[0]).toEqual({ page_ids: [701] })

  // Back on the first page, English typed but not applied asks before leaving.
  await page.getByRole('button', { name: 'Previous' }).click()
  await expect(box(page, 11)).toBeVisible()
  await box(page, 11).click()
  await page.getByLabel('English').fill('Typed, not applied')
  await page.getByRole('button', { name: 'Next' }).click()
  const bar = page.getByRole('group', { name: 'Unapplied text' })
  await expect(bar).toBeVisible()
  await bar.getByRole('button', { name: 'Stay' }).click()
  await expect(bar).toBeHidden()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(/Page 1 of 4$/)
  await page.getByRole('button', { name: 'Next' }).click()
  const patches = s.patches.length
  await bar.getByRole('button', { name: 'Discard' }).click()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(/Page 2 of 4$/)
  expect(s.patches).toHaveLength(patches)

  await page.getByRole('button', { name: 'Previous' }).click()
  await box(page, 11).click()
  await page.getByLabel('English').fill('Applied on the way out')
  await page.getByRole('button', { name: 'Next' }).click()
  await bar.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(/Page 2 of 4$/)
  expect(s.patches).toHaveLength(patches + 1)
})

test('text typed but not applied stays when its box is moved, and Apply still saves it', async ({ page }) => {
  const s = await open(page)
  await box(page, 11).click()
  await page.getByLabel('English').fill('Typed, not applied')
  await dragBy(page, box(page, 11), 48, 24)
  await expect(page.getByRole('button', { name: 'Undo' })).toBeEnabled()
  // The move saves the new place alone.
  expect(s.patches).toHaveLength(1)
  expect(Object.keys(s.patches[0].body.changes).sort()).toEqual(['x', 'y'])
  await expect(page.getByLabel('English')).toHaveValue('Typed, not applied')
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect.poll(() => s.patches.length).toBe(2)
  expect(s.patches[1].body).toEqual({
    expected_rev: 2,
    expected: { translated_text: 'I told you not to open that door.' },
    changes: { translated_text: 'Typed, not applied' },
  })
})

test('text typed in two boxes stays while each is worked on, and leaving saves both', async ({ page }) => {
  const s = await open(page)
  await box(page, 11).click()
  await page.getByLabel('English').fill('First, not applied')
  await dragBy(page, box(page, 12), 24, 24)
  await expect(page.getByRole('button', { name: 'Undo' })).toBeEnabled()
  await page.getByLabel('English').fill('Second, not applied')
  await box(page, 11).click()
  await expect(page.getByLabel('English')).toHaveValue('First, not applied')

  // Nothing selected, yet leaving still asks, and says which boxes.
  await page.getByTestId('ce-stage').click({ position: { x: 5, y: 5 } })
  await expect(page.getByLabel('English')).toHaveCount(0)
  await page.getByRole('button', { name: 'Next' }).click()
  const bar = page.getByRole('group', { name: 'Unapplied text' })
  await expect(bar).toContainText('Text boxes 1 and 2')
  await bar.getByRole('button', { name: 'Apply' }).click()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(/Page 2 of 4$/)
  expect(s.patches.slice(1).map((p) => [p.path.split('/').at(-1), p.body.expected_rev, p.body.changes])).toEqual([
    ['11', 2, { translated_text: 'First, not applied' }],
    ['12', 3, { translated_text: 'Second, not applied' }],
  ])
  await expect(bar).toHaveCount(0)
})

test('Discard forgets the typed text and does not ask again on the next page', async ({ page }) => {
  const s = await open(page)
  await box(page, 11).click()
  await page.getByLabel('English').fill('Typed, not applied')
  await page.getByRole('button', { name: 'Next' }).click()
  const bar = page.getByRole('group', { name: 'Unapplied text' })
  await bar.getByRole('button', { name: 'Discard' }).click()
  await expect(page.getByRole('heading', { level: 1 })).toHaveText(/Page 2 of 4$/)
  await page.getByRole('button', { name: 'Previous' }).click()
  await box(page, 11).click()
  await expect(page.getByLabel('English')).toHaveValue('I told you not to open that door.')
  await expect(bar).toHaveCount(0)
  expect(s.patches).toHaveLength(0)
})

test('Back to reader and the trail ask before dropping unapplied text', async ({ page }) => {
  await page.route('**/api/library/dramas/7', (route) => route.fulfill({ json: { id: 7, title_en: 'Example Comic' } }))
  await open(page)
  await box(page, 11).click()
  await page.getByLabel('English').fill('Typed, not applied')
  const back = page.getByRole('link', { name: 'Back to reader' })
  const bar = page.getByRole('group', { name: 'Unapplied text' })
  await back.click()
  await bar.getByRole('button', { name: 'Stay' }).click()
  await page.getByRole('navigation', { name: 'Breadcrumb' }).getByRole('link', { name: 'Library' }).click()
  await bar.getByRole('button', { name: 'Stay' }).click()
  await expect(page).toHaveURL(/#\/comic\/7\/edit/)
  await back.click()
  await bar.getByRole('button', { name: 'Discard' }).click()
  await expect(page).toHaveURL(/#\/comic\/7\?page=1$/)
})

test('disabled editor buttons stay readable in dark mode', async ({ page }) => {
  await page.emulateMedia({ colorScheme: 'dark' })
  await open(page)
  const undo = page.getByRole('button', { name: 'Undo' })
  await expect(undo).toBeDisabled()
  // Colours are normalised through a canvas because color-mix() computes to color(srgb ...). The page
  // background is the --bg token the frosted wallpaper sits on.
  const [fg, bg] = await undo.evaluate((el) => {
    const ctx = document.createElement('canvas').getContext('2d')!
    const rgb = (c: string) => {
      ctx.clearRect(0, 0, 1, 1)
      ctx.fillStyle = c
      ctx.fillRect(0, 0, 1, 1)
      return Array.from(ctx.getImageData(0, 0, 1, 1).data.slice(0, 3))
    }
    return [rgb(getComputedStyle(el).color), rgb(getComputedStyle(document.documentElement).getPropertyValue('--bg'))]
  })
  const lum = (c: number[]) => {
    const [r, g, b] = c.map((v) => ((v /= 255) <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4))
    return 0.2126 * r + 0.7152 * g + 0.0722 * b
  }
  const [hi, lo] = [Math.max(lum(fg), lum(bg)), Math.min(lum(fg), lum(bg))]
  expect((hi + 0.05) / (lo + 0.05)).toBeGreaterThanOrEqual(3)
})

// A mouse drag between two page points (800 x 1200 page), which may lie outside the stage.
async function drawBetween(page: Page, from: [number, number], to: [number, number]) {
  // The mouse can't press below the window, which is where the foot of the page starts under a wrapped header.
  await page.getByTestId('ce-stage').scrollIntoViewIfNeeded()
  const b = (await page.getByTestId('ce-stage').boundingBox())!
  const at = ([px, py]: [number, number]) => [b.x + (px / 800) * b.width, b.y + (py / 1200) * b.height] as const
  const [x1, y1] = at(from)
  const [x2, y2] = at(to)
  await page.mouse.move(x1, y1)
  await page.mouse.down()
  await page.mouse.move((x1 + x2) / 2, (y1 + y2) / 2, { steps: 4 })
  await page.mouse.move(x2, y2, { steps: 4 })
  await page.mouse.up()
}

test('Delete box sends one DELETE with the page rev, selects nothing, and Undo brings the box back', async ({ page }) => {
  const s = await open(page)
  await box(page, 12).click()
  await page.getByRole('button', { name: 'Delete box' }).click()
  await expect(box(page, 12)).toHaveCount(0)
  await expect(page.getByLabel('English')).toHaveCount(0)
  expect(s.posts).toEqual([{ method: 'DELETE', rev: 1 }])
  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(box(page, 12)).toBeVisible()
  expect(s.undos).toEqual([{ expected_rev: 2 }])
  expect(s.comic.unmocked).toEqual([])
})

test('a refused Delete box shows the error and reloads the page', async ({ page }) => {
  const s = await open(page)
  await box(page, 12).click()
  const before = s.pageGets
  s.conflictNext = true
  await page.getByRole('button', { name: 'Delete box' }).click()
  await expect(page.getByRole('alert')).toBeVisible()
  await expect.poll(() => s.pageGets).toBeGreaterThan(before)
  await expect(box(page, 12)).toBeVisible()
  await box(page, 12).click()
  await page.getByRole('button', { name: 'Delete box' }).click()
  await expect(box(page, 12)).toHaveCount(0)
  expect(s.posts.map((p) => p.rev)).toEqual([1, 2])
})

test('Draw sends one POST with the rectangle, selects the new box and returns to Select', async ({ page }) => {
  const s = await open(page)
  await page.getByRole('button', { name: 'Draw' }).click()
  await expect(page.getByRole('button', { name: 'Draw' })).toHaveAttribute('aria-pressed', 'true')
  await drawBetween(page, [200, 800], [500, 900])
  await expect(page.getByLabel('English')).toBeVisible()
  expect(s.posts).toHaveLength(1)
  expect(s.posts[0].method).toBe('POST')
  expect(s.posts[0].rev).toBe(1)
  const r = s.posts[0].region!
  expect(Math.abs(r.x - 200)).toBeLessThan(8)
  expect(Math.abs(r.y - 800)).toBeLessThan(8)
  expect(Math.abs(r.w - 300)).toBeLessThan(10)
  expect(Math.abs(r.h - 100)).toBeLessThan(10)
  await expect(page.getByRole('button', { name: 'Select' })).toHaveAttribute('aria-pressed', 'true')
  await expect(box(page, 32)).toHaveAttribute('data-selected', 'true')
  expect(s.patches).toHaveLength(0)

  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(box(page, 32)).toHaveCount(0)
  expect(s.undos).toEqual([{ expected_rev: 2 }])
})

test('Brush draws a box, then reads and translates it with the new page rev', async ({ page }) => {
  const s = await open(page)
  await page.getByRole('button', { name: 'Brush' }).click()
  await expect(page.getByRole('button', { name: 'Brush' })).toHaveAttribute('aria-pressed', 'true')
  await drawBetween(page, [200, 800], [500, 900])
  await expect(page.getByLabel('English')).toHaveValue('Who?')
  expect(s.posts).toHaveLength(1)
  expect(s.posts[0].rev).toBe(1)
  expect(s.redos).toEqual([{ expected_rev: 2, mode: 'both' }])
  await expect(page.getByRole('button', { name: 'Select' })).toHaveAttribute('aria-pressed', 'true')
  await expect(box(page, 32)).toHaveAttribute('data-selected', 'true')
  expect(s.comic.unmocked).toEqual([])
})

test('Remove paints strokes, shows them, and Clean sends them with the page rev', async ({ page }) => {
  const s = await open(page)
  await page.getByRole('button', { name: 'Remove' }).click()
  await expect(page.getByTestId('ce-stage')).toHaveAttribute('data-tool', 'remove')
  const size = page.getByLabel('Brush size')
  await expect(size).toHaveValue('6')
  await expect(size).toHaveAttribute('min', '4')
  await expect(size).toHaveAttribute('max', '40')
  const clean = page.getByRole('button', { name: 'Clean painted area' })
  await expect(clean).toBeDisabled()
  await drawBetween(page, [200, 800], [500, 900])
  await expect(page.getByTestId('ce-ink')).toBeVisible()
  await expect(clean).toBeEnabled()
  await clean.click()
  await expect.poll(() => s.erases.length).toBe(1)
  expect(s.erases[0].expected_rev).toBe(1)
  expect(s.erases[0].strokes).toHaveLength(1)
  expect(s.erases[0].strokes[0].r).toBe(6)
  expect(s.erases[0].strokes[0].p.length).toBeGreaterThan(1)
  await expect(page.getByTestId('ce-ink')).toHaveCount(0)
  expect(s.posts).toEqual([])
  // Undo takes the strokes back at once but the picture only follows on a redraw, and the status line says so.
  await page.getByRole('button', { name: 'Undo', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: /picture|drawn/i })).toContainText('Edits not drawn yet. Save page to see them.')
  expect(s.comic.unmocked).toEqual([])
})

test('Remove: Undo stroke drops the last painted stroke, Restore marks its strokes, and a ring shows the brush', async ({ page }) => {
  const s = await open(page)
  await page.getByRole('button', { name: 'Remove' }).click()
  const clean = page.getByRole('button', { name: 'Clean painted area' })
  const undoStroke = page.getByRole('button', { name: 'Undo stroke' })
  await expect(undoStroke).toBeDisabled()
  await drawBetween(page, [200, 800], [500, 900])
  await page.getByRole('button', { name: 'Restore', exact: true }).click()
  await drawBetween(page, [200, 1000], [500, 1100])
  await undoStroke.click()
  await expect(clean).toBeEnabled()
  await drawBetween(page, [200, 1000], [500, 1100])
  await clean.click()
  await expect.poll(() => s.erases.length).toBe(1)
  expect(s.erases[0].strokes).toHaveLength(2)
  expect(s.erases[0].strokes[0].m).toBeUndefined()
  expect(s.erases[0].strokes[1].m).toBe('restore')
  expect(s.comic.unmocked).toEqual([])
})

test('a reversed drag that leaves the page is clamped to it', async ({ page }) => {
  const s = await open(page)
  await page.getByRole('button', { name: 'Draw' }).click()
  await drawBetween(page, [100, 1100], [-200, 900])
  await expect.poll(() => s.posts.length).toBe(1)
  const r = s.posts[0].region!
  expect(r.x).toBe(0)
  expect(Math.abs(r.w - 100)).toBeLessThan(8)
  expect(Math.abs(r.y - 900)).toBeLessThan(8)
  expect(Math.abs(r.h - 200)).toBeLessThan(10)
})

test('a tiny drag sends nothing and Draw stays active', async ({ page }) => {
  const s = await open(page)
  await page.getByRole('button', { name: 'Draw' }).click()
  await drawBetween(page, [200, 800], [203, 802])
  await page.getByTestId('ce-stage').click({ position: { x: 100, y: 500 } })
  expect(s.posts).toEqual([])
  await expect(page.getByRole('button', { name: 'Draw' })).toHaveAttribute('aria-pressed', 'true')
})

test('a refused Draw shows the error and reloads the page', async ({ page }) => {
  const s = await open(page)
  const before = s.pageGets
  s.conflictNext = true
  await page.getByRole('button', { name: 'Draw' }).click()
  await drawBetween(page, [200, 800], [500, 900])
  await expect(page.getByRole('alert')).toBeVisible()
  await expect.poll(() => s.pageGets).toBeGreaterThan(before)
  await page.getByRole('button', { name: 'Draw' }).click()
  await drawBetween(page, [200, 800], [500, 900])
  await expect(page.getByRole('alert')).toHaveCount(0)
  expect(s.posts.map((p) => p.rev)).toEqual([1, 2])
})

test('a Kind change is one PATCH with the page rev, and Undo puts the kind back', async ({ page }) => {
  const s = await open(page)
  await box(page, 11).click()
  await expect(page.getByLabel('Kind', { exact: true })).toHaveValue('bubble')
  await page.getByLabel('Kind', { exact: true }).selectOption('narration')
  expect(s.patches).toHaveLength(0)
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect.poll(() => s.patches.length).toBe(1)
  expect(s.patches[0].body).toEqual({ expected_rev: 1, expected: { kind: 'bubble' }, changes: { kind: 'narration' } })
  await expect(page.getByLabel('Kind', { exact: true })).toHaveValue('narration')
  const stale = page.getByText('Kind changed. Translate again to use it.')
  await expect(stale).toBeVisible()
  await page.getByRole('button', { name: 'Undo' }).click()
  await expect(page.getByLabel('Kind', { exact: true })).toHaveValue('bubble')
  await expect(stale).toHaveCount(0)
  await page.getByLabel('Kind', { exact: true }).selectOption({ label: 'Thought' })
  await expect(stale).toBeVisible()
  await page.getByRole('button', { name: 'Translate again' }).click()
  await expect(stale).toHaveCount(0)
  await expect(page.getByLabel('Kind', { exact: true })).toHaveValue('thought')
  expect(s.comic.unmocked).toEqual([])
})

test('a drawn box starts as a bubble and takes the Kind chosen after it', async ({ page }) => {
  const s = await open(page)
  await page.getByRole('button', { name: 'Draw' }).click()
  await drawBetween(page, [200, 800], [500, 900])
  await expect(box(page, 32)).toHaveAttribute('data-selected', 'true')
  await expect(page.getByLabel('Kind', { exact: true })).toHaveValue('bubble')
  await page.getByLabel('Kind', { exact: true }).selectOption('sfx')
  await page.getByRole('button', { name: 'Apply' }).click()
  await expect.poll(() => s.patches.length).toBe(1)
  expect(s.patches[0].path).toMatch(/\/regions\/32$/)
  expect(s.patches[0].body).toEqual({ expected_rev: 2, expected: { kind: 'bubble' }, changes: { kind: 'sfx' } })
  expect(s.posts.map((p) => p.method)).toEqual(['POST'])
})

test('Mark checked sends the proofreader mark for this page and needs no page rev', async ({ page }) => {
  const sent: unknown[] = []
  await open(page)
  await page.route(/\/api\/scanlate\/dramas\/7\/pages\/\d+\/checked$/, (route) => {
    sent.push(route.request().postDataJSON())
    return route.fulfill({ json: { page_id: pageIdOf(7, 0), checked: true } })
  })
  await page.getByRole('button', { name: 'Mark checked' }).click()
  await expect.poll(() => sent.length).toBe(1)
  expect(sent[0]).toEqual({ checked: true })
})

test('a failed Mark checked says so instead of doing nothing', async ({ page }) => {
  await open(page)
  await page.route(/\/api\/scanlate\/dramas\/7\/pages\/\d+\/checked$/, (route) => route.fulfill({ status: 500, json: { error: { code: 'internal', message: 'no' } } }))
  await page.getByRole('button', { name: 'Mark checked' }).click()
  await expect(page.getByText('Could not save the mark. Try again.')).toBeVisible()
})

test('an answer that arrives after Next belongs to the old page and is not drawn on the new one', async ({ page }) => {
  const s = await mockEditor(page)
  s.history.push(structuredClone(s.regions)) // gives page 1 something to undo
  await page.goto('/#/comic/7/edit?page=1')
  await expect(box(page, 11)).toBeVisible()
  const pageTwo = pageIdOf(7, 1)
  await page.route(new RegExp(`/api/scanlate/dramas/7/pages/${pageTwo}$`), (route) =>
    route.fulfill({
      json: {
        id: pageTwo, drama_id: 7, ordinal: 2, width: 800, height: 1200, rev: 1, undo_depth: 0, has_rendered: true, run_notes: [],
        regions: [{ id: 51, idx: 0, x: 50, y: 50, w: 200, h: 100, translated_text: 'Page two only.', source_text: '第二页', kind: 'bubble', skip: false, font_size: 0, font: null, color: null, locked: false, align: null, outline: null, line_spacing: null, tilt: null, include_sfx: false }],
      },
    }))
  let release: () => void = () => {}
  const held = new Promise<void>((r) => (release = r))
  await page.route(/\/pages\/\d+\/undo$/, async (route) => {
    await held
    await route.fallback()
  })
  await page.getByRole('button', { name: 'Undo', exact: true }).click()
  // Next is not disabled while the write answers; the page changes under it.
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(box(page, 51)).toBeVisible()
  release()
  await page.waitForTimeout(300)
  await expect(box(page, 51)).toBeVisible()
  await expect(box(page, 11)).toHaveCount(0)
})

test('Find and replace previews first, applies the previewed count, and undo sends back what changed', async ({ page }) => {
  await open(page)
  const change = { page_id: pageIdOf(7, 0), region_id: 11, before: 'Door', after: 'Gate' }
  const sent: { path: string; body: Record<string, unknown> }[] = []
  await page.route(/\/api\/scanlate\/dramas\/7\/replace-text(\/preview|\/undo)?$/, (route) => {
    const path = new URL(route.request().url()).pathname.replace('/api/scanlate/dramas/7/replace-text', '') || '/'
    sent.push({ path, body: route.request().postDataJSON() })
    if (path === '/preview') return route.fulfill({ json: { matches: 1, pages: 1, samples: [change], too_many: false } })
    if (path === '/undo') return route.fulfill({ json: { restored: 1, skipped: 0, render_started: true } })
    return route.fulfill({ json: { changed: [change], skipped: 0, render_started: true } })
  })
  await page.getByRole('button', { name: 'Find and replace' }).click()
  await page.getByLabel('Find', { exact: true }).fill('door')
  await page.getByLabel('Replace with').fill('gate')
  await expect(page.getByRole('button', { name: 'Replace all' })).toBeDisabled()
  await page.getByRole('button', { name: 'Preview', exact: true }).click()
  await expect(page.getByTestId('replace-preview')).toContainText('1 text boxes on 1 pages would change')
  await page.getByRole('button', { name: 'Replace all' }).click()
  await expect(page.getByRole('dialog').getByRole('status')).toContainText('Changed 1 text boxes')
  await page.getByRole('button', { name: 'Undo last replace' }).click()
  await expect(page.getByRole('dialog').getByRole('status')).toContainText('Put back 1 text boxes')
  expect(sent.map((s) => s.path)).toEqual(['/preview', '/', '/undo'])
  expect(sent[1].body).toMatchObject({ find: 'door', replace: 'gate', expected_matches: 1 })
  expect(sent[2].body).toEqual({ changes: [change] })
})
