import { describe, expect, it } from 'vitest'

import type { UsageOverview } from '../../types/diagnostics'
import { hiddenReason, neverOpened } from './usageFormat'

const ctx = { developerMode: false, simple: false, features: undefined }
const data = (pages: string[]): UsageOverview => ({
  since: '2026-12-19', known_pages: ['library', 'benchmark', 'diagnostics', 'comic-edit', 'sources'],
  pages: pages.map((name) => ({ name, last30: 1, total: 1 })),
  jobs_manual: [], jobs_automatic: [], ai: [], settings: [],
})

describe('feature use', () => {
  it('says why a page was out of reach', () => {
    expect(hiddenReason('benchmark', ctx)).toBe('needs Developer Mode')
    expect(hiddenReason('diagnostics', { ...ctx, simple: true })).toBe('Simple view hides it')
    expect(hiddenReason('sources', { ...ctx, features: { sources: false } as never })).toBe('switched off')
    expect(hiddenReason('library', ctx)).toBeNull()
  })

  it('builds never-opened from the server list, including pages with no menu item', () => {
    const rows = neverOpened(data(['library']), { ...ctx, developerMode: true })
    expect(rows.map((r) => r.name)).toEqual(['benchmark', 'diagnostics', 'comic-edit', 'sources'])
    expect(rows.find((r) => r.name === 'comic-edit')?.reason).toBeNull()
  })
})
