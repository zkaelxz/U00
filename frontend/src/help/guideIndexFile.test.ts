/// <reference types="node" />
import { readdirSync, readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { describe, expect, it } from 'vitest'

import { guideIndex } from './guide'
import { buildGuideIndexFile } from './guideIndexFile'
import { GUIDE_TAGS } from './guideTags'

interface Entry { id: string; title: string; within: string; pc_only: boolean; features: string[]; text: string }

describe('buildGuideIndexFile', () => {
  it('writes one entry per section opening and per topic, with tags handed down', () => {
    const file = [
      '# User guide: setup', '', 'About the PC.', '',
      '## Install details', '', 'Run the installer.', '', '![A picture](images/x.png)', '',
      '- **Portable mode** keeps data beside the app.', '', '## Empty',
    ].join('\n')
    const { version, entries } = JSON.parse(buildGuideIndexFile({ 'user-guide-setup.md': file })) as { version: number; entries: Entry[] }
    expect(version).toBe(1)
    expect(entries).toEqual([
      { id: 'setup/user-guide-setup', title: 'User guide: setup', within: '', pc_only: true, features: [], text: 'About the PC.' },
      { id: 'setup/install-details', title: 'Install details', within: 'User guide: setup', pc_only: true, features: [], text: 'Run the installer.' },
      { id: 'setup/install-details/portable-mode', title: 'Portable mode', within: 'Install details', pc_only: true, features: [], text: '- **Portable mode** keeps data beside the app.' },
    ])
  })

  // The build reads the files from disk and the app bundles them: both must see the same guide.
  it('gives the server the same ids, PC-only parts and feature parts the app has', () => {
    const docs = fileURLToPath(new URL('../../../docs/', import.meta.url))
    const files = Object.fromEntries(readdirSync(docs).filter((n) => /^user-guide[a-z-]*\.md$/.test(n)).map((n) => [n, readFileSync(`${docs}${n}`, 'utf8')]))
    const { entries } = JSON.parse(buildGuideIndexFile(files)) as { entries: Entry[] }
    const index = guideIndex()
    expect(entries.filter((e) => !index.byId.has(e.id))).toEqual([])
    expect(new Set(entries.map((e) => e.id)).size).toBe(entries.length)
    expect(Object.keys(GUIDE_TAGS).filter((id) => !index.byId.has(id))).toEqual([])
    const byId = new Map(entries.map((e) => [e.id, e]))
    expect(byId.get('setup/portable-mode')?.pc_only).toBe(true)
    expect(byId.get('setup/developer-setup-ports-and-the-windows-service/changing-the-port')?.pc_only).toBe(true)
    expect(byId.get('operations/the-job-queue')?.pc_only).toBe(false)
    expect(byId.get('library/the-sources-page/browse')?.features).toEqual(['sources'])
    expect(byId.get('library/browser-extension')?.features).toEqual(['extension'])
  })
})
