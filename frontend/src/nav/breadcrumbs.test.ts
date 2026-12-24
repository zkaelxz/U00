import { describe, expect, it } from 'vitest'
import { parseRoute } from '../router'
import { hasCrumbTrail, routeCrumbs } from './breadcrumbs'

const crumbs = (hash: string, opts = {}) => routeCrumbs(parseRoute(hash), opts)

describe('routeCrumbs', () => {
  it('names the reader and the comic page after the title', () => {
    expect(crumbs('#/read/4', { title: 'A' }).map((c) => c.label)).toEqual(['Library', 'A', 'Reader'])
    expect(crumbs('#/comic/4', { title: 'A' }).map((c) => c.label)).toEqual(['Library', 'A', 'Comic'])
  })

  it('names the Watch page by how the title is taken in, under the title', () => {
    expect(crumbs('#/watch/4', { title: 'A' })).toEqual([
      { label: 'Library', href: '#/library' }, { label: 'A', href: '#/drama/4' }, { label: 'Watch' },
    ])
    expect(crumbs('#/watch/4', { title: 'A', verb: 'Listen' }).map((c) => c.label)).toEqual(['Library', 'A', 'Listen'])
  })

  it('covers nested pages from the registry labels', () => {
    expect(crumbs('#/library-tools')).toEqual([{ label: 'Library', href: '#/library' }, { label: 'Library tools' }])
    expect(crumbs('#/sources/manage?tab=network')).toEqual([])
    expect(crumbs('#/settings?section=developer-mode')).toEqual([{ label: 'Settings', href: '#/settings' }, { label: 'Developer mode' }])
    expect(crumbs('#/benchmark')).toEqual([{ label: 'Diagnostics', href: '#/diagnostics' }, { label: 'Benchmark Lab' }])
  })

  it('covers the comic editor and a chapter read from Online', () => {
    expect(crumbs('#/comic/4/edit?page=2', { title: 'A' })).toEqual([
      { label: 'Library', href: '#/library' }, { label: 'A', href: '#/drama/4' },
      { label: 'Comic', href: '#/comic/4?page=2' }, { label: 'Editor' },
    ])
    expect(routeCrumbs({ name: 'source-read', source: 's', series: '1', chapter: '2', page: null }, { title: 'Ch 2' })).toEqual([
      { label: 'Online', href: '#/sources' }, { label: 'Ch 2' },
    ])
  })

  it('leads from a move back to Online, or to the saved series it continues', () => {
    expect(crumbs('#/move-series?source=s&series=1')).toEqual([{ label: 'Online', href: '#/sources' }, { label: 'Move to another site' }])
    expect(crumbs('#/move-series?kind=saved&source=Old%20Site&series=Owl%20Tales', { title: 'Owl' })).toEqual([
      { label: 'Saved manga', href: '#/manga' }, { label: 'Owl', href: '#/manga/Old%20Site/Owl%20Tales' }, { label: 'Continue from another site' },
    ])
    expect(hasCrumbTrail(parseRoute('#/move-series?source=s&series=1'))).toBe(true)
  })

  it('tells the header which pages draw a trail, so Back is not doubled', () => {
    for (const h of ['#/comic/4', '#/comic/4/edit', '#/series/3', '#/library-tools', '#/help?s=library/online']) expect(hasCrumbTrail(parseRoute(h)), h).toBe(true)
    for (const h of ['#/library', '#/drama/4', '#/settings?section=uploads', '#/help', '#/follow/4']) expect(hasCrumbTrail(parseRoute(h)), h).toBe(false)
  })

  it('has none for top-level destinations and unknown routes', () => {
    for (const h of ['#/library', '#/sources', '#/settings', '#/jobs', '#/diagnostics', '#/nonsense', '']) expect(crumbs(h)).toEqual([])
  })

  it('leaves a long title whole; the stylesheet cuts it', () => {
    const long = 'x'.repeat(300)
    expect(crumbs('#/read/3', { title: long })[1].label).toBe(long)
  })
})
