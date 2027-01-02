import { expect, test, type Page } from '@playwright/test'

import { openDetailsTab } from './source-groups'

// Reorder or delete chapters on the Details tab of a comic title (the seeded drama 2 served as a
// manhwa). The chapter list and both write routes are mocked, so the seeded library never changes.

const CHAPTERS = [
  { id: 'c:1', title: 'Chapter 1', pages: 12, chars: null },
  { id: 'c:10', title: 'Chapter 10', pages: 20, chars: null },
  { id: 'c:2', title: 'Chapter 2', pages: 15, chars: null },
]

async function open(page: Page) {
  const drama = await (await page.request.get('/api/library/dramas/2')).json()
  await page.route('**/api/library/dramas/2', (r) => r.fulfill({ json: { ...drama, media_type: 'manhwa', title_en: 'Example Saga' } }))
  await page.route('**/api/dramas/2/restructure', (r) =>
    r.fulfill({ json: { drama_id: 2, kind: 'comic', chapters: CHAPTERS, targets: [] } }))
  const calls: { path: string; body: unknown }[] = []
  await page.route('**/api/dramas/2/chapters/reorder', (r) => {
    calls.push({ path: 'reorder', body: r.request().postDataJSON() })
    return r.fulfill({ json: { chapters: 3, changed: true } })
  })
  await page.route('**/api/dramas/2/chapters/delete', (r) => {
    calls.push({ path: 'delete', body: r.request().postDataJSON() })
    return r.fulfill({ json: { deleted_chapters: 1, deleted_pages: 20, snapshot: '20270102-000000-000000001-delete-2', warnings: [] } })
  })
  await page.goto('/#/drama/2/source')
  await openDetailsTab(page)
  await page.locator('.section-title', { hasText: 'Reorder or delete chapters' }).click()
  await expect(page.getByTestId('comic-chapter-edit')).toBeVisible()
  return calls
}

test('a chapter moves one place, and the whole list is sent in the new order', async ({ page }) => {
  const calls = await open(page)
  await page.getByRole('button', { name: 'Move “Chapter 2” earlier' }).click()
  await expect(page.getByTestId('comic-chapter-edit').getByRole('status')).toHaveText('Order saved.')
  expect(calls).toEqual([{ path: 'reorder', body: { order: ['c:1', 'c:2', 'c:10'] } }])
  await expect(page.getByRole('button', { name: 'Move “Chapter 1” earlier' })).toBeDisabled()
  await expect(page.getByRole('button', { name: 'Move “Chapter 2” later' })).toBeDisabled()
})

test('sort by chapter number puts Chapter 10 after Chapter 2', async ({ page }) => {
  const calls = await open(page)
  await page.getByRole('button', { name: 'Sort by chapter number' }).click()
  await expect.poll(() => calls).toEqual([{ path: 'reorder', body: { order: ['c:1', 'c:2', 'c:10'] } }])
})

test('delete names the chapter, asks first, and Keep it sends nothing', async ({ page }) => {
  const calls = await open(page)
  await page.getByRole('button', { name: 'Delete “Chapter 10”' }).click()
  const ask = page.getByRole('alertdialog', { name: 'Confirm delete' })
  await expect(ask).toContainText('Delete “Chapter 10” (20 pages)?')
  await ask.getByRole('button', { name: 'Keep it' }).click()
  await expect(ask).toHaveCount(0)
  expect(calls).toEqual([])
  await page.getByRole('button', { name: 'Delete “Chapter 10”' }).click()
  await ask.getByRole('button', { name: 'Delete this chapter' }).click()
  await expect(page.getByTestId('comic-chapter-edit').getByRole('status')).toContainText('Deleted “Chapter 10”')
  expect(calls).toEqual([{ path: 'delete', body: { chapter_ids: ['c:10'], confirm: true } }])
})
