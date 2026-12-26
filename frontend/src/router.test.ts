import { describe, expect, it } from 'vitest'

import { isUnknownRoute, parseRoute, routeHref } from './router'

describe('parseRoute', () => {
  it('parses the Library tools page', () => {
    expect(parseRoute('#/library-tools')).toEqual({ name: 'library-tools' })
    expect(parseRoute('#/library-tools/x')).toEqual({ name: 'library' })
    expect(parseRoute('#/library-tools?tab=storage')).toEqual({ name: 'library-tools', tab: 'storage' })
    expect(parseRoute('#/library-tools?tab=disk-usage')).toEqual({ name: 'library-tools' })
    expect(parseRoute('#/library-tools?tab=data')).toEqual({ name: 'library-tools', tab: 'storage' })
  })

  it('carries a shared link to the share picker, Add and Live, and drops a bad one', () => {
    const link = 'https://site.example/v?id=1'
    const q = encodeURIComponent(link)
    for (const name of ['share', 'make-subtitles', 'live', 'sources'] as const) {
      expect(parseRoute(`#/${name}?url=${q}`)).toEqual({ name, url: link })
      expect(routeHref({ name, url: link })).toBe(`#/${name}?url=${q}`)
    }
    expect(parseRoute('#/share?url=javascript%3Aalert(1)')).toEqual({ name: 'share' })
    expect(parseRoute('#/live')).toEqual({ name: 'live' })
  })

  it('defaults to the library', () => {
    for (const h of ['', '#', '#/', '#/library', '#/nope', '#/settings/extra', '#/drama', '#/drama/abc', '#/drama/0/source', '#/drama/1/a/b']) {
      expect(parseRoute(h)).toEqual({ name: 'library' })
    }
  })

  it('parses settings and diagnostics', () => {
    expect(parseRoute('#/settings')).toEqual({ name: 'settings' })
    expect(parseRoute('#/settings?section=developer-mode')).toEqual({ name: 'settings', section: 'developer-mode' })
    expect(parseRoute('#/drama/3/translate?focus=glossary')).toEqual({ name: 'drama', id: 3, stage: 'translate', focus: 'glossary' })
    expect(parseRoute('#/drama/3/translate?focus=nope')).toEqual({ name: 'drama', id: 3, stage: 'translate' })
    expect(parseRoute('#/drama/3/source?tab=details&focus=sourceLink')).toEqual({ name: 'drama', id: 3, stage: 'source', tab: 'details', focus: 'sourceLink' })
    expect(parseRoute('#/drama/3/review?focus=flagged')).toEqual({ name: 'drama', id: 3, stage: 'review', focus: 'flagged' })
    expect(routeHref({ name: 'drama', id: 3, stage: 'review', focus: 'flagged' })).toBe('#/drama/3/review?focus=flagged')
    expect(parseRoute('#/drama/3/review?focus=voices')).toEqual({ name: 'drama', id: 3, stage: 'review', focus: 'voices', tools: 'change' })
    expect(parseRoute('#/drama/3/review?focus=all')).toEqual({ name: 'drama', id: 3, stage: 'review', focus: 'all' })
    expect(routeHref({ name: 'drama', id: 3, stage: 'translate', focus: 'characters' })).toBe('#/drama/3/translate?focus=characters')
    expect(parseRoute('#/drama/3/review?find=Li%20Wei')).toEqual({ name: 'drama', id: 3, stage: 'review', find: 'Li Wei' })
    expect(parseRoute('#/drama/3/review?find=%20%20')).toEqual({ name: 'drama', id: 3, stage: 'review' })
    expect(parseRoute('#/drama/3/translate?find=x')).toEqual({ name: 'drama', id: 3, stage: 'translate' })
    expect(parseRoute('#/drama/3?find=Li%20Wei')).toEqual({ name: 'drama', id: 3, stage: null, find: 'Li Wei' })
    expect(parseRoute(`#/drama/3/review?find=${'a'.repeat(300)}`)).toMatchObject({ find: 'a'.repeat(200) })
    expect(routeHref({ name: 'drama', id: 3, stage: 'review', find: 'Li Wei&x' })).toBe('#/drama/3/review?find=Li%20Wei%26x')
    expect(parseRoute('#/drama/3/review?tools=problems')).toEqual({ name: 'drama', id: 3, stage: 'review', tools: 'problems' })
    expect(parseRoute('#/drama/3/review?tools=nope')).toEqual({ name: 'drama', id: 3, stage: 'review' })
    expect(parseRoute('#/drama/3/review?focus=flagged&tools=change')).toEqual({ name: 'drama', id: 3, stage: 'review', focus: 'flagged', tools: 'change' })
    expect(parseRoute('#/drama/3/review?tools=problems&focus=compare')).toEqual({ name: 'drama', id: 3, stage: 'review', focus: 'compare', tools: 'problems' })
    expect(routeHref({ name: 'drama', id: 3, stage: 'review', tools: 'records' })).toBe('#/drama/3/review?tools=records')
    expect(routeHref({ name: 'drama', id: 3, stage: 'review', focus: 'flagged', tools: 'change' })).toBe('#/drama/3/review?focus=flagged&tools=change')
    // Links from before the tools were grouped open the group that holds the old tab's first tool.
    expect(parseRoute('#/drama/3/review?tools=coverage')).toEqual({ name: 'drama', id: 3, stage: 'review', tools: 'problems' })
    expect(parseRoute('#/drama/3/review?focus=flagged&tools=fix')).toEqual({ name: 'drama', id: 3, stage: 'review', focus: 'flagged', tools: 'change' })
    expect(parseRoute('#/drama/3/review?tools=history')).toEqual({ name: 'drama', id: 3, stage: 'review', tools: 'records' })
    expect(parseRoute('#/drama/3/review?tools=voices')).toEqual({ name: 'drama', id: 3, stage: 'review', tools: 'change' })
    // A finished comparison's old link opens the group that now holds Compare transcription.
    expect(parseRoute('#/drama/3/review?tools=history&focus=compare')).toEqual({ name: 'drama', id: 3, stage: 'review', focus: 'compare', tools: 'problems' })
    expect(parseRoute('#/settings?section=uploads')).toEqual({ name: 'settings', section: 'uploads' })
    expect(parseRoute('#/settings?section=nope')).toEqual({ name: 'settings' })
    expect(parseRoute('#/settings?card=display')).toEqual({ name: 'settings', card: 'display' })
    expect(parseRoute('#/settings?card=nope')).toEqual({ name: 'settings' })
    expect(routeHref({ name: 'settings', card: 'updates' })).toBe('#/settings?card=updates')
    expect(routeHref({ name: 'settings', section: 'developer-mode' })).toBe('#/settings?section=developer-mode')
    expect(parseRoute('#/jobs')).toEqual({ name: 'jobs' })
    expect(parseRoute('#/jobs/extra')).toEqual({ name: 'library' })
    expect(parseRoute('#/jobs?job=transcribe_3')).toEqual({ name: 'jobs', job: 'transcribe_3' })
    expect(parseRoute('#/jobs?job=%3Cscript%3E')).toEqual({ name: 'jobs' })
    expect(parseRoute('#/jobs?view=quick')).toEqual({ name: 'jobs', view: 'quick' })
    expect(routeHref({ name: 'jobs', view: 'quick' })).toBe('#/jobs?view=quick')
    expect(parseRoute('#/jobs?view=attention')).toEqual({ name: 'jobs', view: 'attention' })
    expect(routeHref({ name: 'jobs', view: 'attention' })).toBe('#/jobs?view=attention')
    expect(parseRoute('#/jobs?view=other')).toEqual({ name: 'jobs' })
    expect(routeHref({ name: 'jobs', job: 'lines_glossary_12' })).toBe('#/jobs?job=lines_glossary_12')
    expect(parseRoute('#/diagnostics')).toEqual({ name: 'diagnostics' })
    expect(parseRoute('#/diagnostics?card=ports')).toEqual({ name: 'diagnostics', card: 'ports' })
    expect(parseRoute('#/diagnostics?tab=models')).toEqual({ name: 'diagnostics', tab: 'models' })
    expect(parseRoute('#/diagnostics?install=transcription')).toEqual({ name: 'diagnostics', card: 'packages' })
    expect(parseRoute('#/diagnostics?card=nope&tab=nope')).toEqual({ name: 'diagnostics' })
    expect(parseRoute('#/diagnostics?card=packages&package=audio-separator')).toEqual({ name: 'diagnostics', card: 'packages', pkg: 'audio-separator' })
    expect(parseRoute('#/diagnostics?card=packages&package=../x')).toEqual({ name: 'diagnostics', card: 'packages' })
    expect(routeHref({ name: 'diagnostics', card: 'packages', pkg: 'pyannote.audio' })).toBe('#/diagnostics?card=packages&package=pyannote.audio')
    expect(routeHref({ name: 'diagnostics', card: 'models' })).toBe('#/diagnostics?card=models')
    expect(routeHref({ name: 'diagnostics', tab: 'system' })).toBe('#/diagnostics?tab=system')
    expect(parseRoute('#/benchmark')).toEqual({ name: 'benchmark' })
    expect(parseRoute('#/benchmark/extra')).toEqual({ name: 'library' })
    expect(parseRoute('#/translate')).toEqual({ name: 'translate' })
    expect(parseRoute('#/make-subtitles')).toEqual({ name: 'make-subtitles' })
    expect(routeHref({ name: 'make-subtitles' })).toBe('#/make-subtitles')
    expect(parseRoute('#/translate/extra')).toEqual({ name: 'library' })
    expect(parseRoute('#/sources')).toEqual({ name: 'sources' })
    expect(parseRoute('#/sources?tab=new')).toEqual({ name: 'updates' })
    expect(parseRoute('#/sources?q=Moon%20Court')).toEqual({ name: 'sources', q: 'Moon Court' })
    expect(routeHref({ name: 'sources', q: 'Moon Court' })).toBe('#/sources?q=Moon%20Court')
    expect(parseRoute('#/sources?tab=manage')).toEqual({ name: 'sources', tab: 'manage' })
    expect(parseRoute('#/sources?tab=nope')).toEqual({ name: 'sources' })
    expect(parseRoute('#/sources?url=https%3A%2F%2Fsite.example%2Fc%2F1')).toEqual({ name: 'sources', url: 'https://site.example/c/1' })
    expect(parseRoute('#/sources?url=javascript%3Aalert(1)')).toEqual({ name: 'sources' })
    expect(parseRoute('#/sources?source=mh&series=a%2Fb&title=X')).toEqual({ name: 'sources', open: { source: 'mh', series_id: 'a/b', title: 'X' } })
    expect(parseRoute('#/sources?source=../x&series=1')).toEqual({ name: 'sources' })
    expect(routeHref({ name: 'sources', open: { source: 'mh', series_id: 'a/b', title: 'X Y' } })).toBe('#/sources?source=mh&series=a%2Fb&title=X%20Y')
    expect(parseRoute('#/updates')).toEqual({ name: 'updates' })
    // The old Sharing address opens its pane of People and access.
    expect(parseRoute('#/sharing')).toEqual({ name: 'admin', card: 'sharing' })
    // Settings > Costs' Change on a person's limit opens their People row.
    expect(parseRoute('#/admin?card=people&user=3')).toEqual({ name: 'admin', card: 'people', user: 3 })
    expect(routeHref({ name: 'admin', card: 'people', user: 3 })).toBe('#/admin?card=people&user=3')
    expect(parseRoute('#/admin?card=people&user=x')).toEqual({ name: 'admin', card: 'people' })
    expect(parseRoute('#/admin?card=sharing&user=3')).toEqual({ name: 'admin', card: 'sharing' })
    expect(parseRoute('#/history')).toEqual({ name: 'history' })
    expect(parseRoute('#/history/x')).toEqual({ name: 'library' })
    expect(parseRoute('#/updates/x')).toEqual({ name: 'library' })
    expect(parseRoute('#/sources/extra')).toEqual({ name: 'library' })
    expect(parseRoute('#/sources/manage')).toEqual({ name: 'sources-manage' })
    expect(parseRoute('#/sources/manage?tab=network')).toEqual({ name: 'sources-manage', tab: 'network' })
    expect(parseRoute('#/sources/manage?tab=nope')).toEqual({ name: 'sources-manage' })
    expect(parseRoute('#/sources/manage/x')).toEqual({ name: 'library' })
    // Discover was removed: an old link lands on Add.
    expect(parseRoute('#/discover')).toEqual({ name: 'make-subtitles' })
    expect(parseRoute('#/discover/x')).toEqual({ name: 'library' })
    expect(parseRoute('#/live')).toEqual({ name: 'live' })
    expect(parseRoute('#/live?follow=4')).toEqual({ name: 'live', follow: 4 })
    expect(parseRoute('#/live?follow=0')).toEqual({ name: 'live' })
    expect(parseRoute('#/live?follow=x')).toEqual({ name: 'live' })
    expect(parseRoute('#/live/extra')).toEqual({ name: 'library' })
    // The removed Assistant page: an old bookmark opens the Library.
    expect(parseRoute('#/assistant')).toEqual({ name: 'library' })
  })

  it('parses title id and stage; no stage means null (the title\'s current stage)', () => {
    expect(parseRoute('#/drama/12/review')).toEqual({ name: 'drama', id: 12, stage: 'review' })
    expect(parseRoute('#/drama/12')).toEqual({ name: 'drama', id: 12, stage: null })
    expect(routeHref({ name: 'drama', id: 12, stage: null })).toBe('#/drama/12')
    expect(parseRoute('#/drama/12/review?x=1')).toEqual({ name: 'drama', id: 12, stage: 'review' })
    expect(parseRoute('#/drama/1/%E0%A4%A')).toEqual({ name: 'library' })
  })

  it('parses the reader route with an optional page', () => {
    expect(parseRoute('#/read/3')).toEqual({ name: 'read', id: 3, page: null })
    expect(parseRoute('#/read/3?page=2')).toEqual({ name: 'read', id: 3, page: 2 })
    expect(parseRoute('#/read/3?page=0')).toEqual({ name: 'read', id: 3, page: null })
    expect(parseRoute('#/read/3?page=x')).toEqual({ name: 'read', id: 3, page: null })
    expect(parseRoute('#/read/3?line=120')).toEqual({ name: 'read', id: 3, page: null, line: 120 })
    expect(parseRoute('#/read/3?page=2&line=120')).toEqual({ name: 'read', id: 3, page: 2 })
    expect(routeHref({ name: 'read', id: 3, page: null, line: 120 })).toBe('#/read/3?line=120')
    for (const h of ['#/read', '#/read/0', '#/read/abc', '#/read/3/extra']) {
      expect(parseRoute(h)).toEqual({ name: 'library' })
    }
    expect(routeHref({ name: 'read', id: 3, page: 2 })).toBe('#/read/3?page=2')
    expect(routeHref({ name: 'read', id: 3, page: null })).toBe('#/read/3')
  })

  it('ignores the old watch flag on the reader route: Watch has its own page now', () => {
    expect(parseRoute('#/read/3?watch=1')).toEqual({ name: 'read', id: 3, page: null })
    expect(parseRoute('#/read/3?page=2&watch=1')).toEqual({ name: 'read', id: 3, page: 2 })
  })

  it('parses the saved manga routes, names %-encoded', () => {
    expect(parseRoute('#/manga')).toEqual({ name: 'manga' })
    expect(parseRoute('#/manga/MangaK/Test%20Camp')).toEqual({ name: 'manga-series', source: 'MangaK', series: 'Test Camp' })
    expect(parseRoute('#/manga/MangaK/Test%20Camp/0001%20Ch%2F1?page=3')).toEqual({
      name: 'manga-read', source: 'MangaK', series: 'Test Camp', chapter: '0001 Ch/1', page: 3,
    })
    expect(parseRoute('#/manga/a/b/c?page=0')).toEqual({ name: 'manga-read', source: 'a', series: 'b', chapter: 'c', page: null })
    for (const h of ['#/manga/a', '#/manga/a/b/c/d', '#/manga/%E0%A4%A/b']) {
      expect(parseRoute(h)).toEqual({ name: 'library' })
    }
    const read = { name: 'manga-read', source: 'MangaK', series: 'Test Camp', chapter: '0001 Ch/1', page: 3 } as const
    expect(routeHref(read)).toBe('#/manga/MangaK/Test%20Camp/0001%20Ch%2F1?page=3')
    expect(parseRoute(routeHref(read))).toEqual(read)
    expect(routeHref({ name: 'manga-series', source: 'a b', series: '?' })).toBe('#/manga/a%20b/%3F')
    expect(routeHref({ name: 'manga' })).toBe('#/manga')
  })

  it('parses the in-app source reader route, names %-encoded', () => {
    const read = { name: 'source-read', source: 'mangak', series: 'a b', chapter: 'ch/1', page: 4 } as const
    expect(routeHref(read)).toBe('#/online/mangak/a%20b/ch%2F1?page=4')
    expect(parseRoute(routeHref(read))).toEqual(read)
    expect(parseRoute('#/online/mangak/s/c?page=0')).toEqual({ name: 'source-read', source: 'mangak', series: 's', chapter: 'c', page: null })
    for (const h of ['#/online/mangak/s', '#/online/a/b/c/d', '#/online/%E0%A4%A/b/c']) {
      expect(parseRoute(h)).toEqual({ name: 'library' })
    }
  })

  it('parses the series route with an optional tab', () => {
    expect(parseRoute('#/series/3')).toEqual({ name: 'series', id: 3 })
    expect(parseRoute('#/series/3?tab=glossary')).toEqual({ name: 'series', id: 3, tab: 'glossary' })
    expect(parseRoute('#/series/3?tab=bogus')).toEqual({ name: 'series', id: 3 })
    expect(parseRoute('#/series/3?tab=defaults')).toEqual({ name: 'series', id: 3, tab: 'settings' })
    expect(parseRoute('#/series')).toEqual({ name: 'series-list' })
    expect(routeHref({ name: 'series-list' })).toBe('#/series')
    expect(parseRoute('#/series?streamer=Chime%20%E5%BE%B7%E5%A1%94')).toEqual({ name: 'series-list', streamer: 'Chime 德塔' })
    expect(routeHref({ name: 'series-list', streamer: 'Chime 德塔' })).toBe('#/series?streamer=Chime%20%E5%BE%B7%E5%A1%94')
    expect(parseRoute('#/series?streamer=')).toEqual({ name: 'series-list', streamer: '' })
    expect(parseRoute(routeHref({ name: 'series-list', streamer: '' }))).toEqual({ name: 'series-list', streamer: '' })
    for (const h of ['#/series/0', '#/series/x', '#/series/3/extra']) {
      expect(parseRoute(h)).toEqual({ name: 'library' })
    }
    expect(routeHref({ name: 'series', id: 3, tab: 'settings' })).toBe('#/series/3?tab=settings')
    expect(routeHref({ name: 'series', id: 3 })).toBe('#/series/3')
  })

  it('parses the comic route with an optional page', () => {
    expect(parseRoute('#/comic/3?page=2')).toEqual({ name: 'comic', id: 3, page: 2 })
    expect(parseRoute('#/comic/3')).toEqual({ name: 'comic', id: 3, page: null })
    expect(parseRoute('#/comic/3?page=0')).toEqual({ name: 'comic', id: 3, page: null })
    for (const h of ['#/comic', '#/comic/0', '#/comic/x', '#/comic/3/extra']) {
      expect(parseRoute(h)).toEqual({ name: 'library' })
    }
    expect(routeHref({ name: 'comic', id: 3, page: 2 })).toBe('#/comic/3?page=2')
    expect(routeHref({ name: 'comic', id: 3, page: null })).toBe('#/comic/3')
  })

  it('keeps the benchmark compare query raw; the plain route still works', () => {
    expect(parseRoute('#/benchmark?compare=claude:claude-sonnet-4-6,claude:claude-sonnet-5')).toEqual({
      name: 'benchmark', compare: 'claude:claude-sonnet-4-6,claude:claude-sonnet-5',
    })
    expect(parseRoute('#/benchmark?x=1&compare=ollama:qwen3%3A8b')).toEqual({ name: 'benchmark', compare: 'ollama:qwen3%3A8b' })
    expect(parseRoute('#/benchmark?compare=')).toEqual({ name: 'benchmark' })
    expect(parseRoute('#/benchmark?other=1')).toEqual({ name: 'benchmark' })
    expect(parseRoute(`#/benchmark?compare=${'a'.repeat(1001)}`)).toEqual({ name: 'benchmark' })
    expect(parseRoute('#/benchmark/x?compare=a:b')).toEqual({ name: 'library' })
    expect(parseRoute('#/benchmark?tab=runs')).toEqual({ name: 'benchmark', tab: 'runs' })
    expect(parseRoute('#/benchmark?tab=nope')).toEqual({ name: 'benchmark' })
    expect(parseRoute('#/benchmark?compare=a:b&tab=reeval')).toEqual({ name: 'benchmark', compare: 'a:b', tab: 'reeval' })
    expect(routeHref({ name: 'benchmark', tab: 'reeval' })).toBe('#/benchmark?tab=reeval')
    expect(routeHref({ name: 'benchmark', compare: 'a:b', tab: 'run' })).toBe('#/benchmark?compare=a:b&tab=run')
    expect(routeHref({ name: 'benchmark', compare: 'a:b,a:c' })).toBe('#/benchmark?compare=a:b,a:c')
    expect(routeHref({ name: 'benchmark' })).toBe('#/benchmark')
    expect(parseRoute(routeHref({ name: 'benchmark', compare: 'ollama:qwen3%3A8b' }))).toEqual({ name: 'benchmark', compare: 'ollama:qwen3%3A8b' })
  })

  it('round-trips through routeHref', () => {
    for (const r of [{ name: 'library' }, { name: 'jobs' }, { name: 'settings' }, { name: 'diagnostics' }, { name: 'benchmark' }, { name: 'sources' }, { name: 'sources', tab: 'manage' }, { name: 'sources-manage' }, { name: 'sources-manage', tab: 'activity' }, { name: 'drama', id: 4, stage: 'export' }, { name: 'drama', id: 4, stage: null }] as const) {
      expect(parseRoute(routeHref(r))).toEqual(r)
    }
  })
})

describe('watch route', () => {
  it('round-trips a title id and rejects a bad one as follow does', () => {
    expect(parseRoute('#/watch/7')).toEqual({ name: 'watch', id: 7 })
    expect(routeHref({ name: 'watch', id: 7 })).toBe('#/watch/7')
    expect(parseRoute(routeHref({ name: 'watch', id: 7 }))).toEqual({ name: 'watch', id: 7 })
    for (const h of ['#/watch', '#/watch/0', '#/watch/x', '#/watch/-1', '#/watch/7/extra']) expect(parseRoute(h)).toEqual({ name: 'library' })
  })
})

describe('follow route', () => {
  it('round-trips a title id and rejects a bad one', () => {
    expect(parseRoute('#/follow/7')).toEqual({ name: 'follow', id: 7 })
    expect(routeHref({ name: 'follow', id: 7 })).toBe('#/follow/7')
    expect(parseRoute('#/follow/0')).toEqual({ name: 'library' })
    expect(parseRoute('#/follow/x')).toEqual({ name: 'library' })
  })
})

describe('isUnknownRoute', () => {
  it('flags a hash that names no screen so the address can be reset', () => {
    expect(isUnknownRoute('#/no-such-page')).toBe(true)
    expect(isUnknownRoute('#/drama/abc')).toBe(true)
  })
  it('leaves real screens and the Library alone', () => {
    for (const h of ['', '#', '#/', '#/library', '#/jobs', '#/drama/3/review', '#/settings?card=x']) expect(isUnknownRoute(h)).toBe(false)
  })
})

describe('watch party links', () => {
  it('carries a party code on the watch route and refuses a malformed one', () => {
    expect(parseRoute('#/watch/7?party=abc_DEF-123')).toEqual({ name: 'watch', id: 7, party: 'abc_DEF-123' })
    expect(routeHref({ name: 'watch', id: 7, party: 'abc_DEF-123' })).toBe('#/watch/7?party=abc_DEF-123')
    expect(parseRoute('#/watch/7?party=short')).toEqual({ name: 'watch', id: 7 })
    expect(parseRoute('#/watch/7?party=has%20space%20in%20it')).toEqual({ name: 'watch', id: 7 })
  })
})

describe('move to another site', () => {
  it('round-trips a tracked series and a saved folder, whatever their names hold', () => {
    const tracked = { name: 'move-series', kind: 'tracked', source: 'site.a', series_id: 'a/b?c=1&d' } as const
    const saved = { name: 'move-series', kind: 'saved', source: 'Old Site #2', series_id: '猫と 100% & co' } as const
    for (const r of [tracked, saved]) expect(parseRoute(routeHref(r))).toEqual(r)
    expect(routeHref({ ...tracked, series_id: '12' })).toBe('#/move-series?source=site.a&series=12')
  })

  it('falls back to the library when it names no series', () => {
    const long = 'x'.repeat(301)
    for (const q of ['', '?source=a', '?series=1', '?source=has%20space&series=1', `?source=a&series=${long}`, `?kind=saved&source=a&series=${long}`]) {
      expect(parseRoute(`#/move-series${q}`), q).toEqual({ name: 'library' })
    }
    expect(parseRoute('#/move-series/x?source=a&series=1')).toEqual({ name: 'library' })
  })
})
