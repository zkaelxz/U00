import { useEffect, useRef, useState } from 'react'

import type { MovingSeries, OpenSeries } from './types/sources'
import { isSharedLink } from './shareTarget'
import { isLibraryToolsTab, type LibraryToolsTab } from './pages/libraryTools/libraryToolsTabs'
import { reviewToolsGroupForLink, type ReviewToolsGroup } from './pages/workspace/stages/review/reviewToolsTabs'
import { isManageTab, isSourcesTab, manageHref, sourcesHref, type ManageTab, type SourcesTab } from './pages/sources/manageTabs'
import { asMediaTab, type MediaTab } from './pages/workspace/mediaTabs'
import { isTranslateTab, type TranslateTab } from './pages/workspace/translateTabs'
import { tabOfCard } from './pages/settings/settingsIndex'
import { isBenchmarkTab, type BenchmarkTab } from './pages/benchmark/benchmarkTabs'
import { seriesTabFrom, type SeriesTab } from './pages/series/seriesModel'
import { GUIDE_ID, GUIDE_ID_MAX, HELP_QUERY_MAX } from './help/guideParse'
import { isDiagnosticsCard, isDiagnosticsTab, type DiagnosticsCard, type DiagnosticsTab } from './pages/diagnostics/diagnosticsTabs'

export const ADMIN_CARDS = ['people', 'activity', 'remote', 'address', 'uploads', 'pc-profiles', 'sharing'] as const
export type AdminCard = (typeof ADMIN_CARDS)[number]
const isAdminCard = (v: unknown): v is AdminCard => ADMIN_CARDS.includes(v as AdminCard)

export type Route =
  | { name: 'library' }
  // tab: "#/library-tools?tab=storage" opens that tab (the last one used is remembered otherwise).
  | { name: 'library-tools'; tab?: LibraryToolsTab }
  // stage null: no stage in the URL; the Workspace opens the drama's current stage.
  // focus: "#/drama/3/translate?focus=glossary" opens that Translate panel and scrolls to it;
  // "#/drama/3/review?focus=flagged" opens Review on its Flagged filter, "?focus=all" on All lines (Simple opens on its check queue).
  // find: "#/drama/3/review?find=Li%20Wei" opens Review with that text already searched; so does the title page, which can show Review's lines.
  // "?focus=source" opens Review with its Check source panel open.
  // tools: "#/drama/3/review?tools=problems" opens that group of the Review tools panel.
  // tab: "#/drama/3/source?tab=transcribe" opens that sub-tab of the Media stage;
  // "#/drama/3/translate?tab=glossary" that of the Translate stage.
  | { name: 'drama'; id: number; stage: string | null; focus?: DramaFocus; find?: string; tools?: ReviewToolsGroup; tab?: MediaTab | TranslateTab }
  // job: "#/jobs?job=transcribe_3" opens that job's details and scrolls to it.
  // view: "#/jobs?view=quick" opens the Quick read tab; "?view=attention" goes to the Needs attention card.
  | { name: 'jobs'; job?: string; view?: 'quick' | 'attention' }
  // section: "#/settings?section=developer-mode" (or "uploads") opens that card's fold and scrolls to it.
  // card: "#/settings?card=display" does the same for any card id in the settings index; an unknown id is dropped.
  | { name: 'settings'; section?: 'developer-mode' | 'uploads'; card?: string }
  // card: "#/admin?card=uploads" shows the pane holding that part of People and access and scrolls to it; an unknown id is dropped.
  // user: "#/admin?card=people&user=3" also opens that person's row (Settings > Costs' Change on a limit).
  | { name: 'admin'; card?: AdminCard; user?: number }
  // card: "#/diagnostics?card=ports" opens the tab that holds that card and scrolls to it;
  // tab alone opens that tab. install=transcription (Before-you-run) lands on the Packages card.
  // pkg: with card=packages, "&package=audio-separator" scrolls to that package and picks it.
  | { name: 'diagnostics'; tab?: DiagnosticsTab; card?: DiagnosticsCard; pkg?: string }
  // compare: the raw "engine:model,engine:model" value of ?compare= (Model
  // health's "Compare in Benchmark Lab"; pages/benchmark/benchmarkForm.ts reads it).
  // tab: "#/benchmark?tab=runs" opens that tab (the last one used is remembered otherwise).
  | { name: 'benchmark'; compare?: string; tab?: BenchmarkTab }
  | { name: 'translate' }
  // url: "#/make-subtitles?url=<link>" (the share picker's Subtitle video) fills the Add box's link.
  | { name: 'make-subtitles'; url?: string }
  // The share picker: what to do with a link shared to Baihe ("#/share?url=<link>").
  | { name: 'share'; url?: string }
  // tab: "#/sources?tab=manage" opens Sites; no tab opens the source list.
  // url: "#/sources?url=<link>" (the installed app's Share to Baihe) fills Browse's box.
  // open: "#/sources?source=mh&series=12&title=Name" opens that series' chapter list (the Updates page's New chapters rows).
  // q: "#/sources?q=Name" (the Add page hands a typed name over) fills the search box and runs it.
  | { name: 'sources'; tab?: SourcesTab; url?: string; open?: OpenSeries; q?: string }
  // The old Manage sources page, kept as a deep link: it opens the Sites tab of Browse and
  // scrolls to the area named by "?tab=network".
  | { name: 'sources-manage'; tab?: ManageTab }
  // url: "#/live?url=<link>" (the share picker's Start Live) fills the stream address.
  // follow: "#/live?follow=<id>" (a bell alert) opens Live with that followed channel picked.
  | { name: 'live'; url?: string; follow?: number }
  // Everything new in one list: new chapters and followed channels that are live or scheduled.
  | { name: 'updates' }
  // Every title you opened, newest first (the menu item under Updates).
  | { name: 'history' }
  | { name: 'following' }
  // Chapters read on this phone from Online, newest first.
  | { name: 'online-history' }
  // "#/move-series?source=site&series=12": find a tracked series on another site and move it there.
  // With kind=saved the two names are the folders of a saved series.
  | ({ name: 'move-series' } & MovingSeries)
  // tab: "#/series/3?tab=glossary" opens that tab of a series' page.
  | { name: 'series'; id: number; tab?: SeriesTab }
  // "#/series": every series as a folder, each opening its Series page; once any series has a
  // streamer, the streamers come first. streamer: one streamer's series ("" for the series with none).
  | { name: 'series-list'; streamer?: string }
  // `line`: open the page that holds this line (a chapter's first line, a resume point).
  | { name: 'read'; id: number; page: number | null; line?: number }
  // "#/follow/3": a title's lines on their own clock, for audio played in another app.
  | { name: 'follow'; id: number }
  // "#/watch/3": the title's own sound or video with its lines following it.
  // `party` is a watch party's code, from a shared link: "#/watch/3?party=...".
  | { name: 'watch'; id: number; party?: string }
  | { name: 'comic'; id: number; page: number | null }
  // "#/comic/3/edit?page=2": the text-box editor for one page.
  | { name: 'comic-edit'; id: number; page: number | null }
  // Chapters saved as CBZ files: the list, one series, one chapter's pages.
  | { name: 'manga' }
  | { name: 'manga-series'; source: string; series: string }
  | { name: 'manga-read'; source: string; series: string; chapter: string; page: number | null }
  | { name: 'source-read'; source: string; series: string; chapter: string; page: number | null }
  // s: "#/help?s=subtitles/review-queue" opens that part of the user guide; no s lists the guide, searched for q if given.
  // title: the title that was open when Help was asked, so a section about a stage can lead back to it.
  | { name: 'help'; s?: string; title?: number; q?: string }

// A package key from diagnostics.OPTIONAL_DEPENDENCIES ("audio-separator", "pyannote.audio"): nothing else is read from a link.
const PACKAGE_KEY = /^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$/
// A job id as background_jobs makes them ("transcribe_3", "lines_glossary_12").
// A source's registry name, and the longest series id or title a link may carry.
const SOURCE_KEY = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,59}$/
const SERIES_ID_MAX = 300
const TITLE_MAX = 200
const FOLDER_NAME_MAX = 255
const SEARCH_NAME_MAX = 200
const JOB_KEY = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/
// A watch party code as the server makes it (secrets.token_urlsafe), so a pasted link cannot carry anything else.
const PARTY_CODE = /^[A-Za-z0-9_-]{8,32}$/

export type DramaFocus = 'glossary' | 'characters' | 'flagged' | 'compare' | 'all' | 'sourceLink' | 'voices' | 'source'

export const MAX_FIND_LENGTH = 200

export const DEFAULT_STAGE = 'source'

// Parses a location hash ("#/drama/3/review"). Unknown or malformed
// paths fall back to the library.
export function parseRoute(hash: string): Route {
  const [path, qs = ''] = hash.replace(/^#\/?/, '').split('?')
  const parts = path.split('/').filter(Boolean)
  const [head, a, b] = parts
  if (head === 'library-tools' && parts.length === 1) {
    const tab = new URLSearchParams(qs).get('tab')
    // Data folder used to be its own tab; old links land on Storage, where it is now the last fold.
    const wanted = tab === 'data' ? 'storage' : tab
    return isLibraryToolsTab(wanted) ? { name: 'library-tools', tab: wanted } : { name: 'library-tools' }
  }
  if (head === 'jobs' && parts.length === 1) {
    const q = new URLSearchParams(qs)
    const job = q.get('job')
    if (job && JOB_KEY.test(job)) return { name: 'jobs', job }
    const view = q.get('view')
    return view === 'quick' || view === 'attention' ? { name: 'jobs', view } : { name: 'jobs' }
  }
  if (head === 'settings' && parts.length === 1) {
    const q = new URLSearchParams(qs)
    const card = q.get('card')
    if (card && tabOfCard(card)) return { name: 'settings', card }
    const section = q.get('section')
    return section === 'developer-mode' || section === 'uploads'
      ? { name: 'settings', section }
      : { name: 'settings' }
  }
  if (head === 'admin' && parts.length === 1) {
    const q = new URLSearchParams(qs)
    const card = q.get('card')
    const user = Number(q.get('user'))
    if (card === 'people' && Number.isSafeInteger(user) && user > 0) return { name: 'admin', card, user }
    return isAdminCard(card) ? { name: 'admin', card } : { name: 'admin' }
  }
  if (head === 'diagnostics' && parts.length === 1) {
    const q = new URLSearchParams(qs)
    const card = q.get('card') ?? (q.get('install') === 'transcription' ? 'packages' : null)
    const tab = q.get('tab')
    const pkg = q.get('package')
    if (isDiagnosticsCard(card)) return { name: 'diagnostics', card, ...(card === 'packages' && pkg && PACKAGE_KEY.test(pkg) ? { pkg } : {}) }
    return isDiagnosticsTab(tab) ? { name: 'diagnostics', tab } : { name: 'diagnostics' }
  }
  if (head === 'benchmark' && parts.length === 1) {
    // Kept raw (still %-encoded) so a ":" or "," inside a model name can't be misread.
    const compare = qs.split('&').find((p) => p.startsWith('compare='))?.slice('compare='.length)
    const tab = new URLSearchParams(qs).get('tab')
    return {
      name: 'benchmark',
      ...(compare && compare.length <= 1000 ? { compare } : {}),
      ...(isBenchmarkTab(tab) ? { tab } : {}),
    }
  }
  if (head === 'translate' && parts.length === 1) return { name: 'translate' }
  if ((head === 'make-subtitles' || head === 'share' || head === 'live') && parts.length === 1) {
    const q = new URLSearchParams(qs)
    const url = q.get('url')
    const follow = q.get('follow')
    return {
      name: head,
      ...(url && isSharedLink(url) ? { url } : {}),
      ...(head === 'live' && follow && /^\d+$/.test(follow) && Number(follow) >= 1 ? { follow: Number(follow) } : {}),
    }
  }
  if (head === 'sources' && parts.length === 1) {
    const q = new URLSearchParams(qs)
    const tab = q.get('tab')
    const url = q.get('url')
    const source = q.get('source')
    const series = q.get('series')
    const title = q.get('title') ?? ''
    const name = q.get('q')?.trim().slice(0, SEARCH_NAME_MAX)
    const open = source && series && SOURCE_KEY.test(source) && series.length <= SERIES_ID_MAX
      ? { source, series_id: series, title: title.slice(0, TITLE_MAX) }
      : null
    // New chapters moved to Updates; old links and bookmarks still land somewhere useful.
    if (tab === 'new' && !url && !open) return { name: 'updates' }
    return { name: 'sources', ...(isSourcesTab(tab) ? { tab } : {}), ...(url && isSharedLink(url) ? { url } : {}), ...(open ? { open } : {}), ...(name ? { q: name } : {}) }
  }
  if (head === 'sources' && a === 'manage' && parts.length === 2) {
    const tab = new URLSearchParams(qs).get('tab')
    return isManageTab(tab) ? { name: 'sources-manage', tab } : { name: 'sources-manage' }
  }
  // Discover was removed; an old link or bookmark lands on Add.
  if (head === 'discover' && parts.length === 1) return { name: 'make-subtitles' }
  if (head === 'help' && parts.length === 1) {
    const q = new URLSearchParams(qs)
    const s = q.get('s')
    const title = q.get('title')
    const words = q.get('q')?.slice(0, HELP_QUERY_MAX)
    return {
      name: 'help',
      ...(words ? { q: words } : {}),
      ...(s && s.length <= GUIDE_ID_MAX && GUIDE_ID.test(s) ? { s } : {}),
      ...(title && /^\d+$/.test(title) && Number(title) >= 1 ? { title: Number(title) } : {}),
    }
  }
  if (head === 'updates' && parts.length === 1) return { name: 'updates' }
  if (head === 'history' && parts.length === 1) return { name: 'history' }
  if (head === 'following' && parts.length === 1) return { name: 'following' }
  if (head === 'online-history' && parts.length === 1) return { name: 'online-history' }
  if (head === 'move-series' && parts.length === 1) {
    const q = new URLSearchParams(qs)
    const source = q.get('source') ?? ''
    const series_id = q.get('series') ?? ''
    const kind = q.get('kind') === 'saved' ? 'saved' : 'tracked'
    const known = kind === 'saved' ? source.length <= FOLDER_NAME_MAX && series_id.length <= FOLDER_NAME_MAX : SOURCE_KEY.test(source) && series_id.length <= SERIES_ID_MAX
    return source && series_id && known ? { name: 'move-series', kind, source, series_id } : { name: 'library' }
  }
  // Sharing is a pane of People and access; its old address keeps working.
  if (head === 'sharing' && parts.length === 1) return { name: 'admin', card: 'sharing' }
  if (head === 'series' && parts.length === 1) {
    const streamer = new URLSearchParams(qs).get('streamer')
    return streamer === null || [...streamer].length > 1000 ? { name: 'series-list' } : { name: 'series-list', streamer }
  }
  if (head === 'series' && a && /^\d+$/.test(a) && Number(a) >= 1 && parts.length === 2) {
    const tab = seriesTabFrom(new URLSearchParams(qs).get('tab'))
    return tab ? { name: 'series', id: Number(a), tab } : { name: 'series', id: Number(a) }
  }
  if (head === 'watch' && a && /^\d+$/.test(a) && Number(a) >= 1 && parts.length === 2) {
    const party = new URLSearchParams(qs).get('party')
    return party && PARTY_CODE.test(party) ? { name: 'watch', id: Number(a), party } : { name: 'watch', id: Number(a) }
  }
  if (head === 'follow' && a && /^\d+$/.test(a) && Number(a) >= 1 && parts.length === 2) return { name: head, id: Number(a) }
  if ((head === 'read' || head === 'comic') && a && /^\d+$/.test(a) && Number(a) >= 1 && parts.length === 2) {
    // "#/read/3?page=2", "#/comic/3?page=2"; a missing or bad page means "resume where I left off".
    const q = new URLSearchParams(qs)
    const p = q.get('page')
    const page = p && /^\d+$/.test(p) && Number(p) >= 1 ? Number(p) : null
    const line = q.get('line')
    if (head === 'read' && page === null && line && /^\d+$/.test(line)) return { name: head, id: Number(a), page, line: Number(line) }
    return { name: head, id: Number(a), page }
  }
  if (head === 'comic' && a && /^\d+$/.test(a) && Number(a) >= 1 && parts.length === 3 && parts[2] === 'edit') {
    const p = new URLSearchParams(qs).get('page')
    return { name: 'comic-edit', id: Number(a), page: p && /^\d+$/.test(p) && Number(p) >= 1 ? Number(p) : null }
  }
  if (head === 'online') {
    // "#/online/<source>/<series>/<chapter>[?page=N]": a source's chapter read without importing it, each name %-encoded.
    let names: string[]
    try {
      names = parts.slice(1).map(decodeURIComponent)
    } catch {
      return { name: 'library' }
    }
    if (names.length !== 3 || names.some((n) => !n)) return { name: 'library' }
    const p = new URLSearchParams(qs).get('page')
    const page = p && /^\d+$/.test(p) && Number(p) >= 1 ? Number(p) : null
    return { name: 'source-read', source: names[0], series: names[1], chapter: names[2], page }
  }
  if (head === 'manga') {
    // "#/manga/<source>/<series>[/<chapter>][?page=N]", each name %-encoded.
    let names: string[]
    try {
      names = parts.slice(1).map(decodeURIComponent)
    } catch {
      return { name: 'library' }
    }
    if (names.some((n) => !n)) return { name: 'library' }
    if (names.length === 0) return { name: 'manga' }
    if (names.length === 2) return { name: 'manga-series', source: names[0], series: names[1] }
    if (names.length === 3) {
      const p = new URLSearchParams(qs).get('page')
      const page = p && /^\d+$/.test(p) && Number(p) >= 1 ? Number(p) : null
      return { name: 'manga-read', source: names[0], series: names[1], chapter: names[2], page }
    }
    return { name: 'library' }
  }
  if (head === 'drama' && a && /^\d+$/.test(a) && Number(a) >= 1 && parts.length <= 3) {
    let stage: string | null = null
    if (b) {
      try {
        stage = decodeURIComponent(b)
      } catch {
        return { name: 'library' }
      }
    }
    const q = new URLSearchParams(qs)
    const focus = q.get('focus')
    const tools = reviewToolsGroupForLink(q.get('tools'), focus)
    const tab = q.get('tab')
    const find = (q.get('find') ?? '').trim().slice(0, MAX_FIND_LENGTH)
    return {
      name: 'drama',
      id: Number(a),
      stage,
      ...(focus === 'glossary' || focus === 'characters' || focus === 'flagged' || focus === 'compare' || focus === 'all' || focus === 'sourceLink' || focus === 'voices' || focus === 'source' ? { focus } : {}),
      ...(find && (stage === 'review' || stage === null) ? { find } : {}),
      ...(tools ? { tools } : {}),
      ...(stage === 'translate' ? (isTranslateTab(tab) ? { tab } : {}) : asMediaTab(tab) ? { tab: asMediaTab(tab) as MediaTab } : {}),
    }
  }
  return { name: 'library' }
}

export function routeHref(r: Route): string {
  if (r.name === 'drama') {
    const base = r.stage === null ? `#/drama/${r.id}` : `#/drama/${r.id}/${encodeURIComponent(r.stage)}`
    const query = [r.focus && `focus=${r.focus}`, r.find && `find=${encodeURIComponent(r.find)}`, r.tools && `tools=${r.tools}`, r.tab && `tab=${r.tab}`].filter(Boolean).join('&')
    return query ? `${base}?${query}` : base
  }
  if (r.name === 'series-list') return r.streamer === undefined ? '#/series' : `#/series?streamer=${encodeURIComponent(r.streamer)}`
  if (r.name === 'series') return `#/series/${r.id}${r.tab ? `?tab=${r.tab}` : ''}`
  if (r.name === 'comic-edit') return `#/comic/${r.id}/edit${r.page ? `?page=${r.page}` : ''}`
  if (r.name === 'watch') return `#/watch/${r.id}${r.party ? `?party=${r.party}` : ''}`
  if (r.name === 'follow') return `#/follow/${r.id}`
  if (r.name === 'read' && !r.page && r.line !== undefined) return `#/read/${r.id}?line=${r.line}`
  if (r.name === 'read' || r.name === 'comic') return `#/${r.name}/${r.id}${r.page ? `?page=${r.page}` : ''}`
  if (r.name === 'manga-series') return `#/manga/${encodeURIComponent(r.source)}/${encodeURIComponent(r.series)}`
  if (r.name === 'manga-read') {
    const base = `#/manga/${[r.source, r.series, r.chapter].map(encodeURIComponent).join('/')}`
    return r.page ? `${base}?page=${r.page}` : base
  }
  if (r.name === 'source-read') {
    const base = `#/online/${[r.source, r.series, r.chapter].map(encodeURIComponent).join('/')}`
    return r.page ? `${base}?page=${r.page}` : base
  }
  if (r.name === 'move-series') return `#/move-series?${r.kind === 'saved' ? 'kind=saved&' : ''}source=${encodeURIComponent(r.source)}&series=${encodeURIComponent(r.series_id)}`
  if (r.name === 'library-tools' && r.tab) return `#/library-tools?tab=${r.tab}`
  if (r.name === 'diagnostics' && (r.card || r.tab)) {
    if (!r.card) return `#/diagnostics?tab=${r.tab}`
    return r.pkg && PACKAGE_KEY.test(r.pkg) ? `#/diagnostics?card=${r.card}&package=${encodeURIComponent(r.pkg)}` : `#/diagnostics?card=${r.card}`
  }
  if (r.name === 'sources-manage') return manageHref(r.tab)
  if (r.name === 'sources' && r.open) {
    const q = `source=${encodeURIComponent(r.open.source)}&series=${encodeURIComponent(r.open.series_id)}${r.open.title ? `&title=${encodeURIComponent(r.open.title.slice(0, TITLE_MAX))}` : ''}`
    return `#/sources?${q}`
  }
  if (r.name === 'sources' && r.q) return `#/sources?q=${encodeURIComponent(r.q.slice(0, SEARCH_NAME_MAX))}`
  if (r.name === 'sources' && r.tab) return sourcesHref(r.tab)
  if (r.name === 'live' && r.follow && !r.url) return `#/live?follow=${r.follow}`
  if ((r.name === 'make-subtitles' || r.name === 'share' || r.name === 'live' || r.name === 'sources') && r.url) return `#/${r.name}?url=${encodeURIComponent(r.url)}`
  if (r.name === 'jobs' && r.job) return `#/jobs?job=${encodeURIComponent(r.job)}`
  if (r.name === 'jobs' && r.view) return `#/jobs?view=${r.view}`
  if (r.name === 'admin' && r.card) return `#/admin?card=${r.card}${r.card === 'people' && r.user ? `&user=${r.user}` : ''}`
  if (r.name === 'settings' && r.card) return `#/settings?card=${encodeURIComponent(r.card)}`
  if (r.name === 'settings' && r.section) return `#/settings?section=${r.section}`
  if (r.name === 'help') {
    // The id is slugs joined by "/", which a query value may carry as written.
    const query = [r.s && `s=${r.s}`, r.title && `title=${r.title}`, r.q && `q=${encodeURIComponent(r.q.slice(0, HELP_QUERY_MAX))}`].filter(Boolean).join('&')
    return query ? `#/help?${query}` : '#/help'
  }
  if (r.name === 'benchmark') {
    const query = [r.compare && `compare=${r.compare}`, r.tab && `tab=${r.tab}`].filter(Boolean).join('&')
    return query ? `#/benchmark?${query}` : '#/benchmark'
  }
  return `#/${r.name}`
}

// True for a hash that names no screen: parseRoute shows the Library for it, but the address bar
// would keep the bad path, and a reload or a shared link would carry it on.
export function isUnknownRoute(hash: string): boolean {
  const parts = hash.replace(/^#\/?/, '').split('?')[0].split('/').filter(Boolean)
  return parts.length > 0 && parts[0] !== 'library' && parseRoute(hash).name === 'library'
}

// replaceState, not an assignment: no extra history entry, so Back doesn't land on the bad address again.
function readRoute(): Route {
  const { hash, pathname, search } = window.location
  if (isUnknownRoute(hash)) window.history.replaceState(null, '', `${pathname}${search}#/`)
  return parseRoute(window.location.hash)
}

export function useRoute(): Route {
  const [route, setRoute] = useState(readRoute)
  const seenHash = useRef(window.location.hash)
  useEffect(() => {
    const on = () => {
      seenHash.current = window.location.hash
      setRoute(readRoute())
    }
    window.addEventListener('hashchange', on)
    // The address can change between the render above and this subscription, with no event left to hear.
    if (window.location.hash !== seenHash.current) on()
    return () => window.removeEventListener('hashchange', on)
  }, [])
  return route
}
