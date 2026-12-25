import { expect, type Page } from '@playwright/test'

import { hideAddFromSettings } from './customizeMenu'

const LABEL = 'Search pages, settings, titles and help'
export const searchButton = (page: Page) => page.getByRole('button', { name: LABEL, exact: true })
export const palette = (page: Page) => page.getByRole('dialog', { name: LABEL })
export const paletteInput = (page: Page) => palette(page).getByRole('combobox')

// Typing, Enter and the hidden-item rule, shared by the desktop and phone specs; `open` is how each project opens the palette.
export async function expectFilterAndEnter(page: Page, open: () => Promise<void>) {
  await page.goto('/#/translate')
  await open()
  await expect(palette(page).getByRole('option', { name: /^Add ?Page/ })).toBeVisible()
  await paletteInput(page).fill('JOB')
  // Settings cards that mention jobs are listed too; the page itself is still the one page hit and ranks first.
  await expect(palette(page).getByRole('option', { name: /Page$/ })).toHaveCount(1)
  await expect(palette(page).getByRole('option').first()).toHaveText(/^Jobs/)
  await expect(paletteInput(page)).toHaveAttribute('aria-activedescendant', /.+/)
  await paletteInput(page).press('Enter')
  await expect(page).toHaveURL(/#\/jobs$/)
  await expect(palette(page)).toBeHidden()
}

export async function expectNoMatches(page: Page, open: () => Promise<void>) {
  await page.goto('/#/translate')
  await open()
  await paletteInput(page).fill('zzzzqq')
  await expect(palette(page).getByRole('status')).toContainText('No matches')
  await expect(palette(page).getByRole('option')).toHaveCount(1)
  await expect(palette(page).getByRole('option')).toHaveText(/^Search the guide for “zzzzqq”/)
}

export async function expectHiddenItemNotListed(page: Page, open: () => Promise<void>) {
  await hideAddFromSettings(page)
  await page.goto('/#/translate')
  await open()
  await expect(palette(page).getByRole('option', { name: /^Library Page/ })).toBeVisible()
  await expect(palette(page).getByRole('option', { name: /^Settings Page/ })).toBeVisible()
  await expect(palette(page).getByRole('option', { name: /^Add ?Page/ })).toHaveCount(0)
  // A word only the Add page's keywords carry.
  await paletteInput(page).fill('srt')
  // The guide still answers a question about it; the hidden page itself is not offered.
  await expect(palette(page).getByRole('option', { name: /Guide$/ }).first()).toBeVisible()
  await expect(palette(page).getByRole('option', { name: /(Page|Settings)$/ })).toHaveCount(0)
  // Hiding is tidiness only: the address still opens.
  await page.keyboard.press('Escape')
  await page.goto('/#/make-subtitles')
  await expect(page.getByRole('heading', { level: 1, name: 'Add', exact: true })).toBeVisible()
}
