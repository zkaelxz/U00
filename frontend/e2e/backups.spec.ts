import { expect, test, type Page } from '@playwright/test'

import { CHOOSE_SNAPSHOT, OTHER_COPY, mockBackups } from './backupsMocks'
import { openFold } from './foldHelpers'
import { openSettingsGroups } from './settingsNav'

// Automatic backups, desktop (Library tools > Backup; Settings keeps a summary and a link). The settings test runs against the
// real seeded API (a throwaway library) and resets what it changed; the
// Back up now and copies tests use the stateful mocks in backupsMocks.ts.
// BACKUP_SHOTS_DIR=<dir> also saves review screenshots.

const SHOTS = process.env.BACKUP_SHOTS_DIR

const card = (page: Page) => page.locator('.auto-backup')

async function openAuto(page: Page) {
  await page.goto('/#/library-tools?tab=backup')
  await openFold(page, 'Automatic backups')
  return card(page)
}

async function openAdmin(page: Page) {
  await page.goto('/#/library-tools?tab=backup')
  await openFold(page, 'Saved automatic copies')
  return page.getByTestId('snapshot-block')
}

test.describe('Automatic backups card (real API)', () => {
  // The default is on; the flow below starts from off.
  test.beforeAll(async ({ request }) => {
    await request.post('/api/backups/settings', { data: { enabled: false } })
  })

  test.afterAll(async ({ request }) => {
    await request.post('/api/backups/settings', { data: { enabled: false, frequency: 'daily', folder: '' } })
  })

  test('the toggle and frequency persist; a bad folder is refused in plain words', async ({ page }) => {
    const c = await openAuto(page)
    await expect(c).toContainText('Keeps up to 11 copies: the newest from each of the 7 most recent days with a backup')
    const auto = c.getByRole('switch', { name: 'Back up automatically' })
    await expect(auto).not.toBeChecked()
    // Daily is the default.
    await expect(c.getByRole('radio', { name: 'Daily' })).toBeChecked()
    await expect(c.getByRole('switch', { name: /Include media/ })).not.toBeChecked()

    const saved = page.waitForResponse((r) => r.url().endsWith('/api/backups/settings') && r.request().method() === 'POST')
    await auto.click()
    expect((await saved).request().postDataJSON()).toEqual({ enabled: true })
    await expect(auto).toBeChecked()
    await expect(c).toContainText(/Next backup:/)

    const freq = page.waitForResponse((r) => r.url().endsWith('/api/backups/settings') && r.request().method() === 'POST')
    await c.getByRole('radio', { name: 'Weekly' }).check()
    expect((await freq).request().postDataJSON()).toEqual({ frequency: 'weekly' })

    await page.reload()
    await openAuto(page)
    await expect(card(page).getByRole('switch', { name: 'Back up automatically' })).toBeChecked()
    await expect(card(page).getByRole('radio', { name: 'Weekly' })).toBeChecked()

    const folder = card(page).getByRole('textbox', { name: 'Backup folder' })
    await expect(folder).toHaveAttribute('placeholder', 'Default: backups\\auto in your library')
    await folder.fill('relative/folder')
    await folder.blur()
    // The server's folder message carries no path, so it is shown as is.
    await expect(card(page).getByRole('alert')).toHaveText(
      'The backup folder must be a full folder path, starting with the drive letter.',
    )
  })
})

test.describe('Settings search (mocked)', () => {
  test('Settings has no backup card; a search for backups links to the Backup tab', async ({ page }) => {
    await mockBackups(page)
    await page.goto('/#/settings')
    await openSettingsGroups(page, 'Advanced')
    await expect(page.getByRole('region', { name: 'Automatic backups', exact: true })).toHaveCount(0)
    await page.getByRole('searchbox', { name: 'Search settings' }).fill('backup')
    await page.getByRole('navigation', { name: 'On other pages' }).getByRole('link', { name: /Backups: schedule/ }).click()
    await expect(page).toHaveURL(/#\/library-tools\?tab=backup/)
    await expect(page.getByRole('tab', { name: 'Backup', exact: true })).toHaveAttribute('aria-selected', 'true')
  })
})

test.describe('Back up now and the copies (mocked)', () => {
  test('lists the copies newest first; Back up now adds one at once, no replace question', async ({ page }) => {
    const state = await mockBackups(page, { jobPollsBeforeDone: 2 })
    const c = await openAuto(page)
    await expect(c.getByTestId('auto-backup-snapshot')).toContainText('Database only · 12.3 MB · 3 titles')
    const copies = c.getByRole('list', { name: 'Backup copies, newest first' }).getByRole('listitem')
    await expect(copies).toHaveCount(3)
    await expect(copies.nth(0)).toContainText(/2026.* · Database only · 12.3 MB · daily$/)
    await expect(copies.nth(2)).toContainText(/Database \+ media · 11.0 MB · weekly$/)
    if (SHOTS) {
      await page.setViewportSize({ width: 1440, height: 900 })
      await c.scrollIntoViewIfNeeded()
      await c.screenshot({ path: `${SHOTS}/library-auto-backups-desktop.png` })
      await page.screenshot({ path: `${SHOTS}/library-backup-tab-1440.png`, fullPage: true })
    }

    await c.getByRole('button', { name: 'Back up now' }).click()
    await expect(c.getByText('Backup finished.')).toBeVisible()
    expect(state.posts).toEqual([{ path: '/api/backups/now', body: {} }])
    await expect(copies).toHaveCount(4)
    await expect(copies.nth(0)).toContainText(/12.4 MB · daily$/)
    await expect(c).toContainText(/Last backup: .*2026/)
  })

  test('a folder that cannot be used and a copy short of its media say so', async ({ page }) => {
    const reason = 'There is a library.db in the backup folder. Pick another folder.'
    const state = await mockBackups(page, {
      settings: {
        enabled: true, include_media: true, folder: 'D:\\Backups', folder_problem: reason, problem: 'folder',
        last_run_at: '2026-09-28T09:30:00+00:00', last_media_run_at: '2026-09-21T09:30:00+00:00',
        media_note: '3 of 5 titles have no audio, video or pages in this backup: Alpha, Beta, Gamma.',
      },
    })
    const c = await openAuto(page)
    const folder = c.getByRole('textbox', { name: 'Backup folder' })
    await expect(folder).toHaveValue('D:\\Backups')
    await expect(c.getByRole('alert')).toHaveText(`No backups are made for now. ${reason}`)
    await expect(c.getByTestId('auto-backup-status')).toContainText(/Last backup with media: .*2026/)
    await expect(c.getByTestId('auto-backup-status')).toContainText('The newest copy with media is not complete: 3 of 5 titles')
    await expect(page.getByTestId('backup-health-banner')).toContainText("the backup folder can't be used")
    // Another setting must not send the refused folder along.
    await c.getByRole('radio', { name: 'Weekly' }).check()
    await expect.poll(() => state.posts).toEqual([{ path: '/api/backups/settings', body: { frequency: 'weekly' } }])
    await folder.fill('E:\\Backups')
    await expect(c.getByRole('alert')).toHaveCount(0)
  })

  test('with no copies, Back up now starts at once', async ({ page }) => {
    const state = await mockBackups(page, { snapshot: { exists: false, copies: [] } })
    await openAuto(page)
    await expect(card(page).getByTestId('auto-backup-snapshot')).toHaveText('Newest copy: No snapshot yet.')
    await expect(card(page).getByTestId('auto-backup-copies')).toHaveCount(0)
    await card(page).getByRole('button', { name: 'Back up now' }).click()
    await expect(card(page).getByText('Backup finished.')).toBeVisible()
    expect(state.posts).toEqual([{ path: '/api/backups/now', body: {} }])
  })

  test('Library tools restores from a chosen older copy', async ({ page }) => {
    const state = await mockBackups(page)
    const block = await openAdmin(page)
    await block.getByRole('button', { name: 'Restore one title…' }).click()
    const from = block.getByLabel('Restore from')
    await expect(from).toHaveValue('baihe_snapshot-20260928-093000.zip')
    await expect(block.getByRole('list', { name: 'Titles in the copy' }).getByRole('button')).toHaveCount(3)
    await from.selectOption('baihe_snapshot-20260921-093000.zip')
    const list = block.getByRole('list', { name: 'Titles in the copy' })
    await expect(list.getByRole('button')).toHaveCount(2)
    await list.getByRole('button', { name: /Signal/ }).click()
    await block.getByLabel(/Type RESTORE to confirm/).fill('RESTORE')
    await block.getByRole('button', { name: 'Restore title' }).click()
    await expect(block.getByTestId('restore-result')).toContainText("Restored 'Signal'.")
    expect(state.posts).toEqual([{
      path: '/api/backups/snapshot/restore-drama',
      body: { drama_id: 3, confirm: true, confirm_text: 'RESTORE', snapshot: 'baihe_snapshot-20260921-093000.zip' },
    }])
  })

  test('Library tools imports chosen titles from a backup file', async ({ page }) => {
    const state = await mockBackups(page)
    const block = await openAdmin(page)
    await block.getByRole('button', { name: 'From a backup file…' }).click()
    await block.getByLabel(/Backup file/).setInputFiles({ name: 'bad.zip', mimeType: 'application/zip', buffer: Buffer.from('x') })
    await expect(block.getByRole('alert')).toContainText("That file isn't a Baihe backup")
    await block.getByLabel(/Backup file/).setInputFiles({ name: 'manual.zip', mimeType: 'application/zip', buffer: Buffer.from('zip') })
    const list = block.getByRole('list', { name: 'Titles in the file' })
    await expect(list.getByRole('checkbox')).toHaveCount(2)
    await expect(list).toContainText('with files')
    const start = block.getByRole('button', { name: /^Import/ })
    await expect(start).toBeDisabled()
    await list.getByRole('checkbox', { name: /Manual backup title/ }).check()
    await list.getByRole('checkbox', { name: /Second title/ }).check()
    await block.getByRole('switch', { name: /Add each series to the one of the same name here/ }).click()
    await start.click()
    const notes = block.getByTestId('import-notes')
    await expect(notes).toContainText('no title you have is replaced')
    await expect(notes).toContainText('voice prints combined')
    await expect(notes).toContainText('Files come in for the titles marked "with files".')
    const go = block.getByRole('button', { name: 'Import titles' })
    await block.getByLabel(/Type RESTORE to confirm/).fill('restore')
    await expect(go).toBeDisabled()
    await block.getByLabel(/Type RESTORE to confirm/).fill('RESTORE')
    await go.click()
    await expect(block.getByTestId('import-result')).toContainText('Imported 2 titles. 20 lines. 1 new series. Files for 1 title.')
    expect(state.posts.map((p) => p.path)).toEqual(['/api/backups/import/list', '/api/backups/import/list', '/api/backups/import'])
    expect(state.posts[2].body).toMatchObject({ file: 'manual.zip', drama_ids: [7, 9], join_series: 'true', confirm: 'true', confirm_text: 'RESTORE' })
  })

  test('Library tools deletes one chosen copy, then all of them, each with a typed DELETE', async ({ page }) => {
    const state = await mockBackups(page)
    const block = await openAdmin(page)
    await expect(block.getByTestId('snapshot-info')).toContainText('Database only · 12.3 MB · 3 titles')
    if (SHOTS) {
      await page.setViewportSize({ width: 1440, height: 900 })
      await block.screenshot({ path: `${SHOTS}/library-snapshot-desktop.png` })
      await page.screenshot({ path: `${SHOTS}/library-page-1440.png`, fullPage: true })
    }

    await block.getByRole('button', { name: 'Delete a copy…' }).click()
    // The oldest copy is chosen first.
    await expect(block.getByLabel('Copy to delete')).toHaveValue('baihe_snapshot-20260921-093000.zip')
    const go = block.getByRole('button', { name: 'Delete copy', exact: true })
    await block.getByLabel(/Type DELETE to confirm/).fill('delete')
    await expect(go).toBeDisabled()
    await block.getByLabel(/Type DELETE to confirm/).fill('DELETE')
    await go.click()
    await expect(block.getByText(/^Deleted the copy from .* 2 copies left\.$/)).toBeVisible()
    await expect(block.getByTestId('snapshot-info')).toContainText('Database only · 12.3 MB · 3 titles')

    await block.getByRole('button', { name: 'Delete a copy…' }).click()
    await block.getByLabel('Copy to delete').selectOption({ label: 'All copies (2)' })
    await block.getByLabel(/Type DELETE to confirm/).fill('DELETE')
    await block.getByRole('button', { name: 'Delete all copies', exact: true }).click()
    await expect(block.getByText('All copies deleted.')).toBeVisible()
    await expect(block.getByTestId('snapshot-info')).toHaveText('No snapshot yet.')
    await expect(block.getByRole('button', { name: 'Restore one title…' })).toBeDisabled()
    expect(state.posts).toEqual([
      { path: '/api/backups/snapshot/delete', body: { confirm: true, confirm_text: 'DELETE', snapshot: 'baihe_snapshot-20260921-093000.zip' } },
      { path: '/api/backups/snapshot/delete', body: { confirm: true, confirm_text: 'DELETE', all: true } },
    ])
  })
})

test.describe('Copies from another library or with no clear newest (mocked)', () => {
  test('the card lists the unmanaged copy apart and names no newest copy', async ({ page }) => {
    await mockBackups(page, { snapshot: CHOOSE_SNAPSHOT })
    const c = await openAuto(page)
    await expect(c.getByTestId('auto-backup-snapshot')).toContainText('choose a copy when restoring')
    await expect(c.getByRole('list', { name: 'Backup copies, newest first' }).getByRole('listitem')).toHaveCount(3)
    const other = c.getByRole('list', { name: 'Other or older copies (not managed)' }).getByRole('listitem')
    await expect(other).toHaveCount(1)
    await expect(other.first()).toContainText(/not managed$/)
  })

  test('restore asks for a copy first and warns about an unmanaged one', async ({ page }) => {
    const state = await mockBackups(page, { snapshot: CHOOSE_SNAPSHOT })
    const block = await openAdmin(page)
    await block.getByRole('button', { name: 'Restore one title…' }).click()
    const from = block.getByLabel('Restore from')
    await expect(from).toHaveValue('')
    await expect(block.getByTestId('choose-copy')).toContainText("can't be told for sure")
    await expect(block.getByRole('list', { name: 'Titles in the copy' })).toHaveCount(0)
    await from.selectOption(OTHER_COPY.name)
    await expect(block.getByTestId('unmanaged-restore-warning')).toBeVisible()
    const list = block.getByRole('list', { name: 'Titles in the copy' })
    await list.getByRole('button', { name: /Signal/ }).click()
    await block.getByLabel(/Type RESTORE to confirm/).fill('RESTORE')
    await block.getByRole('button', { name: 'Restore title' }).click()
    await expect(block.getByTestId('restore-result')).toContainText("Restored 'Signal'.")
    expect(state.posts).toEqual([{
      path: '/api/backups/snapshot/restore-drama',
      body: { drama_id: 3, confirm: true, confirm_text: 'RESTORE', snapshot: OTHER_COPY.name },
    }])
  })

  test('delete all keeps the unmanaged copy; deleting it by name warns and says so', async ({ page }) => {
    const state = await mockBackups(page, { snapshot: CHOOSE_SNAPSHOT })
    const block = await openAdmin(page)
    await block.getByRole('button', { name: 'Delete a copy…' }).click()
    await block.getByLabel('Copy to delete').selectOption({ label: "All this library's copies (3)" })
    await expect(block.getByTestId('unmanaged-delete-warning')).toHaveCount(0)
    await block.getByLabel(/Type DELETE to confirm/).fill('DELETE')
    await block.getByRole('button', { name: 'Delete all copies', exact: true }).click()
    await expect(block.getByText("This library's copies deleted; 1 other or older copy was left.")).toBeVisible()

    await block.getByRole('button', { name: 'Delete a copy…' }).click()
    await expect(block.getByLabel('Copy to delete')).toHaveValue(OTHER_COPY.name)
    await expect(block.getByTestId('unmanaged-delete-warning')).toContainText("another PC's backup")
    await block.getByLabel(/Type DELETE to confirm/).fill('DELETE')
    await block.getByRole('button', { name: 'Delete copy', exact: true }).click()
    await expect(block.getByText(/^Deleted the copy from .* No copies left\.$/)).toBeVisible()
    expect(state.posts).toEqual([
      { path: '/api/backups/snapshot/delete', body: { confirm: true, confirm_text: 'DELETE', all: true } },
      { path: '/api/backups/snapshot/delete', body: { confirm: true, confirm_text: 'DELETE', snapshot: OTHER_COPY.name, include_unmanaged: true } },
    ])
  })
})

test('a search with no match in the restore list offers Clear search', async ({ page }) => {
  await mockBackups(page)
  // Enough titles to show the search box; registered last, so it answers before the shared mock.
  await page.route('**/api/backups/snapshot/dramas*', (route) => route.fulfill({ json: {
    name: 'baihe_snapshot-20260928-093000.zip', created_at: '2026-09-28T09:30:00+00:00', kind: 'db-only',
    dramas: Array.from({ length: 9 }, (_, i) => ({ id: i + 1, title: `Title ${i + 1}`, media_type: 'novel', line_count: 1, exists_now: false })),
  } }))
  const block = await openAdmin(page)
  await block.getByRole('button', { name: 'Restore one title…' }).click()
  const list = block.getByRole('list', { name: 'Titles in the copy' })
  await expect(list.getByRole('button')).toHaveCount(9)
  await block.getByLabel('Find a title').fill('nothing like this')
  await expect(block.getByText('No title matches.')).toBeVisible()
  await block.getByRole('button', { name: 'Clear search' }).click()
  await expect(list.getByRole('button')).toHaveCount(9)
})
