import { expect, test, type Page } from '@playwright/test'
import { mockJobsApi } from './jobsMenuMocks'
import { setLibraryView } from './mockHelpers'
import { mockQueueApi } from './queueMocks'

// Library selection bar "Add to queue": real API for the Library list (titles this
// spec creates and deletes), /api/queue mocked. It only adds; nothing starts.

async function createDrama(page: Page, title: string): Promise<number> {
  const r = await page.request.post('/api/dramas', { data: { source_language: 'zh', title_en: title } })
  expect(r.ok()).toBeTruthy()
  return (await r.json()).id
}

test.describe('Library bar: Add to queue', () => {
  const ids: number[] = []

  test.afterAll(async ({ request }) => {
    for (const id of ids) await request.delete(`/api/dramas/${id}?confirm=true&confirm_text=DELETE`)
  })

  test('select three, add all steps, see the skip reason, find them in the Queue', async ({ page }) => {
    const titles = ['Queue E2E One', 'Queue E2E Two', 'Queue E2E Three']
    for (const t of titles) ids.push(await createDrama(page, t))
    await mockJobsApi(page, [], true)
    const mock = await mockQueueApi(page)
    mock.refuse[ids[2]] = 'Title not found.'
    await page.goto('/')
    await page.getByLabel('Search titles, people, tags and series').fill('Queue E2E')
    await expect(page.getByTestId('drama-count')).toHaveText('3 titles')
    await setLibraryView(page, { layout: 'List' })
    await page.getByRole('button', { name: 'Select', exact: true }).click()
    for (const t of titles) await page.locator('tbody tr', { hasText: t }).click()
    const bar = page.getByRole('region', { name: 'Selection' })
    await bar.getByRole('button', { name: 'Add to queue…' }).click()
    const sheet = page.getByRole('dialog', { name: 'Add to queue' })
    const step = sheet.getByRole('combobox', { name: 'Step' })
    await expect(step).toHaveValue('translate')
    await expect(step.locator('option')).toHaveText(['Transcribe', 'Translate', 'Export subtitles', 'All steps'])
    await expect(sheet.getByText('Transcribe replaces the current lines')).toHaveCount(0)
    await step.selectOption('all')
    await expect(sheet.getByText('Transcribe replaces the current lines of every ticked title')).toBeVisible()
    await sheet.getByRole('button', { name: 'Add 3 to queue' }).click()
    await expect(sheet).toBeHidden()
    const result = bar.getByTestId('queue-add-result')
    await expect(result).toContainText('Added 2, skipped 1')
    await expect(result).toContainText('Queue E2E Three (Title not found)')
    expect(mock.addBodies).toEqual([{ drama_ids: expect.arrayContaining(ids), step: 'all' }])
    expect(mock.calls).not.toContain('/start')

    await result.getByRole('link', { name: 'Queue' }).click()
    const card = page.getByRole('region', { name: 'Queue' })
    await expect(card.getByTestId('queue-items').locator('> li')).toHaveCount(6)
  })
})
