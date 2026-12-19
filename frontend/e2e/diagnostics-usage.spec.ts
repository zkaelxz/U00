import { expect, test } from '@playwright/test'

import { guardWrites, mockDiagnostics } from './diagnosticsConsolidateMocks'
import { diagTab } from './diagnosticsTabsNav'

// Diagnostics > Feature use: the private counter's read-only pane (GET /api/diagnostics/usage, this PC only).

const USAGE = {
  since: '2026-12-01',
  known_pages: ['library', 'jobs', 'benchmark', 'comic-edit', 'settings'],
  pages: [{ name: 'library', last30: 12, total: 40 }, { name: 'drama:review', last30: 3, total: 9 }],
  jobs_manual: [{ name: 'transcribe', last30: 2, total: 5 }],
  jobs_automatic: [{ name: 'library_auto_backup', last30: 4, total: 4 }],
  ai: [{ name: 'translate', last30: 7, total: 20 }],
  settings: [{ name: 'default_locale', last30: 1, total: 1 }],
}

test('Feature use lists what was opened and what never was, with the reason a page was out of reach', async ({ page }) => {
  const unmocked = await guardWrites(page)
  await mockDiagnostics(page)
  let reads = 0
  await page.route('**/api/diagnostics/usage', (r) => { reads += 1; return r.fulfill({ json: USAGE }) })
  await page.goto('/#/diagnostics')
  expect(reads, 'not read until the pane is shown').toBe(0)
  await diagTab(page, 'Feature use').click()
  await expect(page.getByTestId('usage-since')).toContainText('Counting since 2026-12-01')
  await expect(page.getByTestId('usage-pages')).toContainText('library')
  await expect(page.getByTestId('usage-pages')).toContainText('12 in 30 days · 40 in total')
  await expect(page.getByTestId('usage-jobs-auto')).toContainText('library_auto_backup')
  await expect(page.getByTestId('usage-ai')).toContainText('translate')
  await expect(page.getByTestId('usage-settings')).toContainText('default_locale')
  const never = page.getByTestId('usage-never')
  await expect(never).toContainText('comic edit')
  await expect(never).toContainText('benchmark (needs Developer Mode)')
  await expect(never).not.toContainText('library')
  expect(reads).toBe(1)
  expect(unmocked).toEqual([])
})
