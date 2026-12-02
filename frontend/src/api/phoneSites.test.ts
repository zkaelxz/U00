import { describe, expect, it } from 'vitest'

import { setupSummary } from './phoneSites'

describe('setupSummary', () => {
  it('names extension sites only when the file carried some', () => {
    expect(setupSummary({ sites_added: 1, sites_skipped: 0, hosts_added: 2, extension_sites_added: 0 }))
      .toBe('Added 1 phone site (skipped 0 already saved), 2 allowed sites.')
    expect(setupSummary({ sites_added: 0, sites_skipped: 1, hosts_added: 0, extension_sites_added: 8 }))
      .toBe('Added 0 phone sites (skipped 1 already saved), 0 allowed sites and 8 extension sites.')
    expect(setupSummary({ sites_added: 0, sites_skipped: 0, hosts_added: 1, extension_sites_added: 1 }))
      .toContain('and 1 extension site.')
  })
})
