import { expect, type Page } from '@playwright/test'

import { pickTab } from './tabPicker'

export type BenchPane = 'Golden sets' | 'Add cases' | 'Run a benchmark' | 'Settings sweep' | 'Translation sweep' | 'Model re-evaluation' | 'Recent runs'

// The Benchmark Lab sections are listed down the left (one scrolling row on a phone); specs that work inside one open it first.
export async function openBenchTab(page: Page, title: BenchPane): Promise<void> {
  // The Golden sets section is the tab named Sets, under a Golden sets heading; Recent runs is listed as Runs and averages.
  const tab = title === 'Golden sets' ? 'Sets' : title === 'Recent runs' ? 'Runs and averages' : title
  await pickTab(page, tab, 'Benchmark Lab')
  await expect(page.getByRole('tab', { name: tab, exact: true })).toHaveAttribute('aria-selected', 'true')
  await expect(page.getByRole('tabpanel')).toBeVisible()
}

// A section inside a pane (flat or a fold), found by its heading.
export const flatSection = (page: Page, heading: string) =>
  page.locator('.section').filter({ has: page.getByRole('heading', { name: heading, exact: true }) })
