import { expect, test, type Page } from '@playwright/test'
import { openFold } from './foldHelpers'
import { setLibraryView } from './mockHelpers'
import { CONFIRM_REVERT_MS } from '../src/components/confirmButtonState'

// Library admin (selection bar, Backup and Storage tabs, PC-only deletes).
// Real API for the bulk flow on two dramas this spec creates and deletes
// (the seeded three stay untouched); page.route mocks for job states,
// restore errors, remote mode and presets.

const BACKUP_CHECK = {
  kind: 'db-only', made_at: '2026-09-30T14:05:00+00:00', titles: 12, library_titles: 15, titles_missing: 3,
  titles_missing_names: ['Saga', 'Signal', 'Tide'], people_missing: ['ann@example.com'], refusal: null,
}

// A Library tools fold's summary ("Profiles" plus its count badge).
const presetsSummary = (page: Page) => page.locator('summary', { hasText: 'Profiles' })

async function createDrama(page: Page, title: string): Promise<number> {
  const r = await page.request.post('/api/dramas', { data: { source_language: 'zh', title_en: title } })
  expect(r.ok()).toBeTruthy()
  const id = (await r.json()).id
  // One translated line: the API refuses status "translated" for a title without one.
  const srt = '1\n00:00:01,000 --> 00:00:02,000\n你好\nHello\n'
  const imp = await page.request.post(`/api/subtitle-import/dramas/${id}/apply`, {
    headers: { 'X-Baihe-Local': '1' },
    multipart: { file: { name: 'a.srt', mimeType: 'text/plain', buffer: Buffer.from(srt) }, mode: 'source', split_bilingual: 'true' },
  })
  expect(imp.ok()).toBeTruthy()
  return id
}

test.describe('selection bar (real API)', () => {
  const ids: number[] = []

  test.afterAll(async ({ request }) => {
    for (const id of ids) await request.delete(`/api/dramas/${id}?confirm=true&confirm_text=DELETE`)
  })

  test('select two, set status, translate needs aligned, typed DELETE removes both', async ({ page }) => {
    ids.push(await createDrama(page, 'Admin E2E One'), await createDrama(page, 'Admin E2E Two'))
    await page.goto('/')
    await page.getByLabel('Search titles, people, tags and series').fill('Admin E2E')
    await expect(page.getByTestId('drama-count')).toHaveText('2 titles')
    // List view: select mode works there too; a picked row is highlighted.
    await setLibraryView(page, { layout: 'List' })
    await expect(page.getByRole('checkbox', { name: 'Select Admin E2E One' })).toHaveCount(0)
    await page.getByRole('button', { name: 'Select', exact: true }).click()

    await page.locator('tbody tr', { hasText: 'Admin E2E One' }).click()
    await page.locator('tbody tr', { hasText: 'Admin E2E Two' }).click()
    await expect(page.locator('tbody tr.picked')).toHaveCount(2)
    const bar = page.getByRole('region', { name: 'Selection' })
    await expect(bar.getByTestId('selected-count')).toHaveText('2 selected')
    // Links and buttons inside a row do not toggle it; Space on the hidden checkbox toggles once.
    await page.locator('tbody tr', { hasText: 'Admin E2E One' }).getByRole('button', { name: /^Details/ }).click()
    await page.keyboard.press('Escape')
    await expect(bar.getByTestId('selected-count')).toHaveText('2 selected')
    await page.getByRole('checkbox', { name: 'Select Admin E2E One' }).focus()
    await page.keyboard.press('Space')
    await expect(bar.getByTestId('selected-count')).toHaveText('1 selected')
    await page.keyboard.press('Space')
    await expect(bar.getByTestId('selected-count')).toHaveText('2 selected')
    // Opening details does not change the selection.
    await expect(page.getByRole('dialog', { name: 'Admin E2E One' })).toHaveCount(0)

    // Status… and Lists… ask first: Cancel changes nothing and the menu goes back to blank.
    const rows = page.locator('tbody tr', { hasText: 'Admin E2E' })
    const status = bar.getByRole('combobox', { name: 'Set status' })
    const statusQuestion = bar.getByRole('alertdialog', { name: 'Confirm status change' })
    await status.selectOption('aligned')
    await expect(statusQuestion).toContainText('Set 2 titles to Transcribed?')
    await statusQuestion.getByRole('button', { name: 'Cancel' }).click()
    await expect(status).toHaveValue('')
    await expect(rows.filter({ hasText: 'Transcribed' })).toHaveCount(0)
    // Arrow keys only move the choice: nothing is asked until Enter or Apply, so every option can be reached.
    await status.focus()
    await page.keyboard.press('ArrowDown')
    await page.keyboard.press('ArrowDown')
    await expect(statusQuestion).toHaveCount(0)
    const moved = await status.inputValue()
    expect(moved).not.toBe('')
    await page.keyboard.press('Enter')
    await expect(statusQuestion).toBeVisible()
    await expect(status).toHaveValue(moved)
    await statusQuestion.getByRole('button', { name: 'Cancel' }).click()
    for (const [value, label] of [['aligned', 'Transcribed'], ['translated', 'Translated']] as const) {
      await status.selectOption(value)
      await statusQuestion.getByRole('button', { name: 'Confirm' }).click()
      await expect(page.getByTestId('bulk-result')).toContainText('Updated 2.')
      await expect(rows.filter({ hasText: label })).toHaveCount(2)
      await expect(statusQuestion).toHaveCount(0)
    }

    const lists = bar.getByRole('combobox', { name: 'Lists' })
    const listQuestion = bar.getByRole('alertdialog', { name: 'Confirm list change' })
    for (const [pick, text, favorites] of [['add', 'Add 2 titles to Favorite?', 2], ['remove', 'Remove 2 titles from Favorite?', 0]] as const) {
      await lists.selectOption(`${pick}:Favorite`)
      await expect(listQuestion).toContainText(text)
      await listQuestion.getByRole('button', { name: 'Confirm' }).click()
      await expect(rows.filter({ hasText: 'Favorite' })).toHaveCount(favorites)
      await expect(lists).toHaveValue('')
    }

    await expect(bar.getByRole('button', { name: 'Translate 0' })).toBeDisabled()
    await expect(bar).toContainText('Still needed: a selected title with status Transcribed.')

    await bar.getByRole('button', { name: 'Delete…' }).click()
    await expect(bar).toContainText('Delete 2 titles with lines and files. Can’t be undone.')
    const confirm = bar.getByRole('button', { name: 'Delete 2' })
    await bar.getByLabel(/Type DELETE to confirm/).fill('delete')
    await expect(confirm).toBeDisabled()
    await bar.getByLabel(/Type DELETE to confirm/).fill('DELETE')
    await confirm.click()
    await expect(page.getByTestId('drama-count')).toHaveText('0 titles')
    await expect(page.getByRole('region', { name: 'Selection' })).toHaveCount(0)
    // The result outlives the bar.
    await expect(page.getByTestId('bulk-result')).toContainText('Deleted 2.')
  })

  test('Shift-click and Shift+Space pick every title in between', async ({ page }) => {
    const mine: number[] = []
    for (let i = 1; i <= 6; i += 1) mine.push(await createDrama(page, `Range E2E ${i}`))
    ids.push(...mine)
    await page.goto('/')
    await page.getByLabel('Search titles, people, tags and series').fill('Range E2E')
    await expect(page.getByTestId('drama-count')).toHaveText('6 titles')
    await page.getByRole('button', { name: 'Select', exact: true }).click()
    const count = page.getByRole('region', { name: 'Selection' }).getByTestId('selected-count')
    const card = (n: number) => page.locator('.drama-grid li').nth(n - 1)

    await card(1).click()
    await card(5).click({ modifiers: ['Shift'] })
    await expect(count).toHaveText('5 selected')
    // The clicks pick titles; they must not also mark the text between them.
    expect(await page.evaluate(() => window.getSelection()?.toString() ?? '')).toBe('')
    // The hidden checkbox does the same from the keyboard.
    await card(6).getByRole('checkbox').focus()
    await page.keyboard.press('Shift+Space')
    await expect(count).toHaveText('6 selected')
    // Starting from a title just un-picked, the range clears.
    await card(2).click()
    await expect(count).toHaveText('5 selected')
    await card(4).click({ modifiers: ['Shift'] })
    await expect(count).toHaveText('3 selected')

    // The List view's rows work the same way.
    await setLibraryView(page, { layout: 'List' })
    const row = (n: number) => page.locator('tbody tr').nth(n - 1)
    await row(2).click()
    await row(4).click({ modifiers: ['Shift'] })
    await expect(count).toHaveText('6 selected')

    // Other specs count this library's titles.
    for (const id of mine) await page.request.delete(`/api/dramas/${id}?confirm=true&confirm_text=DELETE`)
  })
})

test.describe('Backup and Storage tabs (mocked)', () => {
  async function openSection(page: Page, tab: 'organize' | 'backup' | 'storage' = 'backup') {
    await page.goto(`/#/library-tools?tab=${tab}`)
  }

  test('export job (Organize tab) reaching done shows the download link', async ({ page }) => {
    let polls = 0
    await page.route('**/api/library/admin/export', (r) =>
      r.fulfill({ json: { job_id: 'library_export_zip', drama_ids: [1] } }))
    await page.route('**/api/jobs/library_export_zip', (r) => {
      polls += 1
      if (polls === 1) return r.fulfill({ status: 404, json: { error: { code: 'not_found', message: 'No job.' } } })
      const status = polls < 3 ? 'running' : 'done'
      return r.fulfill({ json: {
        job_id: 'library_export_zip', status, progress: status === 'done' ? 1 : 0.4, message: '', error: null,
        description: null, gpu_touching: false, started_at: 1, finished_at: null, updated_at: 1,
      } })
    })
    await page.route('**/api/library/admin/artifacts/export/info', (r) =>
      polls >= 3
        ? r.fulfill({ json: { kind: 'export', name: 'dramas_export_20260929.zip', size: 2048 } })
        : r.fulfill({ status: 404, json: { error: { code: 'not_found', message: 'No artifact available.' } } }))
    await openSection(page, 'organize')
    await openFold(page, 'Export')
    await page.getByRole('button', { name: /Export all translated/ }).click()
    const link = page.getByTestId('download-export')
    await expect(link).toHaveText('Download dramas_export_20260929.zip')
    await expect(link).toHaveAttribute('href', '/api/library/admin/artifacts/export')
  })

  test('restore is blocked while a job runs, and a 422 shows the server text', async ({ page }) => {
    let jobRunning = true
    await page.route('**/api/jobs', (r) => r.fulfill({ json: {
      count: 1,
      items: [{ job_id: 'translate_1', status: jobRunning ? 'running' : 'done', progress: 0.5, message: '',
        error: null, description: null, gpu_touching: false, started_at: 1, finished_at: null, updated_at: 1 }],
    } }))
    let restoreHeaders: Record<string, string> = {}
    await page.route('**/api/library/admin/restore/check', (r) => r.fulfill({ json: BACKUP_CHECK }))
    await page.route('**/api/library/admin/restore', (r) => {
      restoreHeaders = r.request().headers()
      return r.fulfill({ status: 422, json: { error: { code: 'validation_error',
        message: 'That file is not a Baihe library backup.' } } })
    })
    await openSection(page)
    await page.locator('summary', { has: page.locator('.section-title', { hasText: /^Restore$/ }) }).click()
    await page.getByLabel('Backup file', { exact: true }).setInputFiles({ name: 'b.zip', mimeType: 'application/zip', buffer: Buffer.from('PK') })
    await page.getByLabel(/Type RESTORE to confirm/).fill('RESTORE')
    const restore = page.getByRole('button', { name: 'Restore', exact: true })
    await expect(page.getByText('Wait for the running job to finish.')).toBeVisible()
    await expect(restore).toBeDisabled()

    jobRunning = false
    // The jobs list re-reads on window focus (or every 10 s while the push stream is down); focus makes that read happen
    // now instead of racing the 10 s poll against this wait.
    await page.evaluate(() => window.dispatchEvent(new Event('focus')))
    await expect(restore).toBeEnabled({ timeout: 8000 })
    await restore.click()
    await expect(page.getByText('That file is not a Baihe library backup.')).toBeVisible()
    expect(restoreHeaders['x-baihe-local']).toBe('1')
  })

  test('a chosen backup is shown beside this library first; one person\'s backup gets no Restore button', async ({ page }) => {
    const restoreFold = page.locator('summary', { has: page.locator('.section-title', { hasText: /^Restore$/ }) })
    const file = page.getByLabel('Backup file', { exact: true })
    let answer: object = { ...BACKUP_CHECK, kind: 'one-person', titles: 1, refusal: 'This backup holds one person\'s items only.' }
    await page.route('**/api/library/admin/restore/check', (r) => r.fulfill({ json: answer }))
    await page.route('**/api/library/admin/restore', (r) => r.fulfill({ json: {
      restored: true, sessions_revoked: 0, media_kept: false, previous_library_kept: true, titles_left_behind: 2,
      files_left_behind: 5, source_settings_reset: false, accounts_restored: 0, titles_reassigned: 0,
      backup_has_accounts: true, folders_left_behind: [] } }))
    await openSection(page)
    await restoreFold.click()
    await file.setInputFiles({ name: 'person.zip', mimeType: 'application/zip', buffer: Buffer.from('PK') })
    await expect(page.getByText('This backup holds one person\'s items only.')).toBeVisible()
    await expect(page.getByLabel(/Type RESTORE to confirm/)).toHaveCount(0)

    answer = BACKUP_CHECK
    await file.setInputFiles({ name: 'library.db', mimeType: 'application/octet-stream', buffer: Buffer.from('db') })
    const facts = page.getByTestId('restore-check')
    await expect(facts).toContainText('Database only')
    await expect(facts).toContainText('12 titles')
    await expect(facts).toContainText('15 titles, 3 not in this backup: “Saga”, “Signal”, “Tide”')
    await expect(page.getByText(/Spending limits and this month's spending go back/)).toBeVisible()
    await page.getByLabel(/Type RESTORE to confirm/).fill('RESTORE')
    await page.getByRole('button', { name: 'Restore', exact: true }).click()
    await expect(page.getByText(/2 titles and 5 files that this backup does not have are in the previous library/)).toBeVisible()
  })

  test('scan then clean needs CLEAN; changing the preset clears the scan', async ({ page }) => {
    let cleanBody: unknown = null
    await page.route('**/api/library/admin/storage?*', (r) => r.fulfill({ json: {
      preset: 'balanced', categories_to_clean: ['temp_files'], total_bytes: 48.2e9, reclaimable_bytes: 3.1e9,
      would_free_bytes: 2.4e9, per_drama: [],
      categories: [
        { key: 'temp_files', label: 'Temporary files', note: '', bytes: 2.4e9, selected: true },
        { key: 'dub_clips', label: 'Dub clips', note: '', bytes: 0.7e9, selected: false },
      ],
    } }))
    await page.route('**/api/library/admin/storage/clean', (r) => {
      cleanBody = r.request().postDataJSON()
      return r.fulfill({ json: { preset: 'balanced', freed_bytes: 2.3e9,
        results: [{ drama_id: 1, ok: true }, { drama_id: 2, ok: false, error: 'job_running' }] } })
    })
    await openSection(page, 'storage')
    const cleanUp = page.getByRole('button', { name: 'Clean up…' })
    await expect(cleanUp).toBeDisabled()
    await page.getByRole('button', { name: 'Scan' }).click()
    await expect(page.getByTestId('storage-scan')).toHaveText(
      'Library 48.2 GB · 3.1 GB reclaimable · this preset frees 2.4 GB')
    await expect(page.getByText('Dub clips: 700.0 MB kept')).toBeVisible()

    await page.getByLabel('Cleanup preset', { exact: true }).selectOption('minimal')
    await expect(page.getByTestId('storage-scan')).toHaveCount(0)
    await expect(cleanUp).toBeDisabled()
    await page.getByLabel('Cleanup preset', { exact: true }).selectOption('balanced')

    await page.getByRole('button', { name: 'Scan' }).click()
    await cleanUp.click()
    const go = page.getByRole('button', { name: 'Clean up', exact: true })
    await page.getByLabel(/Type CLEAN to confirm/).fill('clean')
    await expect(go).toBeDisabled()
    await page.getByLabel(/Type CLEAN to confirm/).fill('CLEAN')
    await go.click()
    await expect(page.getByText('Freed 2.3 GB. 1 title skipped (job running).')).toBeVisible()
    expect(cleanBody).toEqual({ preset: 'balanced', confirm: true, confirm_text: 'CLEAN' })
  })

  test('remote meta: the PC-only tabs are left out; bar has Translate but no Delete or Export', async ({ page }) => {
    await page.route('**/api/meta', (r) => r.fulfill({ json: {
      app: 'Baihe Studio', api_version: '0.1', environment: 'production', local: false } }))
    await openSection(page)
    for (const name of ['Backup', 'Storage']) await expect(page.getByRole('tab', { name })).toHaveCount(0)
    await expect(page.getByRole('button', { name: /Back up library|Scan|Export all/ })).toHaveCount(0)
    await page.goto('/#/library')
    // Grid view: Select turns the cards into checkboxes.
    await page.getByRole('button', { name: 'Select', exact: true }).click()
    await page.locator('.drama-grid li', { hasText: 'Signal' }).click()
    await expect(page.getByRole('checkbox', { name: 'Select Signal' })).toBeChecked()
    // The hidden checkbox is the keyboard control: Space toggles once, not twice.
    await page.getByRole('checkbox', { name: 'Select Signal' }).focus()
    await page.keyboard.press('Space')
    await expect(page.getByRole('checkbox', { name: 'Select Signal' })).not.toBeChecked()
    await page.keyboard.press('Space')
    await expect(page.getByRole('checkbox', { name: 'Select Signal' })).toBeChecked()
    const bar = page.getByRole('region', { name: 'Selection' })
    await expect(bar.getByTestId('selected-count')).toHaveText('1 selected')
    await expect(bar.getByRole('button', { name: 'Delete…' })).toHaveCount(0)
    await expect(bar.getByRole('button', { name: /Export \.zip/ })).toHaveCount(0)
    // Members may bulk translate from their own device; Signal is not aligned yet.
    await expect(bar.getByRole('button', { name: 'Translate 0' })).toBeDisabled()
    await expect(bar).toContainText('Still needed: a selected title with status Transcribed.')
    await expect(bar).not.toContainText('PC only')
    await page.getByRole('button', { name: 'Done selecting' }).click()
    await expect(page.getByRole('region', { name: 'Selection' })).toHaveCount(0)
    await page.getByRole('button', { name: 'Details: Signal' }).click()
    const detail = page.getByRole('dialog', { name: 'Signal' })
    await expect(detail).not.toContainText('PC only')
    await expect(detail.getByRole('button', { name: 'Delete title…' })).toHaveCount(0)
  })
})

test('selection bar: two groups, 120px at most, and a reason under each button that is off leads to the queue', async ({ page }) => {
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/#/library')
  await page.getByRole('button', { name: 'Select', exact: true }).click()
  // Not started, so both Translate and Export are off: the tallest the bar gets.
  await page.locator('.drama-grid li', { hasText: 'Signal' }).click()
  const bar = page.getByRole('region', { name: 'Selection' })
  await expect(bar.getByRole('group', { name: 'Change' }).getByRole('combobox')).toHaveCount(3)
  const run = bar.getByRole('group', { name: 'Run' })
  await expect(run).toContainText('Still needed: a selected title with status Transcribed.')
  await expect(run).toContainText('Still needed: a selected title with status Translated, Dubbed or Exported.')
  await expect(run.getByRole('switch', { name: 'With originals' })).toBeVisible()
  expect((await bar.boundingBox())!.height).toBeLessThanOrEqual(120)

  const instead = run.getByRole('button', { name: 'Add to queue instead' })
  await expect(instead).toHaveCount(2)
  await instead.last().click()
  const sheet = page.getByRole('dialog', { name: 'Add to queue' })
  await expect(sheet.getByRole('switch', { name: 'Tonight' })).toBeVisible()
  await expect(sheet.getByRole('button', { name: 'Add 1 to queue' })).toBeEnabled()
  await page.keyboard.press('Escape')
  await expect(sheet).toBeHidden()

  // Under 1024px the actions move into a sheet.
  await page.setViewportSize({ width: 1000, height: 800 })
  await expect(bar.getByRole('combobox')).toHaveCount(0)
  expect((await bar.boundingBox())!.height).toBeLessThanOrEqual(64)
  await bar.getByRole('button', { name: 'Actions' }).click()
  await expect(page.getByRole('dialog', { name: 'Actions for 1 title' }).getByRole('combobox', { name: 'Set status' })).toBeVisible()
})

test('preset delete is two-step: first press makes no call, second sends confirm', async ({ page }) => {
  const calls: unknown[] = []
  let deleted = false
  await page.route('**/api/library/presets', (r) => r.fulfill({ json: {
    items: deleted ? [] : [{ id: 7, name: 'Wuxia preset', translation_engine: 'claude', engine_model: null,
      style_preset: null, locale: null }],
  } }))
  await page.route('**/api/library/presets/7/delete', (r) => {
    calls.push(r.request().postDataJSON())
    deleted = true
    return r.fulfill({ json: { preset_id: 7, deleted: true } })
  })
  await page.goto('/#/library-tools')
  await openFold(page, 'Profiles')
  await page.getByLabel('More for Wuxia preset', { exact: true }).click()
  // The sentence about titles that used the profile is Delete's tooltip.
  await expect(page.getByRole('button', { name: 'Delete Wuxia preset' })).toHaveAttribute('title', 'Titles that used it keep their settings.')

  await page.getByRole('button', { name: 'Delete Wuxia preset' }).click()
  const confirm = page.getByRole('button', { name: 'Confirm delete Wuxia preset' })
  await expect(confirm).toBeVisible()
  expect(calls).toHaveLength(0)
  await page.keyboard.press('Escape')
  await expect(confirm).toHaveCount(0)

  await page.getByRole('button', { name: 'Delete Wuxia preset' }).click()
  await page.getByRole('button', { name: 'Confirm delete Wuxia preset' }).click()
  await expect.poll(() => calls).toEqual([{ confirm: true }])
  await expect(presetsSummary(page)).toHaveCount(0)
})

test('an armed delete reverts after the idle time', async ({ page }) => {
  await page.route('**/api/library/voice-bank', (r) => r.fulfill({ json: {
    items: [{ id: 3, name: 'Narrator', language: 'en', clone_engine: null, source_drama: null, clip_available: false }],
  } }))
  await page.goto('/#/library-tools')
  await openFold(page, 'Voice bank')
  await page.getByRole('button', { name: 'Delete Narrator' }).click()
  await expect(page.getByRole('button', { name: 'Confirm delete Narrator' })).toBeVisible()
  await expect(page.getByRole('button', { name: 'Confirm delete Narrator' })).toHaveCount(0, { timeout: CONFIRM_REVERT_MS + 2000 })
  await expect(page.getByRole('button', { name: 'Delete Narrator' })).toBeFocused()
})

test('voice bank Details: English is a clip language, and after Replace the cursor is on what the clip says', async ({ page }) => {
  const voice = { id: 4, name: 'Narrator', language: 'en', clone_engine: 'omnivoice', source_drama: null,
    clip_available: false, notes: '', ref_text: 'old words' }
  await page.route('**/api/library/voice-bank', (r) => r.fulfill({ json: { items: [voice] } }))
  await page.route('**/api/library/voice-bank/4/clip', (r) => r.fulfill({ json: voice }))
  await page.goto('/#/library-tools')
  await openFold(page, 'Voice bank')
  await page.getByRole('button', { name: 'Details of Narrator' }).click()
  const details = page.getByRole('group', { name: 'Details of Narrator' })
  await expect(details.getByLabel('Language')).toHaveValue('en')
  await details.getByLabel(/Replace the clip/).setInputFiles({ name: 'new.wav', mimeType: 'audio/wav', buffer: Buffer.from('RIFF') })
  await expect(details.getByText('Clip replaced. Check what the new clip says.')).toBeVisible()
  await expect(details.getByLabel('What the clip says')).toBeFocused()

  await page.route('**/api/meta', (r) => r.fulfill({ json: {
    app: 'Baihe Studio', api_version: '0.1', environment: 'production', local: false } }))
  await page.reload()
  await openFold(page, 'Voice bank')
  await page.getByRole('button', { name: 'Details of Narrator' }).click()
  await expect(page.getByRole('group', { name: 'Details of Narrator' }).getByLabel('What the clip says')).toBeVisible()
  await expect(page.getByLabel(/Replace the clip/)).toHaveCount(0)
})

test('a failed delete re-enables the first step with focus; one press then only arms', async ({ page }) => {
  let calls = 0
  await page.route('**/api/library/presets', (r) => r.fulfill({ json: {
    items: [{ id: 9, name: 'Slow preset', translation_engine: 'claude', engine_model: null,
      style_preset: null, locale: null }],
  } }))
  await page.route('**/api/library/presets/9/delete', async (r) => {
    calls += 1
    await new Promise((res) => setTimeout(res, 400))
    return r.fulfill({ status: 409, json: { error: { code: 'conflict', message: 'A job is running.' } } })
  })
  await page.goto('/#/library-tools')
  await openFold(page, 'Profiles')
  await page.getByLabel('More for Slow preset', { exact: true }).click()
  await page.getByRole('button', { name: 'Delete Slow preset' }).click()
  await page.getByRole('button', { name: 'Confirm delete Slow preset' }).click()
  const first = page.getByRole('button', { name: 'Delete Slow preset' })
  await expect(page.locator('.confirm-button[aria-busy="true"]')).toHaveCount(1)
  await expect(first).toBeEnabled()
  await expect(first).toBeFocused()
  await expect(page.getByText('A job is running.')).toBeVisible()
  expect(calls).toBe(1)
  await first.click()
  await expect(page.getByRole('button', { name: 'Confirm delete Slow preset' })).toBeVisible()
  expect(calls).toBe(1)
})
