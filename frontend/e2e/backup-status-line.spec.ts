import { expect, test } from '@playwright/test'

import { mockBackups } from './backupsMocks'

// Library tools > Backup: one status line says whether automatic backups are on and when the last one ran.

for (const [name, over, text] of [
  ['off', { enabled: false }, 'Automatic backups are off'],
  ['never run', { enabled: true, last_run_at: null }, 'No automatic backup yet'],
  ['ran', { enabled: true, last_run_at: '2026-09-30T14:05:00Z' }, /^Last automatic backup: .*2026/],
] as const) {
  test(`the backup tab status line: ${name}`, async ({ page }) => {
    const state = mockBackups(page)
    Object.assign((await state).settings, over)
    await page.goto('/#/library-tools?tab=backup')
    await expect(page.getByTestId('backup-tab-status')).toHaveText(text)
  })
}
