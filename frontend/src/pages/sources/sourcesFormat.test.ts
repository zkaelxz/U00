import { describe, expect, it } from 'vitest'

import { ApiError } from '../../api/client'
import type { SourceDetail, SourcesSettings, SourceStageHealth, SourceSummary } from '../../types/sources'
import { browserHeldSources, canCheckStages, failingNote, failureKind, stageLabel, stageLine, stageState, excludedAfterBulkPick, ago, libraryMatchMeta, siteResultMeta, siteStatus, describeSourceError, paceHelp, errorCategoryLabel, healthLine, healthTooltip, healthText, healthTone, looksLikeUrl, FAST_NOTE, paceOptionLabel, PACE_LABELS, pageSummary, pausedFor, sourceProgressPercent, resultsHeader, searchAction, searchDisabledReason, searchInSummary, searchSourcesParam, until, groupSourcesByKindAndLanguage, searchableSources, selectedSources, sortSourcesByKindAndLanguage, accessMethodLabel, isoDay, sourceStatusLabel, tierLines } from './sourcesFormat'
import { groupChapters, limitGroups, seriesSafeHref, seriesView, type SeriesJobLike, seriesLinks, seriesMeta } from './sourcesSeries'
import { cacheLabel, draftFrom, fieldProblem, CHECK_FIELD, pacingErrors, pacingSummary, profileLine, settingsChanges, settingsSummary } from './sourcesSettings'

const src = (name: string, over: Partial<SourceSummary> = {}): SourceSummary => ({
  name,
  display_name: name.toUpperCase(),
  homepage: '',
  content_types: [],
  languages: [],
  supports: {
    popular: false, latest: false, search: true, get_series: true, get_chapters: true, get_pages: false, download_page: false,
    get_chapter_text: false, get_audio_url: false, login: false,
  },
  extension_only: false,
  failing_stages: [],
  needs_browser: false,
  import_supported: false,
  auth_supported: false,
  supports_adult_toggle: false,
  enabled: true,
  adult_enabled: false, watermark_auto: true,
  health: 'green',
  has_saved_signin: false,
  pace: 'normal',
  fast_allowed: false,
  slowed_down: false,
  filter_schema: {},
  ...over,
})

const SETTINGS: SourcesSettings = {
  pace_min_delay: 3, pace_max_delay: 8, max_concurrent: 1, max_retries: 3,
  session_break_min_requests: 8, session_break_max_requests: 20,
  session_break_min_delay: 30, session_break_max_delay: 90,
  cache_mode: 'keep_originals', cache_max_mb: 0, check_interval_hours: 24,
  auto_queue_new_chapters: false, demo_source_enabled: false, extraction_diagnostics: false, import_allowed_hosts: [], blacktoon_host: '', blacktoon_followed: null,
  proxy_configured: false, cache_modes: ['none', 'temporary', 'keep_originals'], extension_sites: [],
  cache: { entries: 0, bytes: 0 },
}

describe('search form', () => {
  it('spots links', () => {
    expect(looksLikeUrl('https://x')).toBe(true)
    expect(looksLikeUrl('  WWW.example.com')).toBe(true)
    expect(looksLikeUrl('Heaven Official')).toBe(false)
  })

  it('searches a title and opens a link from the one box', () => {
    expect(searchAction('Heaven', true)).toEqual({ link: false, label: 'Search', reason: null })
    expect(searchAction(' https://alpha.example/a/c2 ', true)).toEqual({ link: true, label: 'Open link', reason: null })
    // Looks like a link, but can't be opened as it stands.
    expect(searchAction('www.alpha.example/a', true)).toEqual({
      link: true, label: 'Open link', reason: 'Enter a link that starts with http:// or https://.',
    })
  })

  it('without the import right a link says why, and a title still searches', () => {
    expect(searchAction('https://alpha.example/a/c2', false)).toEqual({
      link: false, label: 'Search',
      reason: 'Importing from a link needs the Sources import right. Ask the admin to turn it on for you.',
    })
    expect(searchAction('Heaven', false).reason).toBeNull()
  })

  it('asks only for what the viewer may use when the box is empty', () => {
    expect(searchAction('  ', true).reason).toBe('Still needed: a title or a link.')
    expect(searchAction('', false).reason).toBe('Still needed: a title.')
  })

  it('explains why a title cannot be searched, in order', () => {
    expect(searchDisabledReason(0, 0, false)).toBe(
      'Still needed: a source that can search. Turn one on in Sites.',
    )
    expect(searchDisabledReason(0, 0, true)).toBe(
      'Still needed: a source that can search. Turn one on in Sites on the main PC.',
    )
    expect(searchDisabledReason(2, 0, false)).toBe('Still needed: at least one source.')
    expect(searchDisabledReason(2, 1, false)).toBeNull()
  })

  it('lists enabled sources that can search, and remembers unticked ones only', () => {
    const list = [src('a'), src('b', { enabled: false }), src('c', { supports: { ...src('c').supports, search: false } }), src('d')]
    expect(searchableSources(list).map((s) => s.name)).toEqual(['a', 'd'])
    // A stale unticked name ("gone") is ignored; a new source starts ticked.
    expect(selectedSources(['a', 'd', 'e'], ['d', 'gone'])).toEqual(['a', 'e'])
  })

  it('holds browser-only searchable sources back while the browser is missing', () => {
    const list = [src('a'), src('b', { needs_browser: true }), src('c', { needs_browser: true, enabled: false })]
    expect(searchableSources(list, false).map((s) => s.name)).toEqual(['a', 'b'])
    expect(searchableSources(list, true).map((s) => s.name)).toEqual(['a'])
    expect(browserHeldSources(list, true).map((s) => s.name)).toEqual(['b'])
    expect(browserHeldSources(list, false)).toEqual([])
  })

  it('sends sources only when not all are ticked', () => {
    expect(searchSourcesParam(['a', 'b'], ['a', 'b'])).toBeUndefined()
    expect(searchSourcesParam(['a', 'b'], ['b'])).toEqual(['b'])
  })

  it('summarises Search in and the results', () => {
    expect(searchInSummary(4, 4)).toBe('All 4 searchable sources')
    expect(searchInSummary(2, 4)).toBe('2 of 4 searchable sources')
    expect(searchInSummary(1, 1)).toBe('All 1 searchable source')
    // The box also looks in the Library, and the summary says so.
    expect(searchInSummary(12, 12, true)).toBe('Your Library and all 12 searchable sources')
    expect(searchInSummary(2, 4, true)).toBe('Your Library and 2 of 4 searchable sources')
    // With no site ticked nothing is searched, so the Library isn't claimed either.
    expect(searchInSummary(0, 4, true)).toBe('0 of 4 searchable sources')
    expect(resultsHeader('Heaven', 2)).toBe('Results for "Heaven" · 2 sources had problems')
    expect(resultsHeader('lotus', 0)).toBe('Results for "lotus"')
    expect(sourceProgressPercent(0.1)).toBe(' 10%')
    expect(sourceProgressPercent(null)).toBe('')
  })

  it('gives each site result its site, language and one status phrase', () => {
    expect(siteResultMeta('Site A', src('a', { languages: ['en'] }))).toBe('Site A · English')
    expect(siteResultMeta('Site C', src('c', { languages: ['zh', 'ko'] }))).toBe('Site C · Chinese / Korean')
    expect(siteResultMeta('Gone', undefined)).toBe('Gone')
    expect(siteStatus(src('a'))).toEqual({ text: 'works well', tone: 'ok' })
    expect(siteStatus(src('a', { health: 'yellow' }))).toEqual({ text: 'slow right now', tone: 'warn' })
    expect(siteStatus(src('a', { slowed_down: true }))).toEqual({ text: 'slow right now', tone: 'warn' })
    expect(siteStatus(src('a', { extension_only: true }))).toEqual({ text: 'works through the extension', tone: 'info' })
    // Paused wins: even an extension-only site is not being asked right now.
    expect(siteStatus(src('a', { health: 'red', extension_only: true }))).toEqual({ text: 'paused after failures', tone: 'bad' })
    // A part the site's details list as Failing shows here too, ahead of the gentler phrases.
    expect(siteStatus(src('a', { failing_stages: ['pages'] }))).toEqual({ text: 'chapter pages failing', tone: 'bad' })
    expect(siteStatus(src('a', { failing_stages: ['search', 'chapters'], extension_only: true })))
      .toEqual({ text: 'search, chapter list failing', tone: 'bad' })
    expect(siteStatus(undefined)).toBeNull()
  })

  it('says how far a Library match is read', () => {
    expect(libraryMatchMeta('Manhua', 0)).toBe('Manhua · not started')
    expect(libraryMatchMeta('Manhua', 20.4)).toBe('Manhua · 20% read')
    expect(libraryMatchMeta('Novel', 100)).toBe('Novel · finished')
    expect(libraryMatchMeta('', undefined)).toBe('not started')
  })
})

describe('describeSourceError', () => {
  it('maps each reason to plain copy', () => {
    const hidden = { status: 400, message: 'x', details: { reason: 'CONTENT_HIDDEN' } }
    expect(describeSourceError(hidden, 'Foo').text).toBe('Foo hides some works. Turn on Adult works in Sites.')
    expect(describeSourceError(hidden, 'Foo', true).text).toBe(
      'Foo hides some works. Turn on Adult works in Sites on the main PC.',
    )
    expect(describeSourceError({ status: 400, message: '', details: { reason: 'TOS_PROHIBITED' } }, 'Foo').text).toBe(
      "Foo's terms restrict automated access.",
    )
    expect(describeSourceError({ status: 400, message: '', details: { reason: 'NOT_SUPPORTED' } }, 'Foo').text).toBe(
      "Foo can't do that.",
    )
    expect(describeSourceError({ status: 409, message: '', details: { reason: 'CANCELLED' } }, 'Foo').text).toBe('Stopped.')
  })

  it('offers the page and Try again for a browser check', () => {
    const c = describeSourceError(
      new ApiError(409, { code: 'conflict', message: 'x', details: { handoff: true, open_url: 'https://site.example/p' } }),
      'Foo',
    )
    expect(c).toEqual({
      text: 'Foo showed a browser check. Baihe never gets past these.',
      openUrl: 'https://site.example/p',
      retry: true,
    })
    // Only http(s) links are offered.
    expect(describeSourceError({ status: 409, message: '', details: { handoff: true, open_url: 'javascript:x' } }, 'Foo').openUrl)
      .toBeUndefined()
  })

  it('keeps the server reason for a 503 that names one', () => {
    const changed = { status: 503, message: "Foo's page layout has changed. The adapter needs updating.", details: { reason: 'LAYOUT_CHANGED' } }
    expect(describeSourceError(changed, 'Foo').text).toBe(changed.message)
    expect(describeSourceError({ status: 503, message: 'down', details: { reason: 'SERVER_ERROR' } }, 'Foo').text).toBe(
      "Foo isn't reachable right now.",
    )
    expect(describeSourceError({ status: 503, message: '', details: {} }, 'Foo').text).toBe("Foo isn't reachable right now.")
  })

  it('rounds a pause up to minutes', () => {
    expect(describeSourceError({ status: 503, message: '', details: { retry_after: 240 } }, 'Foo').text).toBe(
      'Foo is paused after repeated failures. Try again in 4 min.',
    )
    expect(describeSourceError({ status: 503, message: '', details: { retry_after: 61 } }, 'Foo').text).toMatch(/in 2 min\.$/)
    expect(describeSourceError({ status: 503, message: '', details: { retry_after: 240 } }, 'Foo').retry).toBeUndefined()
    expect(describeSourceError({ status: 503, message: '', details: { retry_after: null } }, 'Foo').text).toBe(
      "Foo isn't reachable right now.",
    )
  })

  it('shows a safe server sentence, else a fallback', () => {
    expect(describeSourceError({ status: 500, message: 'Parse failed.' }, 'Foo').text).toBe('Parse failed.')
    expect(describeSourceError({ status: 500, message: 'open /home/alex/x failed' }, 'Foo').text).toBe(
      'Foo failed. Details are in the app log.',
    )
    expect(describeSourceError(null, 'Foo').text).toBe('Foo failed. Details are in the app log.')
  })
})

describe('header, health and detail', () => {
  it('counts on and paused sources', () => {
    expect(pageSummary([src('a'), src('b', { health: 'red' }), src('c', { enabled: false })])).toEqual({
      on: '2 sources on · 2 searchable', paused: 1,
    })
    expect(pageSummary([src('a'), src('b', { supports: { ...src('b').supports, search: false } })])).toEqual({
      on: '2 sources on · 1 searchable', paused: 0,
    })
  })

  it('writes health as text', () => {
    expect(healthText('green')).toBe('Working')
    expect(healthText('yellow')).toBe('Slow')
    expect(healthText('red')).toBe('Paused')
    expect([healthTone('green'), healthTone('yellow'), healthTone('red')]).toEqual(['ok', 'warn', 'bad'])
  })

  it('describes access tiers', () => {
    expect(
      tierLines({
        STATIC_HTTP: { tested: true, ok: true, reason: null, detail: null, at: 1 },
        RENDERED_BROWSER: { tested: false, ok: false, reason: null, detail: null, at: null },
        AUTHENTICATED_BROWSER: { tested: true, ok: false, reason: 'LOGIN_REQUIRED', detail: null, at: 1 },
      }),
    ).toEqual(['Static: works', 'Browser: untested', 'Signed-in: failed (login required)'])
  })

  it('writes the health line and pause', () => {
    const now = 10_000 * 1000
    expect(healthLine({
      light: 'yellow', consecutive_failures: 1, last_success: 10_000 - 7200, last_failure: 10_000 - 120,
      last_error_type: 'timeout', last_error_category: null, last_latency: 1.24, unavailable_until: null, retry_after: null,
      stages: [],
    }, now)).toBe('Last success 2 h ago · last failure 2 min ago (timeout) · 1.2 s')
    expect(healthLine({
      light: 'green', consecutive_failures: 0, last_success: null, last_failure: null, last_error_type: null,
      last_error_category: null, last_latency: null, unavailable_until: null, retry_after: null, stages: [],
    })).toBe('No requests yet.')
    const failed = {
      light: 'yellow', consecutive_failures: 1, last_success: null, last_failure: 10_000 - 60,
      last_error_type: 'LAYOUT_CHANGED', last_error_category: 'layout_changed',
      last_latency: null, unavailable_until: null, retry_after: null, stages: [],
    }
    expect(healthLine(failed, now)).toBe('Last failure 1 min ago (layout changed)')
    expect(healthTooltip(failed)).toBe('Error type: LAYOUT_CHANGED')
    expect(healthTooltip({ ...failed, last_error_type: null })).toBeUndefined()
    expect(errorCategoryLabel({ ...failed, last_error_category: 'site_down' })).toBe('site down')
    expect(errorCategoryLabel({ ...failed, last_error_category: 'page_missing' })).toBe('page missing')
    expect(errorCategoryLabel({ ...failed, last_error_category: 'needs_sign_in' })).toBe('needs sign-in')
    expect(errorCategoryLabel({ ...failed, last_error_category: 'domains_unreachable' })).toBe('every known address is unreachable')
    expect(errorCategoryLabel({ ...failed, last_error_category: 'new_thing' })).toBe('failed')
    expect(errorCategoryLabel({ ...failed, last_error_category: null, last_error_type: null })).toBeNull()
    expect(pausedFor(240)).toBe('Paused for another 4 min.')
    expect(pausedFor(0)).toBeNull()
    expect(ago(null)).toBe('never')
    expect(ago(100, 100_000 + 30_000)).toBe('just now')
    expect(ago(0.001, 3 * 86400 * 1000)).toBe('2 d ago')
  })
})

describe('what works on a site, part by part', () => {
  const NOW = 1_000_000
  const stage = (over: Partial<SourceStageHealth> = {}): SourceStageHealth => ({
    stage: 'pages', light: null, last_success: null, last_failure: null, last_error_category: null, ...over,
  })
  const line = (over: Partial<SourceStageHealth>) => stageLine(stage(over), NOW * 1000)

  it('names each part and how it is doing', () => {
    expect((['search', 'series', 'chapters', 'pages'] as const).map((s) => stageLabel(stage({ stage: s })))).toEqual([
      'Search', 'Series page', 'Chapter list', 'Chapter pages',
    ])
    expect((['green', 'yellow', 'red', null] as const).map((light) => stageState(light))).toEqual([
      { text: 'Working', tone: 'ok' }, { text: 'Last try failed', tone: 'warn' },
      { text: 'Failing', tone: 'bad' }, { text: 'Not used yet', tone: 'neutral' },
    ])
  })

  it('says when it last worked, when it last failed and why', () => {
    expect(line({})).toBe('')
    expect(line({ last_success: NOW - 7200 })).toBe('Last worked 2 h ago')
    expect(line({ last_success: NOW - 7200, last_failure: NOW - 300, last_error_category: 'site_down' })).toBe(
      'Last worked 2 h ago · last failed 5 min ago (site error)',
    )
    // A kind with nothing plain to say about it leaves the reason out.
    expect(line({ last_failure: NOW - 300, last_error_category: 'other' })).toBe('Last failed 5 min ago')
    expect([failureKind('layout_changed'), failureKind('new_thing'), failureKind(null)]).toEqual(['layout changed', null, null])
    // One part failing doesn't put the site down.
    expect(failureKind('site_down')).toBe('site error')
  })

  it('says why a chapter keeps failing in plain words, never an address, a path or a code', () => {
    const chapter = { chapter_id: 'c1', title: 'One', error: '', attempts: 4, last_attempt: NOW - 7200, error_category: null }
    const note = (error: string, error_category: string | null) => failingNote({ ...chapter, error, error_category }, NOW * 1000)
    const after = ' · tried 4 times, last 2 h ago'
    expect(note('SERVER_ERROR: STATIC_HTTP at https://site.example/c/2', 'site_down')).toBe(`site error${after}`)
    expect(note('PURCHASE_REQUIRED: Locked.', 'needs_sign_in')).toBe(`needs a sign-in or a purchase${after}`)
    expect(note('UNKNOWN: This chapter has too many pages to save.', 'other')).toBe(`This chapter has too many pages to save${after}`)
    expect(note('UNKNOWN: failed at https://site.example/c/2', 'other')).toBe(`failed${after}`)
    expect(note('open /home/alex/lib/x failed', null)).toBe(`failed${after}`)
    expect(failingNote({ ...chapter, attempts: 1, last_attempt: null }, NOW * 1000)).toBe('failed · tried 1 time')
  })

  it('offers Check now only where a plain request may be sent', () => {
    const detail = (over: Partial<SourceDetail> = {}, retry_after: number | null = null) =>
      ({ ...src('a'), health_detail: { retry_after }, ...over }) as SourceDetail
    expect(canCheckStages(detail())).toBe(true)
    expect(canCheckStages(detail({ enabled: false }))).toBe(false)
    expect(canCheckStages(detail({ needs_browser: true }))).toBe(false)
    expect(canCheckStages(detail({ extension_only: true }))).toBe(false)
    expect(canCheckStages(detail({}, 240))).toBe(false)
  })
})

describe('series', () => {
  it('writes the meta line', () => {
    const info = { title: 'T', url: null, cover_url: null, authors: [], description: null, genres: [], status: 'ongoing', content_type: null, language: 'zh' }
    expect(seriesMeta('Foo', info, 124)).toBe('Foo · 124 chapters · Ongoing · Chinese')
    expect(seriesMeta('Foo', null, 1)).toBe('Foo · 1 chapter')
  })

  it('groups chapters and limits across groups', () => {
    const ch = (id: string, group: string) => ({ chapter_id: id, title: id, group, url: '' })
    const groups = groupChapters([ch('1', 'Main'), ch('2', 'Main'), ch('x', 'Extra'), ch('3', 'Main')])
    expect(groups.map((g) => [g.group, g.chapters.map((c) => c.chapter_id)])).toEqual([
      ['Main', ['1', '2', '3']], ['Extra', ['x']],
    ])
    expect(limitGroups(groups, 2).map((g) => g.chapters.length)).toEqual([2])
    expect(limitGroups(groups, 4).map((g) => g.chapters.length)).toEqual([3, 1])
  })
})

describe('settings', () => {
  it('summarises settings and pacing', () => {
    expect(settingsSummary(SETTINGS, [src('a'), src('b', { enabled: false })])).toBe(
      '1 of 2 sources on · 3–8 s gap · cache: Keep originals',
    )
    expect(settingsSummary(null, [src('a')])).toBe('1 of 1 sources on')
    expect(pacingSummary(SETTINGS)).toBe('3–8 s gap · 1 at a time · 3 retries · breaks every 8–20')
    expect(pacingSummary({ ...SETTINGS, session_break_min_requests: 0 })).toMatch(/breaks off$/)
    expect(cacheLabel('keep_both')).toBe('Keep both')
    expect(cacheLabel('odd_mode')).toBe('Odd mode')
  })

  it('sends only the changed keys', () => {
    const d = draftFrom(SETTINGS)
    expect(settingsChanges(SETTINGS, d)).toEqual({})
    expect(settingsChanges(SETTINGS, { ...d, pace_max_delay: '10', cache_mode: 'none', demo_source_enabled: true }))
      .toEqual({ pace_max_delay: 10, cache_mode: 'none', demo_source_enabled: true })
    // "8.0" is the same number.
    expect(settingsChanges(SETTINGS, { ...d, pace_max_delay: '8.0' })).toEqual({})
  })

  it('edits the cache size limit (0 = no limit, whole MB)', () => {
    const d = draftFrom(SETTINGS)
    expect(d.cache_max_mb).toBe('0')
    expect(settingsChanges(SETTINGS, { ...d, cache_max_mb: '500' })).toEqual({ cache_max_mb: 500 })
    expect(pacingErrors({ ...d, cache_max_mb: '-1' }).cache_max_mb).toMatch(/between 0 and/)
    expect(pacingErrors({ ...d, cache_max_mb: '1.5' }).cache_max_mb).toBe('Enter a whole number.')
  })

  it('checks ranges and max >= min', () => {
    const d = draftFrom(SETTINGS)
    expect(pacingErrors(d)).toEqual({})
    expect(pacingErrors({ ...d, pace_max_delay: '2' })).toEqual({ pace_max_delay: 'Must be at least the min.' })
    expect(pacingErrors({ ...d, pace_min_delay: '1' })).toEqual({ pace_min_delay: 'Must be between 3 and 60.' })
    expect(pacingErrors({ ...d, max_concurrent: '' })).toEqual({ max_concurrent: 'Enter a number.' })
    expect(pacingErrors({ ...d, max_retries: '1.5' })).toEqual({ max_retries: 'Enter a whole number.' })
    expect(pacingErrors({ ...d, session_break_max_requests: '5' })).toEqual({
      session_break_max_requests: 'Must be at least the min.',
    })
  })

  it('checks one field on its own, as the New chapters interval does', () => {
    expect(fieldProblem(CHECK_FIELD, '12')).toBeNull()
    expect(fieldProblem(CHECK_FIELD, '0')).toBeNull()
    expect(fieldProblem(CHECK_FIELD, '')).toBe('Enter a number.')
    expect(fieldProblem(CHECK_FIELD, '169')).toBe('Must be between 0 and 168.')
    expect(fieldProblem(CHECK_FIELD, '1.5')).toBe('Enter a whole number.')
  })

  it('keeps the check interval and auto-import out of the Timing & cache form', () => {
    const d = draftFrom(SETTINGS) as Record<string, unknown>
    expect(d).not.toHaveProperty('check_interval_hours')
    expect(d).not.toHaveProperty('auto_queue_new_chapters')
    expect(Object.keys(d).filter((k) => k !== 'cache_mode' && !['demo_source_enabled', 'extraction_diagnostics'].includes(k))).toHaveLength(9)
  })

  it('writes a profile version line', () => {
    expect(profileLine({ version: 3, kind: 'novel', status: 'active', origin: 'ai', failures: 2, last_failure_reason: 'empty' }))
      .toBe('v3 · novel · active · from ai · 2 failures (empty)')
  })
})

describe('seriesView (the job id is per source, so it may hold another series)', () => {
  const open = { source: 'alpha', series_id: 'B', title: 'B' }
  const result = (series_id: string) => ({ kind: 'series' as const, source: 'alpha', series_id, info: null, chapters: [] })
  const job = (over: Partial<SeriesJobLike>): SeriesJobLike => ({
    status: 'idle', result: null, error: null, startedHere: true, startError: null, ...over,
  })

  it('shows a finished result only for the open series', () => {
    expect(seriesView(open, job({ status: 'done', result: result('B') }), 'sources_series_alpha').result?.series_id).toBe('B')
    expect(seriesView(open, job({ status: 'done', result: result('A') }), 'sources_series_alpha')).toMatchObject({
      status: 'idle', result: null,
    })
    expect(seriesView({ ...open, source: 'beta' }, job({ status: 'done', result: result('B') }), 'sources_series_beta').status)
      .toBe('idle')
  })

  it('a 409 for this job means another series is loading', () => {
    const conflict = new ApiError(409, { code: 'conflict', message: 'x', details: { job_id: 'sources_series_alpha' } })
    expect(seriesView(open, job({ status: 'done', result: result('A'), startError: conflict }), 'sources_series_alpha'))
      .toEqual({ status: 'idle', result: null, error: null, busyOther: true })
  })

  it('ignores a failure found on mount, keeps one started here', () => {
    const err = new ApiError(503, { code: 'x', message: 'x' })
    expect(seriesView(open, job({ status: 'error', error: err, startedHere: false }), 'sources_series_alpha').status).toBe('idle')
    expect(seriesView(open, job({ status: 'error', error: err }), 'sources_series_alpha').error).toBe(err)
    expect(seriesView(null, job({ status: 'running' }), null).status).toBe('idle')
    expect(seriesView(open, job({ status: 'running' }), 'sources_series_alpha').status).toBe('running')
  })

  it('a running run for another series (found on load) is busyOther, not shown as loading', () => {
    const other = { source: 'alpha', series_id: 'A' }
    expect(seriesView(open, job({ status: 'running', runningFor: other }), 'sources_series_alpha'))
      .toEqual({ status: 'idle', result: null, error: null, busyOther: true })
    expect(seriesView(open, job({ status: 'running', runningFor: { source: 'alpha', series_id: 'B' } }), 'sources_series_alpha'))
      .toEqual({ status: 'running', result: null, error: null, busyOther: false })
    expect(seriesView(open, job({ status: 'running', runningFor: null }), 'sources_series_alpha').status).toBe('running')
  })

  it('links only http(s)', () => {
    expect(seriesSafeHref('https://a.example/x')).toBe('https://a.example/x')
    expect(seriesSafeHref('javascript:alert(1)')).toBeNull()
    expect(seriesSafeHref(null)).toBeNull()
  })
})

describe('seriesLinks', () => {
  const base = {
    title: 'T', url: null, cover_url: null, authors: [], description: null, genres: [],
    status: null, content_type: null, language: null,
  }
  it('keeps http(s) links, labels empty ones with the URL, drops anything else', () => {
    expect(seriesLinks({
      ...base,
      links: [
        { label: '百度网盘 (Baidu Pan)', url: 'https://pan.baidu.com/s/1abc', password: 'roh1' },
        { label: '', url: 'https://wwasa.lanzoue.com/b0188mxnyb', password: '' },
        { label: 'bad', url: 'javascript:alert(1)', password: '' },
      ],
    })).toEqual([
      { label: '百度网盘 (Baidu Pan)', url: 'https://pan.baidu.com/s/1abc', password: 'roh1' },
      { label: 'https://wwasa.lanzoue.com/b0188mxnyb', url: 'https://wwasa.lanzoue.com/b0188mxnyb', password: '' },
    ])
  })
  it('is empty without links or info', () => {
    expect(seriesLinks({ ...base })).toEqual([])
    expect(seriesLinks(null)).toEqual([])
  })
})

describe('paceHelp', () => {
  it('stays quiet for an unvetted site: the Fast sentence is shown once above the table', () => {
    expect(paceHelp(src('a'))).toBe('')
    expect(FAST_NOTE).toBe("Fast is only available for sites whose rules we've checked.")
  })
  it('explains Gentle in one line', () => {
    expect(paceHelp(src('a', { pace: 'careful' }))).toMatch(/^Gentle/)
  })
  it('reports an automatic slowdown first', () => {
    expect(paceHelp(src('a', { slowed_down: true, pace: 'careful' }))).toMatch(/^Slowed down/)
  })
  it('names the three rules Gentle, Standard and Fast, and marks an unavailable Fast', () => {
    expect(PACE_LABELS).toEqual({ careful: 'Gentle', normal: 'Standard', fast: 'Fast' })
    expect(paceOptionLabel('fast', false)).toBe('Fast (not available)')
    expect(paceOptionLabel('fast', true)).toBe('Fast')
    expect(paceOptionLabel('normal', false)).toBe('Standard')
  })
})

describe('extension-only marker', () => {
  const tiers = {
    STATIC_HTTP: { tested: true, ok: false, reason: 'EMPTY_SPA_SHELL', detail: null, at: 1 },
    USER_ASSISTED_BROWSER: { tested: false, ok: false, reason: null, detail: null, at: null },
  }
  const marked = { extension_only: true, extension_marked_at: Date.UTC(2026, 9, 8) / 1000, extension_works_without: false }

  it('shows the marker on the "You in a browser" line only', () => {
    expect(tierLines(tiers)).toEqual(['Static: failed (empty spa shell)', 'You in a browser: untested'])
    expect(tierLines(tiers, marked)).toEqual([
      'Static: failed (empty spa shell)',
      'You in a browser: works (marked by you, 2026-10-08)',
    ])
  })

  it('keeps a real result for that tier', () => {
    const tested = { ...tiers, USER_ASSISTED_BROWSER: { tested: true, ok: false, reason: 'TIMEOUT', detail: null, at: 1 } }
    expect(tierLines(tested, marked)[1]).toBe('You in a browser: failed (timeout)')
  })

  it('names the status and access method, until a test passes without the extension', () => {
    const d = { status: 'UNTESTED', access_method: null, ...marked } as never
    expect(sourceStatusLabel(d)).toBe('Extension only')
    expect(accessMethodLabel(d)).toBe('Browser extension')
    const worked = { status: 'VERIFIED', access_method: 'STATIC_HTTP', ...marked, extension_works_without: true } as never
    expect(sourceStatusLabel(worked)).toBe('Verified')
    expect(accessMethodLabel(worked)).toBe('Static http')
    expect(sourceStatusLabel({ status: 'UNTESTED', access_method: null } as never)).toBe('Untested')
  })

  it('formats the day in UTC', () => {
    expect(isoDay(Date.UTC(2026, 0, 2, 23, 59) / 1000)).toBe('2026-01-02')
  })
})

describe('excludedAfterBulkPick', () => {
  it('All unticks nothing and None unticks every searchable source', () => {
    expect(selectedSources(['a', 'b'], excludedAfterBulkPick(['a', 'b'], 'all'))).toEqual(['a', 'b'])
    expect(selectedSources(['a', 'b'], excludedAfterBulkPick(['a', 'b'], 'none'))).toEqual([])
  })
})

describe('groupSourcesByKindAndLanguage', () => {
  const src = (name: string, languages: string[], content_types: string[]) =>
    ({ name, display_name: name, languages, content_types }) as SourceSummary
  const list = [
    src('en-novel', ['en'], ['novel']),
    src('zh-novel', ['zh'], ['novel']),
    src('ko-comic', ['ko'], ['manhwa']),
    src('zh-audio', ['zh'], ['audio_drama']),
    src('zh-comic', ['zh'], ['manhua']),
    src('ja-comic', ['ja'], ['manga']),
    src('fr-comic', ['fr'], ['manga']),
  ]

  it('orders comics, novels and media, then languages inside each, from the metadata', () => {
    const groups = groupSourcesByKindAndLanguage(list)
    expect(groups.map((g) => g.label)).toEqual(['Comics', 'Novels', 'Audio and video'])
    expect(groups[0].languages.map((l) => [l.label, l.sources.map((s) => s.name)])).toEqual([
      ['Chinese', ['zh-comic']],
      ['Japanese', ['ja-comic']],
      ['Korean', ['ko-comic']],
      ['FR', ['fr-comic']],
    ])
    expect(groups[1].languages.map((l) => l.label)).toEqual(['Chinese', 'English'])
  })

  it('sorts a flat list the same way', () => {
    expect(sortSourcesByKindAndLanguage(list).map((s) => s.name)).toEqual([
      'zh-comic', 'ja-comic', 'ko-comic', 'fr-comic', 'zh-novel', 'en-novel', 'zh-audio',
    ])
  })
})

describe('until', () => {
  const now = 1_000_000
  const at = (seconds: number) => until(now + seconds, now * 1000)

  it('says how long to a coming check, and "soon" once it is due', () => {
    expect([at(-500), at(30), at(90), at(7200), at(3 * 86400)]).toEqual(['soon', 'soon', 'in 2 min', 'in 2 h', 'in 3 d'])
  })
})
