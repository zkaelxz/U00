import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import type { SourceSummary } from '../../types/sources'
import { BrowsePanel } from './BrowsePanel'
import type { SourcesJob } from './useSourcesJob'

const source = (name: string) =>
  ({ name, display_name: name, enabled: true, extension_only: false, supports: { popular: true, latest: true } }) as unknown as SourceSummary
const job = (status: 'idle' | 'running') =>
  ({ status, result: null, error: null, startError: null, clearStartError: () => {}, start: () => {}, cancel: async () => true }) as unknown as SourcesJob<never>

const show = (status: 'idle' | 'running') =>
  renderToStaticMarkup(<BrowsePanel sources={[source('alpha'), source('beta')]} job={job(status)} onSearchIn={() => {}} onOpen={() => {}} />)

describe('BrowsePanel', () => {
  it('lets a site be picked when nothing is loading', () => {
    expect(show('idle')).not.toContain('disabled')
  })

  it('does not let another site be picked while a list loads, since one run serves every site', () => {
    const html = show('running')
    expect((html.match(/class="browse-site"[^>]*disabled/g) ?? []).length).toBe(2)
  })
})
