import { expect, test, type Page } from '@playwright/test'

// The card's own fold (not the Sections inside it).
const fold = (page: Page, name: string) => page.getByRole('region', { name, exact: true }).locator(':scope > details')
const isOpen = async (page: Page, name: string) => (await fold(page, name).getAttribute('open')) !== null
const tab = (page: Page, name: string) => page.getByRole('tab', { name, exact: true })

test('seven tabs, the choice survives a reload, and arrow keys move between them', async ({ page }) => {
  await page.goto('/#/settings')
  const tabs = page.getByRole('tab')
  await expect(tabs).toHaveCount(7)
  await expect(tabs).toHaveText([
    'Engines and keys', 'Costs', 'Transcription and jobs', 'Alerts and connections', 'Updates', 'My account and look', 'Advanced',
  ])
  await tabs.first().focus()
  await page.keyboard.press('ArrowRight')
  await expect(tab(page, 'Costs')).toHaveAttribute('aria-selected', 'true')
  await expect(tab(page, 'Costs')).toBeFocused()
  // The sections are a list down the side, so Down moves on too.
  await page.keyboard.press('ArrowDown')
  await expect(tab(page, 'Transcription and jobs')).toHaveAttribute('aria-selected', 'true')
  await page.keyboard.press('End')
  await expect(tab(page, 'Advanced')).toHaveAttribute('aria-selected', 'true')
  await page.reload()
  await expect(tab(page, 'Advanced')).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('region', { name: 'Developer Mode' })).toBeVisible()
})

test('every tab starts with only its first card open', async ({ page }) => {
  await page.goto('/#/settings')
  await tab(page, 'Alerts and connections').click()
  expect(await isOpen(page, 'Notifications')).toBe(true)
  for (const name of ['Jellyfin', 'Browser extension']) expect(await isOpen(page, name)).toBe(false)

  await tab(page, 'Costs').click()
  expect(await isOpen(page, 'Spending')).toBe(true)
  for (const name of ['Spend history', 'Recalculate past costs']) expect(await isOpen(page, name)).toBe(false)

  await tab(page, 'Transcription and jobs').click()
  expect(await isOpen(page, 'Jobs and GPU')).toBe(true)
  expect(await isOpen(page, 'Transcription tuning')).toBe(false)
  // Its parts are folds inside it: hidden while it is closed, and still closed once it opens.
  await fold(page, 'Transcription tuning').locator('> summary').click()
  for (const name of ['Timing and splitting', 'Blocked phrases']) expect(await isOpen(page, name)).toBe(false)

  await tab(page, 'Advanced').click()
  await expect(page.getByRole('region', { name: 'Offline, paths and limits' })).toBeVisible()
  expect(await isOpen(page, 'Developer Mode')).toBe(false)
  expect(await isOpen(page, 'Web search')).toBe(false)
  await expect(page.getByRole('region', { name: 'Automatic backups' })).toHaveCount(0)
  // A closed card still tells the current value.
  await expect(fold(page, 'Developer Mode').locator('> summary .section-summary')).toBeVisible()
})

test('a card remembers whether it is open after a reload, and shows its value while closed', async ({ page }) => {
  await page.goto('/#/settings')
  await tab(page, 'Alerts and connections').click()
  await expect(fold(page, 'Notifications')).toHaveAttribute('open', '')
  await fold(page, 'Notifications').locator('> summary').click()
  await expect(fold(page, 'Notifications').locator('> summary .section-summary')).toHaveText(/^(On|Off)(: .+)?$/)
  await fold(page, 'Jellyfin').locator('> summary').click()
  // The fold choice is saved from the details 'toggle' event, which fires after the click returns; reloading first loses it.
  await page.waitForFunction(() => Object.keys(window.localStorage).filter((k) => k.startsWith('baihe.section.settings.card.')).length >= 2)
  await page.reload()
  await tab(page, 'Alerts and connections').click()
  expect(await isOpen(page, 'Notifications')).toBe(false)
  expect(await isOpen(page, 'Jellyfin')).toBe(true)
})

test('Expand all and Collapse all act on the tab on screen only', async ({ page }) => {
  await page.goto('/#/settings')
  await tab(page, 'Advanced').click()
  await page.getByRole('button', { name: 'Expand all' }).click()
  await expect(fold(page, 'Developer Mode')).toHaveAttribute('open', '')
  // One button: once every card is open it offers Collapse all instead.
  await expect(page.getByRole('button', { name: 'Expand all' })).toHaveCount(0)
  await page.getByRole('button', { name: 'Collapse all' }).click()
  await expect(fold(page, 'Developer Mode')).not.toHaveAttribute('open', '')
  await expect(page.getByRole('button', { name: 'Collapse all' })).toHaveCount(0)
  await tab(page, 'Costs').click()
  expect(await isOpen(page, 'Spending')).toBe(true)
  await page.reload()
  await tab(page, 'Advanced').click()
  expect(await isOpen(page, 'Developer Mode')).toBe(false)
})

test('searching "ollama url" switches to Engines and keys, opens Server addresses, and Escape clears', async ({ page }) => {
  await page.goto('/#/settings')
  await tab(page, 'Engines and keys').waitFor()
  const search = page.getByRole('searchbox', { name: 'Search settings' })
  await search.fill('ollama url')
  await expect(page.getByRole('tab', { name: /^Engines and keys\s*\d/ })).toHaveAttribute('aria-selected', 'true')
  const addresses = page.getByRole('region', { name: 'Server addresses', exact: true })
  await expect(fold(page, 'Server addresses')).toHaveAttribute('open', '')
  await expect(addresses.getByLabel('Ollama URL', { exact: true })).toBeVisible()
  await expect(page.getByRole('region', { name: 'Translation style' })).toBeHidden()
  await expect(page.getByRole('status').filter({ hasText: /results?$/ })).toHaveText(/^\d+ results?$/)

  await search.press('Escape')
  await expect(search).toHaveValue('')
  await expect(page.getByRole('tab', { name: /^Engines and keys\s*\d/ })).toHaveCount(0)
})

test('a search hit on a card the person closed opens it again, on its own tab', async ({ page }) => {
  await page.goto('/#/settings')
  await tab(page, 'Alerts and connections').click()
  await fold(page, 'Notifications').locator('> summary').click()
  expect(await isOpen(page, 'Notifications')).toBe(false)
  await tab(page, 'Engines and keys').click()
  await page.getByRole('searchbox', { name: 'Search settings' }).fill('notify me')
  // While searching, a tab's name carries its hit count.
  await expect(page.getByRole('tab', { name: /^Alerts and connections/ })).toHaveAttribute('aria-selected', 'true')
  await expect(fold(page, 'Notifications')).toHaveAttribute('open', '')
  await expect(page.getByRole('switch', { name: /Pop-up on this PC when a job finishes/ })).toBeVisible()
})

test('a search holds its hits open only while it lasts: typing through other words leaves nothing opened', async ({ page }) => {
  await page.goto('/#/settings')
  await tab(page, 'Alerts and connections').click()
  await fold(page, 'Notifications').locator('> summary').click()
  expect(await isOpen(page, 'Notifications')).toBe(false)
  const search = page.getByRole('searchbox', { name: 'Search settings' })
  await search.pressSequentially('notify me')
  await expect(fold(page, 'Notifications')).toHaveAttribute('open', '')
  await search.press('Escape')
  await expect(search).toHaveValue('')
  await expect(fold(page, 'Notifications')).not.toHaveAttribute('open', '')
})

test('a search for a Transcription tuning part opens that card at the part, and leaves its other parts out', async ({ page }) => {
  await page.goto('/#/settings')
  await tab(page, 'Engines and keys').waitFor()
  await page.getByRole('searchbox', { name: 'Search settings' }).fill('blocked phrases')
  await expect(page.getByRole('tab', { name: /^Transcription and jobs/ })).toHaveAttribute('aria-selected', 'true')
  await expect(fold(page, 'Transcription tuning')).toHaveAttribute('open', '')
  await expect(fold(page, 'Blocked phrases')).toHaveAttribute('open', '')
  await expect(page.getByRole('region', { name: 'Timing and splitting', exact: true })).toBeHidden()
  await expect(page.getByRole('region', { name: 'Jobs and GPU', exact: true })).toBeHidden()
})

test('a search for the moved Quick read cache and Weekly log copy links to their pages', async ({ page }) => {
  await page.goto('/#/settings')
  const search = page.getByRole('searchbox', { name: 'Search settings' })
  const others = page.getByRole('navigation', { name: 'On other pages' })
  await search.fill('weekly log copy')
  await expect(others.getByRole('link', { name: 'Diagnostics: Weekly log copy' })).toBeVisible()
  await search.fill('quick read cache')
  await others.getByRole('link', { name: 'Jobs: Quick read cache' }).click()
  await expect(page).toHaveURL(/#\/jobs\?view=quick$/)
  await expect(page.getByRole('heading', { name: 'Quick read cache' })).toBeVisible()
})

test('a search with no hits says so', async ({ page }) => {
  await page.goto('/#/settings')
  await page.getByRole('searchbox', { name: 'Search settings' }).fill('zzzz')
  await expect(page.getByText('No settings match')).toBeVisible()
})

test('a search for setup kept on Diagnostics links there', async ({ page }) => {
  await page.goto('/#/settings')
  await page.getByRole('searchbox', { name: 'Search settings' }).fill('loaded models')
  const others = page.getByRole('navigation', { name: 'On other pages' })
  await others.getByRole('link', { name: 'Diagnostics: Loaded models' }).click()
  await expect(page).toHaveURL(/#\/diagnostics\?card=loaded-models$/)
  await expect(page.getByRole('tab', { name: 'In memory' })).toHaveAttribute('aria-selected', 'true')
})

test('a search for who can sign in links to People and access', async ({ page }) => {
  await page.goto('/#/settings')
  await page.getByRole('searchbox', { name: 'Search settings' }).fill('audit log')
  await page.getByRole('navigation', { name: 'On other pages' }).getByRole('link', { name: 'People and access: Activity log' }).click()
  await expect(page).toHaveURL(/#\/admin\?card=activity$/)
  await expect(page.getByRole('heading', { name: 'People and access', level: 1 })).toBeVisible()
  // The link shows the pane it names, which a plain visit does not.
  await expect(page.getByRole('tab', { name: 'Activity log' })).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('heading', { name: 'Activity log', level: 2 })).toBeVisible()
})

test('deep links land on the Advanced tab with the card open', async ({ page }) => {
  await page.goto('/#/settings?section=developer-mode')
  await expect(tab(page, 'Advanced')).toHaveAttribute('aria-selected', 'true')
  await expect(fold(page, 'Developer Mode')).toHaveAttribute('open', '')
  await expect(page.getByRole('region', { name: 'Developer Mode' })).toBeInViewport()
  // Arriving moves focus to the card and marks it for a moment.
  await expect(page.locator('#settings-card-developer-mode')).toBeFocused()
  await expect(page.locator('#settings-card-developer-mode')).toHaveClass(/settings-card-arrived/)
  await page.goto('/#/settings?section=uploads')
  await expect(page.locator('details.section:has(> summary > .section-title:text-is("Uploads"))')).toHaveAttribute('open', '')
})

test('Settings has no Ports card; Diagnostics owns the ports', async ({ page }) => {
  await page.goto('/#/settings')
  await tab(page, 'Advanced').click()
  await page.getByRole('button', { name: 'Expand all' }).click()
  await expect(page.getByRole('region', { name: 'Ports' })).toHaveCount(0)
  await expect(page.getByRole('link', { name: 'Open Ports on Diagnostics' })).toHaveCount(0)
  await page.goto('/#/diagnostics?card=ports')
  await expect(page.getByRole('tab', { name: 'Resources and ports' })).toHaveAttribute('aria-selected', 'true')
  await expect(page.locator('.diag-panel:not([hidden]) .section-title', { hasText: /^Ports/ })).toBeVisible()
})

test('Advanced lists the keys-file settings as set or not set, never a value', async ({ page }) => {
  await page.goto('/#/settings')
  await tab(page, 'Advanced').click()
  const card = page.getByRole('region', { name: 'Keys file and environment', exact: true })
  await expect(card).toBeVisible()
  await fold(page, 'Keys file and environment').locator('> summary').click()
  await expect(card.getByText('BAIHE_PUBLIC_URL')).toBeVisible()
  await expect(card.getByText('Not set').first()).toBeVisible()
})

for (const style of ['frost', 'soft'] as const) {
  test(`with Larger text, a ${style} window just wider than a phone keeps Settings readable beside the docked menu`, async ({ page }) => {
    await page.addInitScript((chosen) => {
      localStorage.setItem('baihe.navDock', 'docked')
      localStorage.setItem('baihe.textSize', 'larger')
      localStorage.setItem('baihe.style', chosen)
    }, style)
    await page.goto('/#/settings')
    const section = page.getByRole('tabpanel', { name: 'Engines and keys' })
    await expect(section).toBeVisible()
    for (const width of [660, 680, 700, 880]) {
      await page.setViewportSize({ width, height: 720 })
      await expect.poll(() => section.evaluate((el) => el.clientWidth), { message: `${width}px` }).toBeGreaterThan(300)
      expect(await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth), `${width}px`).toBeLessThanOrEqual(0)
    }
  })
}
