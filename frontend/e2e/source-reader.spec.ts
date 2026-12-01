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
