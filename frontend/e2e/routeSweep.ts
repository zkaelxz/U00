import type { Page } from '@playwright/test'

import type { Route } from '../src/router'
import { mockEditor } from './comicEditorMocks'
import { mockComic, pagePng } from './comicMocks'
import { mockJobsApi, pageJobs } from './jobsMenuMocks'
import { json } from './mockHelpers'
import { SERIES, SOURCE, mockSavedComics, newState } from './savedMangaMocks'
import { SILENT_SERIES, mockMoves, mockSources } from './sourcesMocks'

type Entry = { hash: string; mocks?: (page: Page) => Promise<unknown> }

const savedComics = (page: Page) => mockSavedComics(page, newState())
const chapter = `#/manga/${SOURCE}/${encodeURIComponent(SERIES)}`

async function trackedSeries(page: Page) {
  await mockMoves(page, await mockSources(page, { tracked: [SILENT_SERIES] }))
}

async function oneSeries(page: Page) {
  const row = { id: 9, name: 'Saga', is_private: false, owned_by_me: true, title_count: 2, glossary_term_count: 1 }
  const titles = [
    { id: 1, title_en: 'Saga Ep 1', title_zh: '传奇一', media_type: 'audio_drama', status: 'translated', episode_number: 1, line_count: 120 },
    { id: 2, title_en: 'Saga Ep 2 with a very long title that has to wrap on a phone screen', title_zh: null, media_type: 'novel', status: null, episode_number: 2, line_count: 1 },
  ]
  await page.route(/\/api\/series$/, (route) => json(route, { items: [row] }))
  await page.route(/\/api\/series\/9$/, (route) => json(route, { ...row, can_edit: true, has_instructions: true, character_count: 2, titles }))
}

// Another spec may have given the title its audio: the page would then have the PC work the marks out.
const noEarMarks = (page: Page) =>
  page.route(/\/api\/reader\/dramas\/3\/ear-marks$/, (route) => json(route, { drama_id: 3, state: 'unavailable', marks: [], one_sided: 0, total_lines: 0 }))

// The seeded novel has no lines of its own, and reading saves the reader's place.
async function novelWithLines(page: Page) {
  const place = { drama_id: 2, percent_complete: 44, last_page: 1, last_line_idx: 39 }
  const at = '**/api/reader/dramas/2'
  await page.route(`${at}/overview`, (route) => json(route, { ...place, length_display: '90 lines', line_count: 90 }))
  await page.route(`${at}/page?**`, (route) => json(route, { html: '', page: 1, page_count: 3, total_lines: 90, page_starts: [0, 40, 80] }))
  await page.route(`${at}/page.html?**`, (route) => route.fulfill({ contentType: 'text/html', body: '<p>She waited by the gate.</p>'.repeat(40) }))
  await page.route(`${at}/progress`, (route) => json(route, place))
}

async function onlineChapter(page: Page) {
  await page.route('**/api/sources/rawkuma/chapter-pages?**', (route) => json(route, { page_count: 2 }))
  await page.route('**/api/sources/rawkuma/page-image?**', (route) => route.fulfill({ contentType: 'image/png', body: pagePng(1, 600, 900, [], false) }))
}

// An address for every route in src/router.ts, for route-sweep.mobile.spec.ts. Titles 1 to 3 are the seeded library's.
// The type asks for every route name, so a new route fails `npm run lint` until it is added here.
export const ROUTE_SWEEP: Record<Route['name'], Entry> = {
  library: { hash: '#/' },
  'library-tools': { hash: '#/library-tools' },
  drama: { hash: '#/drama/1' },
  jobs: { hash: '#/jobs', mocks: (page) => mockJobsApi(page, pageJobs(), true) },
  settings: { hash: '#/settings' },
  admin: { hash: '#/admin' },
  diagnostics: { hash: '#/diagnostics' },
  benchmark: { hash: '#/benchmark' },
  translate: { hash: '#/translate' },
  'make-subtitles': { hash: '#/make-subtitles' },
  share: { hash: '#/share?url=https%3A%2F%2Fvideo.example%2Fwatch%3Fv%3D1' },
  sources: { hash: '#/sources', mocks: mockSources },
  'sources-manage': { hash: '#/sources/manage', mocks: mockSources },
  discover: { hash: '#/discover' },
  live: { hash: '#/live' },
  updates: { hash: '#/updates', mocks: trackedSeries },
  history: { hash: '#/history' },
  following: { hash: '#/following', mocks: trackedSeries },
  'online-history': { hash: '#/online-history' },
  'move-series': { hash: '#/move-series?source=alpha&series=a0', mocks: trackedSeries },
  series: { hash: '#/series/9', mocks: oneSeries },
  'series-list': { hash: '#/series', mocks: oneSeries },
  read: { hash: '#/read/2', mocks: novelWithLines },
  follow: { hash: '#/follow/1' },
  watch: { hash: '#/watch/3', mocks: noEarMarks },
  comic: { hash: '#/comic/7', mocks: mockComic },
  'comic-edit': { hash: '#/comic/7/edit?page=1', mocks: mockEditor },
  manga: { hash: '#/manga', mocks: savedComics },
  'manga-series': { hash: chapter, mocks: savedComics },
  'manga-read': { hash: `${chapter}/${encodeURIComponent('0001 Chapter 1')}`, mocks: savedComics },
  'source-read': { hash: '#/online/rawkuma/s1/c1', mocks: onlineChapter },
  help: { hash: '#/help' },
}
