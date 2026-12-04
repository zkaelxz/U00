import { expect, test } from './fixtures'
import { mockJobs, sampleJobs } from './jobsMenuMocks'

// The header Jobs button with /api/jobs mocked: badge, panel, Cancel, "All jobs".

test('badge counts active jobs and the panel lists active first', async ({ page }) => {
  const cancelled = await mockJobs(page)
  await page.goto('/#/library')
  const button = page.getByRole('button', { name: 'Jobs (2 jobs running)' })
  await expect(button).toBeVisible()
  await expect(page.getByTestId('jobs-count')).toHaveText('2')
  await button.click()
  const panel = page.getByRole('region', { name: 'Jobs' })
  const names = await panel.locator('.jobs-item-name').allTextContents()
  expect(names).toEqual([
    'Transcribe Episode 12 with a rather long title',
    'Dub Episode 3',
    'Translate finished episode',
    'Export broken',
  ])
  await expect(panel.getByText('Running', { exact: true })).toBeVisible()
  await expect(panel.getByText('Failed', { exact: true })).toBeVisible()
  await expect(panel.getByRole('button', { name: /Delete/ })).toHaveCount(0)
  await panel.getByRole('button', { name: 'Cancel Dub Episode 3' }).click()
  await expect.poll(() => cancelled).toEqual(['q1'])
  await page.keyboard.press('Escape')
  await expect(panel).toBeHidden()
})

test('a package install is named by what it is for, not by its raw package name', async ({ page }) => {
  const t = Math.floor(Date.now() / 1000)
  const base = { progress: 0.3, message: 'Collecting ctranslate2', error: null, gpu_touching: false, updated_at: t, owned_by_me: true, started_at: t - 30, finished_at: null }
  await mockJobs(page, [{ ...base, job_id: 'dependency_install', status: 'running', description: 'Installing faster_whisper' }])
  await page.goto('/#/library')
  await page.getByRole('button', { name: /^Jobs/ }).click()
  const panel = page.getByRole('region', { name: 'Jobs' })
  await expect(panel.locator('.jobs-item-name')).toHaveText(['Installing Whisper'])
  await expect(panel.getByRole('button', { name: 'Cancel Installing Whisper' })).toBeVisible()
})

test('the panel offers Force stop only for a job stuck in Cancelling', async ({ page }) => {
  const stuck = sampleJobs().map((j) => (j.job_id === 'r1' ? { ...j, can_force_stop: true } : j))
  await mockJobs(page, stuck)
  await page.goto('/#/library')
  await page.getByRole('button', { name: /^Jobs/ }).click()
  const panel = page.getByRole('region', { name: 'Jobs' })
  await expect(panel.getByRole('button', { name: /^Force stop/ })).toHaveCount(1)
  await panel.getByRole('button', { name: /^Force stop/ }).click()
  await expect(panel.getByRole('button', { name: 'Confirm force stop' })).toBeVisible()
})

test('no badge at zero, and All jobs opens the Jobs page', async ({ page }) => {
  await mockJobs(page, [])
  await page.goto('/#/library')
  const button = page.getByRole('button', { name: 'Jobs', exact: true })
  await expect(button).toBeVisible()
  await expect(page.getByTestId('jobs-count')).toHaveCount(0)
  await button.click()
  await expect(page.getByText('No jobs yet.')).toBeVisible()
  await page.getByRole('link', { name: 'All jobs' }).click()
  await expect(page).toHaveURL(/#\/jobs$/)
})

test('the button hides when the viewer may not list jobs', async ({ page }) => {
  await page.route((u) => u.pathname === '/api/jobs', (route) =>
    route.fulfill({ status: 403, contentType: 'application/json', body: JSON.stringify({ error: { code: 'forbidden', message: 'No.' } }) }),
  )
  await page.goto('/#/library')
  await expect(page.getByRole('button', { name: /^Alerts/ })).toBeVisible()
  await expect(page.getByRole('button', { name: /^Jobs/ })).toHaveCount(0)
})

test('a job name in the panel links to its stage, its page, or the Jobs page when neither is known', async ({ page }) => {
  await mockJobs(page, [
    { job_id: 'translate_3', status: 'running', progress: null, message: '', error: null, description: 'Translate Signal', gpu_touching: false, started_at: 1, finished_at: null, updated_at: 1, owned_by_me: true, drama_id: 3, kind: 'translate' },
    { job_id: 'lncrawl_9', status: 'running', progress: null, message: '', error: null, description: 'Import novel', gpu_touching: false, started_at: 1, finished_at: null, updated_at: 1, owned_by_me: true, drama_id: null, kind: 'other', page: null },
    { job_id: 'sources_search', status: 'running', progress: null, message: '', error: null, description: 'Search sources', gpu_touching: false, started_at: 1, finished_at: null, updated_at: 1, owned_by_me: true, drama_id: null, kind: 'other', page: 'sources' },
  ])
  await page.goto('/#/library')
  await page.getByRole('button', { name: 'Jobs (3 jobs running)' }).click()
  const panel = page.getByRole('region', { name: 'Jobs' })
  await expect(panel.getByRole('link', { name: 'Translate Signal' })).toHaveAttribute('href', '#/drama/3/translate')
  await expect(panel.getByRole('link', { name: 'Search sources' })).toHaveAttribute('href', '#/sources')
  await expect(panel.getByRole('link', { name: 'Import novel' })).toHaveAttribute('href', '#/jobs')
  await panel.getByRole('link', { name: 'Translate Signal' }).click()
  await expect(page).toHaveURL(/#\/drama\/3\/translate$/)
  await expect(panel).toBeHidden()
})

test("the GPU line sits in the panel, not under the Library's title", async ({ page }) => {
  await mockJobs(page)
  const metric = (name: string, value: number) => ({ name, label: name, unit: '', low: false, enabled: true, limit: null, minutes: 5, value, alerting: false, past_seconds: null })
  await page.route(/\/api\/diagnostics\/resources$/, (route) => route.fulfill({
    contentType: 'application/json',
    body: JSON.stringify({ sampled_seconds_ago: 4, sample_seconds: 30, metrics: [metric('gpu_memory', 62.4), metric('gpu_temp', 71.2)] }),
  }))
  await page.goto('/#/library')
  await expect(page.getByTestId('stats')).toBeVisible()
  await expect(page.getByTestId('gpu-line')).toHaveCount(0)
  await page.getByRole('button', { name: /^Jobs/ }).click()
  const panel = page.getByRole('region', { name: 'Jobs' })
  await expect(panel.getByTestId('gpu-line')).toContainText('GPU memory 62% · 71 °C')
  await expect(panel.getByRole('button', { name: 'Refresh GPU reading' })).toBeVisible()
})

test('a Quick read working on the PC shows in the badge and the panel, and Drop stops it', async ({ page }) => {
  await mockJobs(page, [])
  const run = { run_id: 'run-aaaaaaaa', site: 'site.example', chapter: 'series/ch-4', pages_received: 5, pages_left: 3, running_seconds: 40 }
  let items = [run]
  const dropped: string[] = []
  await page.route('**/api/jobs/quick-reads/*/drop', async (route) => {
    dropped.push(route.request().url())
    items = []
    await route.fulfill({ json: { dropped_runs: 1, dropped_pages: 3 } })
  })
  await page.route('**/api/jobs/quick-reads', (route) => route.fulfill({ json: { items, count: items.length, recent: [] } }))
  await page.goto('/#/library')
  await expect(page.getByTestId('jobs-count')).toHaveText('1')
  await page.getByRole('button', { name: /^Jobs/ }).click()
  const section = page.getByTestId('jobs-quick-reads')
  await expect(section).toContainText('site.example / series/ch-4')
  await expect(section).toContainText('3 of 5 pages left')
  await section.getByRole('link', { name: 'All Quick reads' }).click()
  await expect(page.getByTestId('quick-read-runs')).toBeVisible()
  await page.getByRole('button', { name: /^Jobs/ }).click()
  await page.getByRole('button', { name: 'Drop site.example / series/ch-4' }).click()
  await expect.poll(() => dropped.length).toBe(1)
  await expect(page.getByTestId('jobs-quick-reads')).toHaveCount(0)
})
