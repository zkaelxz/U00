import { readdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'

import react from '@vitejs/plugin-react'
import type { Plugin } from 'vite'
import { defineConfig } from 'vitest/config'

import { buildGuideIndexFile, GUIDE_INDEX_FILE } from './src/help/guideIndexFile.ts'

// The React app calls the API at the relative path /api, and the dev and
// preview servers forward that to FastAPI. The browser only ever sees
// one origin, so development needs no CORS and the built app works
// unchanged behind anything that serves it next to the API.
const apiTarget = process.env.BAIHE_API_URL ?? 'http://127.0.0.1:8600'
const proxy = { '/api': { target: apiTarget, changeOrigin: false } }

// The Discover Catalogue tab is a compile-time constant that the minifier removes along with the tab, so only
// a build with the constant on can run its e2e tests: BAIHE_E2E_CATALOGUE=1 (playwright.config.ts) makes one.
const catalogueFile = 'src/pages/discover/discoverFormat.ts'
const catalogueOn = {
  name: 'e2e-catalogue-tab',
  enforce: 'pre' as const,
  transform(code: string, id: string) {
    if (!id.endsWith(catalogueFile)) return null
    const on = code.replace('CATALOGUE_TAB_ENABLED = false', 'CATALOGUE_TAB_ENABLED = true')
    if (on === code) throw new Error(`${catalogueFile} no longer declares CATALOGUE_TAB_ENABLED = false`)
    return on
  },
}

// Help's Ask is answered by the server from the guide, and docs/ is not shipped with the app: the build
// writes the guide's sections beside the app under a fixed name, where the server (and a content pack) finds them.
const guideIndex: Plugin = {
  name: 'guide-index',
  generateBundle() {
    const docs = fileURLToPath(new URL('../docs/', import.meta.url))
    const files = Object.fromEntries(
      readdirSync(docs).filter((n) => /^user-guide[a-z-]*\.md$/.test(n)).map((n) => [n, readFileSync(`${docs}${n}`, 'utf8')]),
    )
    this.emitFile({ type: 'asset', fileName: GUIDE_INDEX_FILE, source: buildGuideIndexFile(files) })
  },
}

export default defineConfig({
  plugins: [react(), guideIndex, ...(process.env.BAIHE_E2E_CATALOGUE === '1' ? [catalogueOn] : [])],
  // Pages load as separate JS chunks, but the CSS stays one file loaded up front: some pages lean on rules
  // another page's stylesheet defines, which would go missing or change order if CSS were split per page.
  build: { cssCodeSplit: false },
  // Loopback only, same default as the API itself. Help bundles the user guide from ../docs, which the dev
  // server refuses to read unless that folder is allowed beside the project's own.
  server: { host: '127.0.0.1', port: 5173, strictPort: true, proxy, fs: { allow: ['.', '../docs'] } },
  preview: { host: '127.0.0.1', port: 4173, strictPort: true, proxy },
  test: { include: ['src/**/*.test.{ts,tsx}'], environment: 'node' },
})
