import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test } from '../fixtures'
import { clearLines, seedLines } from '../resegmentLlmMocks'
import { withExportLines } from '../stageLineMocks'

// Takes the user guide's pictures from the seeded throwaway library (made-up titles, no real data).
// Run: npm run docs:shots   (writes docs/images/*.png; commit only the ones the guide uses).
const OUT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../../../docs/images')

const SHOTS: { name: string; hash: string; ready: string }[] = [
  { name: 'library', hash: '#/', ready: 'Library' },
  { name: 'find-and-add', hash: '#/make-subtitles', ready: 'Find & Add' },
  { name: 'title-transcribe', hash: '#/drama/3/source?tab=transcribe', ready: '' },
  { name: 'title-translate', hash: '#/drama/3/translate', ready: '' },
  { name: 'title-review', hash: '#/drama/3/review', ready: '' },
  { name: 'title-export', hash: '#/drama/3/export', ready: '' },
  { name: 'jobs', hash: '#/jobs', ready: 'Jobs' },
  { name: 'settings', hash: '#/settings', ready: 'Settings' },
  { name: 'diagnostics', hash: '#/diagnostics', ready: 'Diagnostics' },
  { name: 'browse', hash: '#/sources', ready: 'Browse' },
  { name: 'library-tools', hash: '#/library-tools', ready: 'Library tools' },
]

test.beforeAll(() => seedLines())
test.afterAll(() => clearLines())

for (const shot of SHOTS) {
  test(`guide picture: ${shot.name}`, async ({ page }) => {
    if (shot.name === 'title-export') await withExportLines(page)
    await page.goto(`/${shot.hash}`)
    if (shot.ready) await expect(page.getByRole('heading', { level: 1, name: shot.ready })).toBeVisible()
    await page.waitForLoadState('networkidle')
    // A picture is public once committed: refuse a page that shows an address, a path or a home folder.
    const text = await page.locator('body').innerText()
    expect(text).not.toMatch(/\b\d{1,3}(\.\d{1,3}){3}\b|[A-Za-z]:\\|\/home\/|\/Users\//)
    await page.screenshot({ path: path.join(OUT, `${shot.name}.png`) })
  })
}
