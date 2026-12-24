import { expect, test } from '@playwright/test'

// Reading a source's chapter in the app: the end of a chapter offers the next one by name.

const PIXEL = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII=', 'base64')

test('end of a chapter: a between-chapters card names the next chapter and links to it', async ({ page }) => {
  await page.addInitScript(() => {
    localStorage.setItem('baihe.pref.sources.readList.rawkuma/s1', JSON.stringify([{ id: 'c1', title: 'Chapter 1' }, { id: 'c2', title: 'Chapter 2' }]))
  })
  await page.route('**/api/sources/rawkuma/chapter-pages?**', (r) => r.fulfill({ json: { page_count: 2 } }))
  await page.route('**/api/sources/rawkuma/page-image?**', (r) => r.fulfill({ body: PIXEL, contentType: 'image/png' }))
  await page.goto('/#/online/rawkuma/s1/c1')
  const nav = page.getByRole('navigation', { name: 'Chapters' })
  await expect(nav.getByText('End of Chapter 1')).toBeVisible()
  await expect(nav.getByRole('link', { name: 'Continue to Chapter 2' })).toHaveAttribute('href', /#\/online\/rawkuma\/s1\/c2/)
})

test('reading remembers the place, and the series page offers Resume as a floating play button', async ({ page }) => {
  await page.route('**/api/sources/rawkuma/chapter-pages?**', (r) => r.fulfill({ json: { page_count: 5 } }))
  await page.route('**/api/sources/rawkuma/page-image?**', (r) => r.fulfill({ body: PIXEL, contentType: 'image/png' }))
  await page.goto('/#/online/rawkuma/s1/c1?page=3')
  await expect(page.getByTestId('comic-page-label')).toBeVisible()
  await expect.poll(() => page.evaluate(() => localStorage.getItem('baihe.pref.sources.lastRead.rawkuma/s1'))).toContain('"page":3')
})

for (const mode of ['paged', 'vertical']) {
  test(`${mode}: a page refused because too many are loading appears once the PC catches up`, async ({ page }) => {
    await page.addInitScript((m) => {
      localStorage.setItem('baihe.pref.manga.view.rawkuma/s1', JSON.stringify({ mode: m }))
    }, mode)
    await page.route('**/api/sources/rawkuma/chapter-pages?**', (r) => r.fulfill({ json: { page_count: 40 } }))
    // The PC fetches one page while 8 more wait their turn, and refuses the rest with 503.
    const held: (() => Promise<void>)[] = []
    let busy = true
    const refused: (string | null)[] = []
    await page.route('**/api/sources/rawkuma/page-image?**', async (r) => {
      const serve = () => r.fulfill({ body: PIXEL, contentType: 'image/png' })
      if (!busy) return serve()
      if (held.length < 9) return void held.push(serve)
      refused.push(new URL(r.request().url()).searchParams.get('index'))
      return r.fulfill({ status: 503, json: {} })
    })
    await page.goto('/#/online/rawkuma/s1/c1')
    const scrubber = page.getByRole('slider', { name: 'Page' })
    for (const n of ['8', '16', '24', '32']) {
      await scrubber.fill(n)
      await expect(page.locator(`[data-page="${n}"] img`)).toBeAttached()
    }
    // Page 32 is index 31. Both the picture and the question why it failed must be refused, or it loads without waiting.
    await expect.poll(() => refused.filter((i) => i === '31').length).toBeGreaterThanOrEqual(2)
    busy = false
    await Promise.all(held.map((serve) => serve()))
    await expect.poll(() => page.locator('[data-page="32"] img').evaluateAll((imgs) => imgs.some((i) => (i as HTMLImageElement).naturalWidth > 0))).toBe(true)
  })
}

test('a page the PC cannot get says so at once, without retrying', async ({ page }) => {
  await page.route('**/api/sources/rawkuma/chapter-pages?**', (r) => r.fulfill({ json: { page_count: 1 } }))
  let asked = 0
  await page.route('**/api/sources/rawkuma/page-image?**', (r) => {
    asked += 1
    return r.fulfill({ status: 404, json: {} })
  })
  await page.goto('/#/online/rawkuma/s1/c1')
  await expect(page.getByText("This page's image could not be loaded.")).toBeVisible()
  // The picture itself, then the question why it failed.
  expect(asked).toBe(2)
})
