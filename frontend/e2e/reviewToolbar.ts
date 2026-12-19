import { expect, type Locator, type Page } from '@playwright/test'

// Review's sticky row keeps the four most used filters as chips; the rest, the tools and the player's extras sit
// behind More filters ▾ and More ▾ (sheets on a phone), and the waveform starts closed on a short window. These
// open the right one before a test presses what is inside.

const isPhone = (page: Page) => (page.viewportSize()?.width ?? 1280) <= 640

// More ▾'s contents: the menu on a desktop, the sheet on a phone.
export async function openReviewMore(page: Page): Promise<Locator> {
  if (isPhone(page)) {
    const sheet = page.getByRole('dialog', { name: 'More' })
    if (!(await sheet.isVisible())) await page.locator('.review-toolbar').getByRole('button', { name: 'More', exact: true }).click()
    await expect(sheet).toBeVisible()
    return sheet
  }
  const menu = page.locator('.review-toolbar details.row-menu:has(> summary[aria-label="More"])')
  if (!(await menu.evaluate((d) => (d as HTMLDetailsElement).open))) await menu.locator('> summary').click()
  const body = menu.locator('> .row-menu-body')
  await expect(body).toBeVisible()
  return body
}

// Where the filters that are not chips are: More filters ▾ on a desktop, the Show sheet on a phone.
export async function openReviewFilters(page: Page): Promise<Locator> {
  if (isPhone(page)) {
    const sheet = page.getByRole('dialog', { name: 'Show' })
    if (!(await sheet.isVisible())) await page.locator('.review-filter-button').click()
    await expect(sheet).toBeVisible()
    return sheet
  }
  const menu = page.locator('.review-toolbar details.review-filter-menu')
  if (!(await menu.evaluate((d) => (d as HTMLDetailsElement).open))) await menu.locator('> summary').click()
  const body = menu.locator('> .row-menu-body')
  await expect(body).toBeVisible()
  return body
}

// Picks a filter by its radio's name ("Flagged 3", /^Marked/): the chip when it shows one, else the menu or sheet.
export async function pickReviewFilter(page: Page, name: string | RegExp) {
  const chip = page.locator('.review-chips').getByRole('radio', { name })
  if (!isPhone(page) && (await chip.count())) {
    await chip.check({ force: true })
    return
  }
  // Picked, the filter moves out of the menu into the chips (or the sheet closes), so this clicks rather than checks.
  const scope = await openReviewFilters(page)
  const radio = scope.getByRole('radio', { name })
  // A filter that is already picked changes nothing when pressed, so its sheet would stay open.
  if (isPhone(page) && (await radio.isChecked())) {
    await scope.getByRole('button', { name: 'Close' }).click()
    return
  }
  await radio.click({ force: true })
  if (!isPhone(page)) await expect(page.locator('.review-chips').getByRole('radio', { name })).toBeChecked()
}

// The "Check source N" button that opens the list of lines whose source looks off.
export async function sourceCheckButton(page: Page): Promise<Locator> {
  return (await openReviewFilters(page)).locator('.review-suspect-item')
}

// Opens the waveform where it starts closed (a short window, a phone).
export async function openWaveform(page: Page) {
  if (await page.getByRole('group', { name: 'Waveform' }).isVisible()) return
  if (isPhone(page)) {
    const sheet = await openReviewMore(page)
    await sheet.getByRole('button', { name: 'Waveform' }).click()
    await expect(sheet).toBeHidden()
  } else {
    await page.getByRole('button', { name: 'Waveform', exact: true }).click()
  }
  await expect(page.getByRole('group', { name: 'Waveform' })).toBeVisible()
}

// An item behind the waveform's ⋯ (Centre on line, Find shot changes, Split at word).
export async function waveformTool(page: Page, name: string | RegExp): Promise<Locator> {
  const menu = page.locator('.review-wave-tools details.row-menu')
  if (!(await menu.evaluate((d) => (d as HTMLDetailsElement).open))) await menu.locator('> summary').click()
  return menu.getByRole('button', { name })
}

// Sets Jump to's kind (radio names such as "Gap, 1", /^Flagged/) and returns where its arrows are: the Jump to group on a
// desktop, the More sheet on a phone.
export async function jumpToKind(page: Page, name: string | RegExp): Promise<Locator> {
  const scope = isPhone(page) ? await openReviewMore(page) : page.getByRole('group', { name: 'Jump to' })
  await scope.getByRole('radiogroup', { name: 'What to jump to' }).getByRole('radio', { name }).check({ force: true })
  return scope
}
