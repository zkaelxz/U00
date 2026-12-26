import { clearCheckLines, seedLines } from './compareSelectedHelpers'
import { expect, test } from './fixtures'

// No saved choices: a video title opens in its default Simple view, so the workspace mounts only after the switch.
// Below 1100px wide the Review page scrolls and its toolbar is sticky; from there up it fits the window instead.
test.use({ storageState: { cookies: [], origins: [] }, viewport: { width: 1000, height: 720 } })

test.beforeEach(() => seedLines(40))
test.afterEach(() => clearCheckLines(3))

test('after switching from Guided to All tools, the Review toolbar sticks below the title strip', async ({ page }) => {
  await page.goto('/#/drama/3')
  await page.getByRole('radio', { name: 'All tools', exact: true }).check()
  await page.getByRole('navigation', { name: 'Stages' }).getByRole('link', { name: 'Review' }).click()
  const toolbar = page.locator('.review-toolbar')
  await expect(toolbar).toBeVisible()
  // Measured after scrolling, so a toolbar that stopped sticking fails too.
  await page.mouse.wheel(0, 2000)
  await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(500)
  await expect.poll(() => toolbar.evaluate((el) =>
    el.getBoundingClientRect().top - document.querySelector('.ws-strip')!.getBoundingClientRect().bottom,
  )).toBeGreaterThanOrEqual(-1)
})
