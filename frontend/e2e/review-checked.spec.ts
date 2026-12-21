import { expect, test, type Page } from '@playwright/test'
import { seedLines } from './compareSelectedHelpers'
import { ctrlS } from './reviewFolds'
import { installHitArea } from './hitArea'
import { pickReviewFilter } from './reviewToolbar'

// Three translated lines on drama 3, written straight into the test server's throwaway library.
test.beforeEach(async ({ page }) => {
  await installHitArea(page)
  seedLines(3)
})

const rows = (page: Page) => page.locator('.review-line:not(.review-skeleton)')

// Make a row active by clicking its line number (not its translation, which edits).
async function activate(page: Page, n: number) {
  const row = rows(page).nth(n)
  await row.locator('.review-idx').click()
  await expect(row).toHaveAttribute('aria-current', 'true')
  return row
}

test('Mark checked badges the line, the Not checked filter drops it, and an edit clears the mark', async ({ page }) => {
  await page.goto('/#/drama/3/review')
  await expect(rows(page)).toHaveCount(3)
  await page.getByRole('radiogroup', { name: 'Show' }).getByRole('radio', { name: /^Not checked/ }).check()
  await expect(rows(page)).toHaveCount(3)
  const row = await activate(page, 0)
  await row.getByRole('button', { name: 'Mark checked' }).click()
  await expect(rows(page)).toHaveCount(2)
  await expect(page.getByRole('radio', { name: 'Not checked 2' })).toBeChecked()
  await page.getByRole('radio', { name: /^All lines/ }).check()
  await expect(rows(page)).toHaveCount(3)
  const first = await activate(page, 0)
  await expect(first.getByTestId('line-checked')).toHaveText('Checked')
  await expect(first.getByRole('button', { name: 'Checked' })).toHaveAttribute('aria-pressed', 'true')
  await first.getByTestId('line-en').click()
  await first.getByLabel('Translation').fill('Hello again')
  await ctrlS(page, first)
  // Ctrl+S keeps the editor open; the saved line comes back unchecked.
  await expect(first.getByRole('button', { name: 'Mark checked' })).toHaveAttribute('aria-pressed', 'false')
  await expect(first.getByTestId('line-checked')).toHaveCount(0)
  await expect(page.getByRole('radio', { name: 'Not checked 3' })).toBeVisible()
})


test('Wrong marks the line and unchecks it, the Marked filter lists it, and pressing it again clears it', async ({ page }) => {
  await page.goto('/#/drama/3/review')
  await expect(rows(page)).toHaveCount(3)
  const row = await activate(page, 0)
  await row.getByRole('button', { name: 'Mark checked' }).click()
  await expect(row.getByTestId('line-checked')).toHaveText('Checked')

  // The marks are under the row's More.
  const menuItem = async (name: string) => {
    await rows(page).first().getByRole('button', { name: /More actions for line/ }).click()
    return page.getByRole('menu', { name: /^Line #/ }).getByRole('menuitem', { name })
  }
  await (await menuItem('Mark wrong')).click()
  await expect(row.getByTestId('line-mark')).toContainText('Wrong')
  await expect(await menuItem('Clear the wrong mark')).toBeVisible()
  await page.keyboard.press('Escape')
  // A marked line is not checked: the mark and the check displace each other.
  await expect(row.getByTestId('line-checked')).toHaveCount(0)

  await pickReviewFilter(page, 'Marked 1')
  await expect(rows(page)).toHaveCount(1)

  await rows(page).first().locator('.review-idx').click()
  await (await menuItem('Clear the wrong mark')).click()
  await expect(rows(page)).toHaveCount(0)
  await expect(page.getByText('No lines marked wrong or mixed.')).toBeVisible()
})
