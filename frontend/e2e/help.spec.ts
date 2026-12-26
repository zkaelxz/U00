import { expect, test } from './fixtures'
import { palette, paletteInput } from './paletteHelpers'

// In-app Help at the desktop viewport, against the seeded API (auth off, at the PC): Ctrl+K finds the
// guide, the Help page shows the section, and its button opens the screen the section is about.

test('Ctrl+K answers a question from the guide, and the section opens its screen', async ({ page }) => {
  await page.goto('/#/translate')
  await expect(page.locator('.header-end .jobs-menu-btn')).toBeVisible()
  await page.keyboard.press('Control+k')
  await paletteInput(page).fill('how do I use the job queue')
  const hit = palette(page).getByRole('option', { name: /^The job queue\s*Guide$/ })
  await expect(hit).toBeVisible()
  await hit.click()

  await expect(page).toHaveURL(/#\/help\?s=operations\/the-job-queue$/)
  await expect(page.getByRole('heading', { level: 1, name: 'The job queue' })).toBeVisible()
  await expect(page).toHaveTitle('The job queue · Baihe Studio')
  // Guide text is drawn as elements, never as markup: bold labels are <strong>, and no picture is shipped.
  await expect(page.locator('.help-text strong').first()).toBeVisible()
  await expect(page.locator('.help-text img')).toHaveCount(0)

  await page.getByRole('link', { name: 'Open Jobs' }).click()
  await expect(page).toHaveURL(/#\/jobs$/)
  await expect(page.getByRole('heading', { level: 1, name: 'Jobs' })).toBeVisible()
})

test('Help lists the guide, searches it, and a stage section asks for a title first', async ({ page }) => {
  await page.goto('/#/help')
  await expect(page.getByRole('heading', { level: 1, name: 'Help' })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Contents' }).getByRole('link', { name: 'Start here' })).toBeVisible()

  const results = page.getByRole('region', { name: 'Search results' })
  // The Export step never says "file", so it is listed for the words it does have.
  await page.getByRole('searchbox', { name: 'Search the guide' }).fill('export srt file')
  await expect(results.getByRole('link', { name: 'Export', exact: true })).toBeVisible()
  await expect(results.getByText('First 30 matches', { exact: true })).toBeVisible()
  await page.getByRole('searchbox', { name: 'Search the guide' }).fill('where is the review queue')
  await results.getByRole('link', { name: 'Review queue', exact: true }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Review queue' })).toBeVisible()
  await expect(page.getByText('Open a title first')).toBeVisible()
  await expect(page.getByRole('link', { name: /^Open Review/ })).toHaveCount(0)

  // From a title's page the palette carries the title along, so the same section leads back to its Review.
  await page.goto('/#/drama/3/translate')
  await expect(page.locator('.header-end .jobs-menu-btn')).toBeVisible()
  await page.keyboard.press('Control+k')
  await paletteInput(page).fill('review queue')
  await palette(page).getByRole('option', { name: /^Review queue\s*Guide$/ }).click()
  await page.getByRole('link', { name: 'Open Review in your title' }).click()
  await expect(page).toHaveURL(/#\/drama\/3\/review$/)
})

test('the You menu and the Settings ? open Help in the app', async ({ page }) => {
  await page.goto('/#/settings')
  const help = page.getByRole('link', { name: 'Help: user guide' })
  await expect(help).not.toHaveAttribute('target', '_blank')
  await help.click()
  await expect(page).toHaveURL(/#\/help$/)

  await page.goto('/#/translate')
  await page.locator('details.you-menu > summary').click()
  await page.locator('.you-menu-panel').getByRole('link', { name: 'Help', exact: true }).click()
  await expect(page).toHaveURL(/#\/help$/)
  await expect(page.locator('details.you-menu')).not.toHaveAttribute('open', '')
})

test('someone away from the PC gets no PC-only section and no button to a PC-only screen', async ({ page }) => {
  await page.route((u) => u.pathname === '/api/meta', async (route) => {
    const response = await route.fetch()
    await route.fulfill({ response, json: { ...(await response.json()), local: false } })
  })
  await page.goto('/#/help')
  const contents = page.getByRole('region', { name: 'Contents' })
  await expect(contents.getByRole('link', { name: 'Start here' })).toBeVisible()
  await expect(contents.getByRole('link', { name: 'Install details' })).toHaveCount(0)

  await page.goto('/#/help?s=setup/portable-mode')
  await expect(page.getByText('This part of the guide is about the main PC')).toBeVisible()

  await page.goto('/#/help?s=library/library/backup-and-restore')
  await expect(page.locator('.help-topic.is-target')).toContainText('Backup and restore')
  await expect(page.locator('.help-topic.is-target').getByText('Only at the PC')).toBeVisible()
  await expect(page.getByRole('link', { name: 'Open Backups' })).toHaveCount(0)
})

test('Ask shows the answer as plain text with buttons for the parts it cites, and says when the guide has nothing', async ({ page }) => {
  const asked: unknown[] = []
  let reply: { status: number; json: unknown } = {
    status: 200,
    json: { answer: 'Open <b>Jobs</b>, then press Cancel.\nSee https://example.com/x', section_ids: ['operations/the-job-queue', 'setup/no-such-part'], covered: true },
  }
  await page.route('**/api/help/ask', async (route) => {
    asked.push(route.request().postDataJSON())
    await route.fulfill(reply)
  })
  await page.goto('/#/help')
  await page.getByRole('searchbox', { name: 'Search the guide' }).fill('how do I cancel a job')
  const results = page.getByRole('region', { name: 'Search results' })
  await results.getByRole('button', { name: 'Ask AI' }).click()
  // The engine's words are text: markup and addresses in them are shown, not followed.
  await expect(results.locator('.help-answer')).toHaveText('Open <b>Jobs</b>, then press Cancel.\nSee https://example.com/x')
  await expect(results.locator('.help-answer b, .help-answer a')).toHaveCount(0)
  // Only the question leaves the page; an id the guide does not have gets no link.
  expect(asked).toEqual([{ question: 'how do I cancel a job', chat_history: [] }])
  await expect(results.locator('.help-ask').getByRole('link', { name: 'The job queue' })).toBeVisible()
  await expect(results.locator('.help-ask li')).toHaveCount(1)
  await expect(results.locator('.help-ask').getByRole('link', { name: 'Open Jobs' })).toHaveAttribute('href', '#/jobs')

  reply = { status: 200, json: { answer: 'No.', section_ids: [], covered: false } }
  await results.getByRole('button', { name: 'Ask AI' }).click()
  await expect(results.getByText('Not in the guide.')).toBeVisible()
  await expect(results.locator('.help-answer')).toHaveCount(0)

  reply = { status: 403, json: { error: { code: 'forbidden', message: 'Not allowed.' } } }
  await results.getByRole('button', { name: 'Ask AI' }).click()
  await expect(results.getByText(/AI help is not available right now/)).toBeVisible()
  await expect(results.getByRole('link', { name: 'The job queue', exact: true }).first()).toBeVisible()
})

test.describe('on a touch screen', () => {
  test.use({ viewport: { width: 390, height: 844 }, hasTouch: true, isMobile: true })

  test('the contents links are 44px targets', async ({ page }) => {
    await page.goto('/#/help')
    await expect(page.locator('.help-list a').first()).toBeVisible()
    for (const a of (await page.locator('.help-list a').all()).slice(0, 6)) {
      expect((await a.boundingBox())!.height).toBeGreaterThanOrEqual(44)
    }
  })
})
