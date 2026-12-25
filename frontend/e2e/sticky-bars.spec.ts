import { expect, test } from './fixtures'

test('with reduced motion the sticky header keeps its backing', async ({ page }) => {
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await page.goto('/#/settings')
  await expect(page.locator('.app-header')).toBeVisible()
  const opacity = await page.locator('.app-header').evaluate((el) => getComputedStyle(el, '::before').opacity)
  expect(opacity).toBe('1')
})

test('no Tab stop sits fully under the sticky header or the bottom bar on a narrow window', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 600 })
  await page.goto('/#/settings')
  await expect(page.locator('.settings-page')).toBeVisible()
  const covered = async () => page.evaluate(() => {
    const el = document.activeElement
    if (!el || el === document.body || el.closest('.skip-link, .app-header, .phone-bar, .app-rail')) return null
    const box = el.getBoundingClientRect()
    if (!box.height) return null
    const top = document.querySelector('.app-header')?.getBoundingClientRect().bottom ?? 0
    const bottom = document.querySelector('.phone-bar')?.getBoundingClientRect().top ?? window.innerHeight
    return box.bottom <= top + 1 || box.top >= bottom - 1 ? el.outerHTML.slice(0, 120) : null
  })
  const hidden: string[] = []
  // Down the page and back: the header covers on the way up, the bar on the way down.
  for (const key of ['Tab', 'Shift+Tab']) {
    for (let i = 0; i < 40; i++) {
      await page.keyboard.press(key)
      const found = await covered()
      if (found) hidden.push(found)
    }
  }
  expect(hidden).toEqual([])
})

test('a ?card= link lands with the card below the header', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 600 })
  await page.goto('/#/settings?card=display')
  const card = page.locator('.settings-card-arrived')
  await expect(card).toBeVisible()
  await expect.poll(async () => {
    const header = await page.locator('.app-header').boundingBox()
    const box = await card.boundingBox()
    return box && header ? box.y - (header.y + header.height) : -1
  }).toBeGreaterThanOrEqual(0)
})
