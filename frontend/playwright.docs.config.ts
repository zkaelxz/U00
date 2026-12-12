import { defineConfig } from '@playwright/test'

import base from './playwright.config'

// Opt-in config that only runs e2e/docs/*.docs.ts, so CI's e2e job never takes screenshots for the user guide.
export default defineConfig({
  ...base,
  testDir: './e2e/docs',
  testMatch: /.*\.docs\.ts/,
  retries: 0,
  reporter: 'list',
  projects: [
    { name: 'docs-desktop', use: { ...base.projects?.[0]?.use, viewport: { width: 1280, height: 800 } } },
  ],
})
