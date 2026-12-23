import { expect, test } from './fixtures'
import { hitHeight, installHitArea } from './hitArea'
import { mockJobsApi, pageJobs } from './jobsMenuMocks'

// The Jobs page on a phone (390x844, touch): cards instead of a table, no
// sideways scroll, 44px targets, tap through to a stage.

test.beforeEach(async ({ page }) => {
  await installHitArea(page)
})

async function noSideways(page: import('@playwright/test').Page) {
  const { scroll, client } = await page.evaluate(() => ({
    scroll: document.documentElement.scrollWidth,
    client: document.documentElement.clientWidth,
  }))
  expect(scroll, 'page scrolls sideways').toBeLessThanOrEqual(client)
}

const long = 'x'.repeat(300)

test('phone: cards with title, status, progress and 44px actions, no sideways scroll', async ({ page }) => {
  const jobs = pageJobs()
  jobs[3] = { ...jobs[3], description: `Export Alex ${long}`, error: `Provider failed: ${long}` }
  const log = await mockJobsApi(page, jobs, true)
  await page.goto('/#/jobs')
  await expect(page.getByTestId('jobs-table')).toHaveCount(0)
  const cards = page.getByTestId('jobs-cards').locator('> li')
  await expect(cards).toHaveCount(2)
  await expect(page.getByTestId('jobs-attention').getByTestId('job-attention-burned_video_4')).toBeVisible()
  const first = cards.first()
  await expect(first.getByRole('link', { name: 'Signal', exact: true })).toBeVisible()
  await expect(first).toContainText('Translate Signal')
  await expect(first.getByRole('progressbar')).toHaveAttribute('aria-valuenow', '40')
  await expect(first).toContainText('40%')

  await page.getByRole('group', { name: 'Status' }).getByRole('button', { name: /^All/ }).click()
  await expect(cards).toHaveCount(5)
  await page.getByRole('button', { name: 'Details for Transcribe Signal' }).click()
  await expect(page.getByTestId('job-details-transcribe_3')).toBeVisible()

  // Every control is a 44px target (dense buttons keep a 44px hit area).
  const targets = await page.locator('.jobs-page button, .jobs-page a, .jobs-page select, .jobs-page input')
    .evaluateAll((els) => els.filter((e) => (e as HTMLElement).offsetParent !== null)
      .map((e) => ({ h: window.hitHeight(e), text: (e.textContent || (e as HTMLInputElement).placeholder || e.tagName).trim().slice(0, 30) })))
  expect(targets.length).toBeGreaterThan(8)
  expect(targets.filter(({ h }) => h < 44)).toEqual([])
  await noSideways(page)

  // Cancel is on the running card (back on Active), as a 44px target.
  await page.getByRole('group', { name: 'Status' }).getByRole('button', { name: /^Active/ }).click()
  const cancel = first.getByRole('button', { name: 'Cancel Translate Signal' })
  expect(await hitHeight(cancel)).toBeGreaterThanOrEqual(44)
  await cancel.tap()
  const confirm = first.getByRole('button', { name: 'Confirm cancel' })
  expect(await hitHeight(confirm)).toBeGreaterThanOrEqual(44)
  await confirm.tap()
  await expect.poll(() => log.cancelled).toEqual(['translate_3'])
  if (process.env.JOBS_SCREENS_DIR) await page.screenshot({ path: `${process.env.JOBS_SCREENS_DIR}/jobs-page-phone.png`, fullPage: true })
})

test('phone: tap through from a job to its stage', async ({ page }) => {
  await mockJobsApi(page, pageJobs(), true)
  await page.goto('/#/jobs')
  await page.getByRole('link', { name: 'Open translate for Translate Signal' }).tap()
  await expect(page).toHaveURL(/#\/drama\/3\/translate$/)
})

test('phone: a failed job with a long name and error fits', async ({ page }) => {
  const jobs = pageJobs()
  jobs[3] = { ...jobs[3], description: `Export Alex ${long}`, error: `Provider failed: ${long}` }
  await mockJobsApi(page, jobs, true)
  await page.goto('/#/jobs')
  await page.getByRole('group', { name: 'Status' }).getByRole('button', { name: /^Failed/ }).click()
  await expect(page.getByTestId('jobs-cards').locator('> li')).toHaveCount(1)
  await noSideways(page)
})

test('phone: the queue line and my place in the queue fit', async ({ page }) => {
  const jobs = pageJobs()
  jobs[1] = { ...jobs[1], owned_by_me: true }
  await mockJobsApi(page, jobs, true)
  await page.goto('/#/jobs')
  await expect(page.getByTestId('jobs-queue-line')).toHaveText('1 job running (all lanes), 1 waiting in the GPU queue')
  await expect(page.getByTestId('jobs-cards').getByTestId('job-place-dub_4')).toHaveText('Waiting: #1 in the GPU queue')
  await noSideways(page)
})

test('phone: the popover job name opens its stage', async ({ page }) => {
  await mockJobsApi(page, pageJobs())
  await page.goto('/#/library')
  await page.getByRole('button', { name: /^Jobs \(/ }).tap()
  const panel = page.getByRole('region', { name: 'Jobs' })
  await panel.getByRole('link', { name: 'Translate Signal' }).tap()
  await expect(page).toHaveURL(/#\/drama\/3\/translate$/)
})

for (const scheme of ['light', 'dark'] as const) {
  test(`phone ${scheme}: a failed transcription reads Failed with its reason, and nothing scrolls sideways`, async ({ page }) => {
    await page.emulateMedia({ colorScheme: scheme })
    const t = Math.floor(Date.now() / 1000)
    await mockJobsApi(page, [{
      job_id: 'transcribe_3', status: 'done', progress: null, message: '', error: null, gpu_touching: false, updated_at: t,
      owned_by_me: true, page: null, kind: 'transcribe', drama_id: 3, description: 'Transcription (title #3)',
      started_at: t - 120, finished_at: t - 100, outcome: 'failed', outcome_message: `The speech model could not be downloaded. ${long}`,
    }], true)
    await page.goto('/#/jobs')
    const card = page.getByTestId('jobs-cards').locator('> li').first()
    await expect(card.locator('.pill')).toHaveText('Failed')
    await expect(card).not.toContainText('Done')
    await expect(card.locator('strong')).toHaveText('Transcription')
    await expect(card.getByRole('link', { name: 'Signal', exact: true })).toBeVisible()
    await noSideways(page)
    if (process.env.JOBS_SCREENS_DIR) await page.screenshot({ path: `${process.env.JOBS_SCREENS_DIR}/jobs-phone-failed-${scheme}.png`, fullPage: true })
  })
}

test('phone: a long queue folds up, opens ten at a time and nothing scrolls inside the page', async ({ page }) => {
  const [running, queued] = pageJobs()
  const jobs = [
    running,
    ...Array.from({ length: 47 }, (_, i) => ({ ...queued, job_id: `dub_${100 + i}`, description: `Dub Title ${i}`, owned_by_me: false })),
  ]
  await mockJobsApi(page, jobs, true)
  await page.goto('/#/jobs')
  await expect(page.getByTestId('jobs-cards').locator('> li')).toHaveCount(2)
  const fold = page.getByTestId('jobs-waiting')
  await expect(fold).toContainText('Waiting in the queue')
  await expect(fold).toContainText('47')
  await expect(fold).not.toHaveAttribute('open', '')
  const closedHeight = await page.evaluate(() => document.documentElement.scrollHeight)
  expect(closedHeight).toBeLessThan(2500)

  await fold.locator('summary').click()
  const waiting = page.getByTestId('jobs-waiting-cards').locator('> li')
  await expect(waiting).toHaveCount(10)
  await fold.getByRole('button', { name: 'Show 10 more' }).click()
  await expect(waiting).toHaveCount(20)
  await expect(page.locator('.jobs-page .scroll-box')).toHaveCount(0)
  const first = waiting.first()
  expect((await first.boundingBox())!.height).toBeLessThan(110)
  await noSideways(page)
})

test('phone: a few waiting jobs stay in the list', async ({ page }) => {
  await mockJobsApi(page, pageJobs(), true)
  await page.goto('/#/jobs')
  await expect(page.getByTestId('jobs-waiting')).toHaveCount(0)
  await expect(page.getByTestId('jobs-cards').locator('> li')).toHaveCount(2)
})

test('phone: the waiting fold sits under the running jobs, above the finished ones', async ({ page }) => {
  const [running, queued, done] = pageJobs()
  const jobs = [running, ...Array.from({ length: 4 }, (_, i) => ({ ...queued, job_id: `dub_${200 + i}`, description: `Dub Title ${i}` })), done]
  await mockJobsApi(page, jobs, true)
  await page.goto('/#/jobs')
  await page.getByRole('group', { name: 'Status' }).getByRole('button', { name: /^All/ }).click()
  const rows = page.getByTestId('jobs-cards').locator('> li')
  await expect(rows).toHaveCount(3)
  await expect(rows.nth(0)).toContainText('Translate Signal')
  await expect(rows.nth(1).getByTestId('jobs-waiting')).toBeVisible()
  await expect(rows.nth(2)).toContainText('Transcribe Signal')
})

test('phone: a waiting job without a title page keeps its stage button', async ({ page }) => {
  const [, queued] = pageJobs()
  const jobs = Array.from({ length: 4 }, (_, i) => ({ ...queued, job_id: `dub_${300 + i}`, description: `Dub Title ${i}`, ...(i === 0 ? { drama_id: null, kind: 'other' as const, page: 'sources' as const } : {}) }))
  await mockJobsApi(page, jobs, true)
  await page.goto('/#/jobs')
  await page.getByTestId('jobs-waiting').locator('summary').click()
  const withTitle = page.getByTestId('job-row-dub_301')
  await expect(withTitle.getByRole('link', { name: /^Open / })).toHaveCount(0)
  await expect(page.getByTestId('job-row-dub_300').getByRole('link', { name: /^Open sources/ })).toBeVisible()
})

test('phone: filter rows share one left edge and a stale Failed chip is not remembered', async ({ page }) => {
  await page.addInitScript(() => localStorage.setItem('baihe.pref.jobs.filters', JSON.stringify({ status: 'failed', search: '', kind: 'all', range: 'all', mine: false })))
  await mockJobsApi(page, pageJobs().filter((j) => j.status !== 'error'), true)
  await page.goto('/#/jobs')
  await expect(page.getByTestId('jobs-cards').locator('> li').first()).toBeVisible()
  const status = page.getByRole('group', { name: 'Status' })
  await expect(status.getByRole('button', { name: /^Failed 0/ })).toHaveAttribute('aria-pressed', 'false')

  const box = async (l: import('@playwright/test').Locator) => (await l.boundingBox())!
  const search = await box(page.getByPlaceholder('Search jobs'))
  const kind = await box(page.getByRole('combobox', { name: 'Kind' }))
  const range = await box(page.getByRole('combobox', { name: 'Time range' }))
  const chips = await box(status)
  expect(Math.abs(search.x - chips.x)).toBeLessThanOrEqual(1)
  expect(Math.abs(kind.x - chips.x)).toBeLessThanOrEqual(1)
  expect(Math.abs(kind.width - range.width)).toBeLessThanOrEqual(1)
  expect(Math.abs(search.x + search.width - (range.x + range.width))).toBeLessThanOrEqual(1)
})
