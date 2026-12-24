import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'

import { EmptyState } from './EmptyState'

describe('EmptyState', () => {
  it('shows the sentence and its one action', () => {
    const html = renderToStaticMarkup(<EmptyState variant="first-run" testId="x-empty" action={<a href="#/library">Go to Library</a>}>Nothing yet.</EmptyState>)
    expect(html).toContain('data-testid="x-empty"')
    expect(html).toContain('Nothing yet.')
    expect(html).toContain('<a href="#/library">Go to Library</a>')
    expect(html).not.toContain('Clear filters')
  })

  it('offers Clear filters when a filter is what hides everything', () => {
    expect(renderToStaticMarkup(<EmptyState variant="filtered" onClear={() => {}}>No match.</EmptyState>)).toContain('>Clear filters</button>')
  })

  it('announces a blocked page', () => {
    expect(renderToStaticMarkup(<EmptyState variant="blocked">Not for you.</EmptyState>)).toContain('role="status"')
  })
})
