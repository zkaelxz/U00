import { expect, test, type Locator, type Page } from '@playwright/test'
import { flatSection, openBenchTab } from './benchSections'
import { navLink, openMenu } from './settingsNav'
import { enableDeveloperMode } from './sourceHelpers'

// The Benchmark Lab page is behind Developer Mode.
test.beforeEach(async ({ page }) => {
  await enableDeveloperMode(page)
})

// Benchmark Lab (#/benchmark) against the real API on the seeded e2e
// library: import a golden set, add and delete a case, estimate and run the
// fake engine twice (it never calls out and costs nothing:
// output is "[TEST] <source>"), then compare the two runs in the Arena.
// Set BENCH_SHOTS_DIR=<dir> to also save a desktop screenshot.
// Named lab-* on purpose: a run leaves a finished "benchmark_lab" job on the
// shared e2e server (there is no route to clear it), and diagnostics.spec.ts
// expects an empty job list, so these specs must sort after it.

const SHOTS = process.env.BENCH_SHOTS_DIR

async function openMoreOptions(card: Locator) {
  const more = card.locator('details.section', { has: card.page().getByRole('heading', { name: 'More options' }) })
  if (!(await more.evaluate((el) => (el as HTMLDetailsElement).open))) await more.locator('summary').click()
}

// The real estimate can answer before the pending message is ever on screen, so it waits until released.
// Call before the step that asks for it: a fixed delay loses that race on a slow runner.
async function holdEstimates(page: Page) {
  let release = () => {}
  const held = new Promise<void>((resolve) => {
    release = resolve
  })
  await page.route('**/api/benchmark/estimate', async (route) => {
    await held
    await route.fallback()
  })
  return release
}

async function runOnce(page: Page, label: string, promptVersion: string, releaseEstimate: () => void) {
  await openBenchTab(page, 'Run a benchmark')
  const card = page.getByRole('region', { name: 'Run a benchmark' })
  await openMoreOptions(card)
  await card.getByLabel('Run label', { exact: true }).fill(label)
  await card.getByLabel('Prompt version', { exact: true }).fill(promptVersion)
  await expect(card.getByTestId('start-reason')).toHaveText('Working out the cost of this selection…')
  await expect(card.getByRole('button', { name: 'Start run' })).toBeDisabled()
  releaseEstimate()
  await expect(card.getByTestId('bench-estimate')).toContainText('Estimate for 3 cases: $0.00')
  // Announced to a screen reader: the result lands inside a status region that was already on the page.
  await expect(card.getByRole('status').filter({ hasText: 'Estimate for 3 cases' })).toBeVisible()
  await card.getByRole('button', { name: 'Start run' }).click()
  await openBenchTab(page, 'Recent runs')
  const runs = page.getByRole('region', { name: 'Recent runs' })
  await expect(runs.getByRole('row', { name: new RegExp(label) })).toContainText('Done', { timeout: 15_000 })
  await expect(page.getByTestId('bench-finished')).toContainText('Run finished.')
}

test('Benchmark Lab: import a set, run the offline engine twice, compare in the Arena', async ({ page }) => {
  const setName = `e2e-${Date.now()}`

  await page.goto('/#/benchmark')
  await expect(page).toHaveURL(/#\/benchmark$/)
  await expect(page.getByRole('heading', { name: 'Benchmark Lab' })).toBeVisible()
  await openBenchTab(page, 'Golden sets')
  await openMenu(page)
  await expect(navLink(page, 'Benchmark Lab')).toHaveAttribute('aria-current', 'page')

  // Import a golden set from pasted TSV (under Add cases).
  await openBenchTab(page, 'Add cases')
  const importer = flatSection(page, 'Import golden set')
  await importer.getByLabel('Set name', { exact: true }).fill(setName)
  await importer.getByLabel('Format', { exact: true }).selectOption('tsv')
  await importer.getByLabel('Cases', { exact: true }).fill('你好\tHello\n谢谢\tThank you\n再见\tGoodbye')
  await importer.getByRole('button', { name: 'Import' }).click()
  await expect(importer.getByRole('status')).toContainText(`Added 3 cases to “${setName}”`)

  // Add one case by hand to the same set, then delete it (two steps).
  const add = flatSection(page, 'Add one case')
  await add.getByLabel('Label', { exact: true }).fill('Morning')
  await add.getByLabel('Set name', { exact: true }).fill(setName)
  await add.getByLabel('Tier', { exact: true }).selectOption('public')
  await add.getByLabel('Source text', { exact: true }).fill('早上好')
  await add.getByLabel('Reference translation', { exact: true }).fill('Good morning')
  await add.getByRole('button', { name: 'Add case' }).click()
  await expect(add.getByRole('status')).toHaveText(`Added “Morning” to ${setName}.`)
  await openBenchTab(page, 'Golden sets')
  const sets = page.getByRole('region', { name: 'Golden sets' })
  const row = sets.getByRole('row', { name: new RegExp(setName) })
  await expect(row).toContainText('Public')
  await expect(row).toContainText('Translation')
  await expect(row).toContainText('4')

  await sets.getByRole('button', { name: `Show cases in ${setName} (Public)` }).click()
  const cases = sets.getByRole('region', { name: `Cases in ${setName}` })
  await expect(cases.locator('li')).toHaveCount(4)
  await cases.getByRole('button', { name: 'Delete Morning' }).click()
  await cases.getByRole('button', { name: 'Confirm delete Morning' }).click()
  await expect(cases.locator('li')).toHaveCount(3)

  // Run card: pick the set and the free offline engine.
  await openBenchTab(page, 'Run a benchmark')
  const card = page.getByRole('region', { name: 'Run a benchmark' })
  await card.getByLabel('Stage', { exact: true }).selectOption('translation')
  await card.getByLabel('Tier', { exact: true }).selectOption('public')
  await card.getByLabel('Golden set', { exact: true }).selectOption(setName)
  await card.getByLabel('Engine 1', { exact: true }).selectOption('fake')
  await expect(card).toContainText('3 cases selected')

  // Two engines make it an Arena run; the estimate lists each one.
  await card.getByRole('button', { name: 'Add engine' }).click()
  await card.getByLabel('Engine 2', { exact: true }).selectOption('ollama')
  await expect(card.getByTestId('bench-estimate').locator('li')).toHaveCount(2)
  await expect(card.getByRole('button', { name: 'Start arena (2 engines)' })).toBeEnabled()
  // Not started: back to one engine (the estimate no longer matches).
  const releaseFirst = await holdEstimates(page)
  await card.getByRole('button', { name: /^Remove Ollama/ }).click()
  await expect(card.getByTestId('bench-estimate')).toHaveCount(0)

  await runOnce(page, 'e2e A', 'v1', releaseFirst)
  await runOnce(page, 'e2e B', 'v2', await holdEstimates(page))

  // Compare the two runs.
  await openBenchTab(page, 'Recent runs')
  const runs = page.getByRole('region', { name: 'Recent runs' })
  await expect(runs.getByTestId('compare-reason')).toContainText('Tick 2 to 4 runs')
  await runs.getByRole('checkbox', { name: /e2e A$/ }).check()
  await runs.getByRole('checkbox', { name: /e2e B$/ }).check()
  await runs.getByRole('button', { name: 'Compare in Arena (2)' }).click()

  const arena = page.getByRole('region', { name: 'Model Arena' })
  await expect(arena).toContainText('against the reference translation')
  await expect(arena).toContainText('Baseline')
  await expect(arena).toContainText('±0 pts vs first')
  await expect(arena.getByRole('list', { name: 'Cases' }).locator(':scope > li')).toHaveCount(3)
  const first = arena.getByRole('list', { name: 'Cases' }).locator(':scope > li', { hasText: '你好' })
  await expect(first).toContainText('Hello')
  await expect(first.getByLabel('Output of Fake').first()).toContainText('[TEST] 你好')
  await expect(first.getByLabel('Output of Fake').first()).toContainText(/Pass|Fail/)

  // Both runs wrote the same text, so the blind A/B has nothing to ask about.
  await expect(arena.getByTestId('blind-pick')).toContainText('no differing outputs')

  // One run's own results.
  await runs.getByRole('button', { name: /^Results of run/ }).first().click()
  await expect(page.getByRole('region', { name: 'Run results' })).toContainText('[TEST]')

  if (SHOTS) {
    await page.setViewportSize({ width: 1440, height: 900 })
    await runs.getByRole('button', { name: 'Compare in Arena (2)' }).click()
    await expect(page.getByRole('region', { name: 'Model Arena' })).toBeVisible()
    await page.evaluate(() => window.scrollTo(0, 0))
    await page.screenshot({ path: `${SHOTS}/benchmark-desktop.png`, fullPage: true })
  }
})
