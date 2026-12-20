import { expect, test } from '@playwright/test'

import { mockComic } from './comicMocks'
import { mockEditor } from './comicEditorMocks'

// The Comic page's Editor button opens the editor at the page being read.
test('Editor opens the editor at the current page', async ({ page }) => {
  await mockComic(page, { mediaType: 'manhua', lastPage: 3 })
  await page.goto('/#/comic/7')
  await expect(page.getByTestId('comic-page-label')).toHaveText('Page 3 of 8')
  const editor = page.getByRole('link', { name: 'Editor' })
  await expect(editor).toHaveAttribute('href', '#/comic/7/edit?page=3')
})

// A tapped line in the reader opens a sheet whose original can be corrected and translated again.
test('the reader sheet saves a corrected original, then translates the box again', async ({ page }) => {
  const s = await mockEditor(page)
  await page.goto('/#/comic/7')
  await page.getByRole('button', { name: 'Text' }).click()
  // The tap is a touch gesture; a mouse press is captured by the zoom stage, so deliver the click itself.
  await page.getByTestId('comic-zoom-layer').locator('.comic-box').filter({ hasText: 'Nowhere. I was reading. (p1)' }).dispatchEvent('click')
  const sheet = page.getByRole('dialog', { name: 'Page 1 text' })
  await sheet.getByLabel('Original').fill('那你身后站着谁？')
  await sheet.getByRole('button', { name: 'Translate again' }).click()
  await expect(sheet).toBeHidden()
  expect(s.patches).toHaveLength(1)
  expect(s.patches[0].body.changes).toEqual({ source_text: '那你身后站着谁？' })
  expect(s.redos).toEqual([{ expected_rev: 2, mode: 'translate' }])
})
