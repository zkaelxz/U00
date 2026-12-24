// Reader API (/api/reader, route batch 2B). Reads need library.read, the page and
// exports lines.read, writes lines.edit; AI tools need jobs.start plus the engine
// check (paid engines need engines.paid) and answer 429 when busy.

import type { TranslateEngine } from '../types/translate'
import type {
  CaptionTrack,
  EarMarks,
  EarMarksStarted,
  ReaderAnswer,
  ReaderAskAnswer,
  ReaderChatTurn,
  ReaderEngineFields,
  ReaderLookupRequest,
  ReaderLookupResult,
  ReaderMediaAvailability,
  ReaderNotes,
  ReaderOverview,
  ReaderPage,
  ReaderPageParams,
  ReaderProgress,
  ReaderRecap,
  ReaderRelationshipMap,
  ReaderRichExportResult,
  ReaderVocabList,
  ReaderWatchPosition,
  ReaderWikiClearResult,
  ReaderWikiList,
  ReaderWikiUpdateResult,
  StudyLine,
  RichDeckDownload,
  WatchBookmark,
} from '../types/reader'
import { apiUrl, deleteJson, fetchBody, getJson, patchJson, postJson, queryOf, type Fetch } from './client'
import { dispositionFilename } from './export'

const root = (id: number) => `/api/reader/dramas/${id}`

function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const q = new URLSearchParams()
  for (const [k, v] of Object.entries(params)) if (v !== undefined && v !== null && v !== '') q.set(k, String(v))
  return queryOf(q)
}

// The counts only: the document itself is the iframe's own request (pageHtmlUrl),
// so the server builds the page once.
export function pagePath(id: number, p: ReaderPageParams): string {
  return `${root(id)}/page${query({ ...p, html: false })}`
}

/** The page as a document with its own Content-Security-Policy, for the sandboxed iframe's src. */
export function pageHtmlUrl(id: number, p: ReaderPageParams): string {
  return apiUrl(`${root(id)}/page.html${query({ ...p })}`)
}

interface WikiScope {
  up_to_line_idx?: number
  entry_type?: string
}

// Plain links: the browser downloads these (Content-Disposition: attachment).
export const captionUrl = (id: number, track: CaptionTrack | string) =>
  apiUrl(`${root(id)}/captions/${encodeURIComponent(track)}`)
export const vocabCsvUrl = (id: number) => apiUrl(`${root(id)}/vocab/export.csv`)
export const vocabApkgUrl = (id: number) => apiUrl(`${root(id)}/vocab/export.apkg`)
export const wikiMarkdownUrl = (id: number, scope: WikiScope = {}) =>
  apiUrl(`${root(id)}/wiki/export.md${query({ ...scope })}`)
// The engine ids the server's own _llm_engine rejects (translation-only).
// None are offered now; mirrors engine_backends.engine_registry.TRANSLATION_ONLY_ENGINES.
export const TRANSLATION_ONLY = new Set<string>()

// Engines that can answer Reader AI requests: configured, and not translation-only.
export function readerEngines(all: TranslateEngine[]): TranslateEngine[] {
  return all.filter((e) => e.key_configured && !TRANSLATION_ONLY.has(e.name))
}

// The Reader AI engines that cannot run yet; the picker lists them switched off with the reason.
export function readerEnginesOff(all: TranslateEngine[]): TranslateEngine[] {
  return all.filter((e) => !e.key_configured && !TRANSLATION_ONLY.has(e.name))
}

// The sentence-card deck is fetched rather than linked so the page can read
// X-Audio-Omitted (no media.stream: text-only deck), X-Clips-Missing and X-Cards-Capped.
export async function downloadRichDeck(id: number, fetchImpl?: Fetch): Promise<RichDeckDownload> {
  const resp = await fetchBody(
    `${root(id)}/vocab/export.apkg?rich=true`,
    { headers: { Accept: 'application/octet-stream, application/json' } },
    async (r) => r,
    fetchImpl,
  )
  const capped = resp.headers.get('X-Cards-Capped')
  return {
    blob: await resp.blob(),
    filename: dispositionFilename(resp.headers.get('Content-Disposition')) ?? `drama_${id}_vocab_sentence.apkg`,
    audioOmitted: resp.headers.get('X-Audio-Omitted') === 'true',
    clipsMissing: resp.headers.get('X-Clips-Missing') === 'true',
    cardsCapped: capped && /^\d+$/.test(capped) ? Number(capped) : null,
  }
}

export const readerApi = {
  page: (id: number, p: ReaderPageParams, f?: Fetch) => getJson<ReaderPage>(pagePath(id, p), f),
  lineStudy: (id: number, lineId: number, f?: Fetch) => getJson<StudyLine>(`${root(id)}/lines/${lineId}/study`, f),
  overview: (id: number, f?: Fetch) => getJson<ReaderOverview>(`${root(id)}/overview`, f),
  /** `at_ms`: when the reader was on this page; the server keeps a newer place it already has. */
  saveProgress: (id: number, page: number, chapter_size: number, at_ms: number, f?: Fetch) =>
    postJson<ReaderProgress>(`${root(id)}/progress`, { page, chapter_size, at_ms, sent_at_ms: Date.now() }, f),
  notes: (id: number, f?: Fetch) => getJson<ReaderNotes>(`${root(id)}/notes`, f),
  saveNotes: (id: number, notes: string, f?: Fetch) => postJson<ReaderNotes>(`${root(id)}/notes`, { notes }, f),
  bookmarks: (id: number, f?: Fetch) => getJson<{ bookmarks: WatchBookmark[] }>(`${root(id)}/bookmarks`, f),
  addBookmark: (id: number, at_seconds: number, note = '', f?: Fetch) =>
    postJson<WatchBookmark>(`${root(id)}/bookmarks`, { at_seconds, note }, f),
  setBookmarkNote: (id: number, bookmarkId: number, note: string, f?: Fetch) =>
    patchJson<WatchBookmark>(`${root(id)}/bookmarks/${bookmarkId}`, { note }, f),
  deleteBookmark: (id: number, bookmarkId: number, f?: Fetch) => deleteJson<{ id: number }>(`${root(id)}/bookmarks/${bookmarkId}`, f),
  media: (id: number, f?: Fetch) => getJson<ReaderMediaAvailability>(`${root(id)}/media`, f),
  /** Where this account stopped playing the title, on any device. */
  watchPosition: (id: number, f?: Fetch) => getJson<ReaderWatchPosition>(`${root(id)}/watch-position`, f),
  saveWatchPosition: (id: number, seconds: number, at_ms: number, f?: Fetch) =>
    postJson<ReaderWatchPosition>(`${root(id)}/watch-position`, { seconds, at_ms, sent_at_ms: Date.now() }, f),
  /** Lines heard mostly in one ear of a stereo title. */
  earMarks: (id: number, f?: Fetch) => getJson<EarMarks>(`${root(id)}/ear-marks`, f),
  startEarMarks: (id: number, f?: Fetch) =>
    postJson<EarMarksStarted>(`${root(id)}/ear-marks`, {}, f),
  lookup: (id: number, body: ReaderLookupRequest, f?: Fetch) =>
    postJson<ReaderLookupResult>(`${root(id)}/lookup`, body, f),
  vocab: (id: number, f?: Fetch) => getJson<ReaderVocabList>(`${root(id)}/vocab`, f),
  queueRich: (id: number, words: string[], queued = true, f?: Fetch) =>
    postJson<ReaderRichExportResult>(`${root(id)}/vocab/rich`, { words, queued }, f),
  who: (id: number, body: ReaderEngineFields & { name: string; up_to_line_idx?: number }, f?: Fetch) =>
    postJson<ReaderAnswer>(`${root(id)}/story/who`, body, f),
  explain: (id: number, body: ReaderEngineFields & { phrase: string; up_to_line_idx?: number }, f?: Fetch) =>
    postJson<ReaderAnswer>(`${root(id)}/story/explain`, body, f),
  recap: (id: number, body: ReaderEngineFields & { page: number; chapter_size: number }, f?: Fetch) =>
    postJson<ReaderRecap>(`${root(id)}/story/recap`, body, f),
  relationships: (id: number, body: ReaderEngineFields & { up_to_line_idx?: number }, f?: Fetch) =>
    postJson<ReaderRelationshipMap>(`${root(id)}/story/relationships`, body, f),
  wiki: (id: number, scope: WikiScope = {}, f?: Fetch) =>
    getJson<ReaderWikiList>(`${root(id)}/wiki${query({ ...scope })}`, f),
  updateWiki: (
    id: number,
    body: ReaderEngineFields & { up_to_line_idx?: number; from_line_idx: number },
    f?: Fetch,
  ) => postJson<ReaderWikiUpdateResult>(`${root(id)}/wiki/update`, body, f),
  clearWiki: (id: number, f?: Fetch) => postJson<ReaderWikiClearResult>(`${root(id)}/wiki/clear`, { confirm: true }, f),
  ask: (id: number, body: ReaderEngineFields & { question: string; chat_history: ReaderChatTurn[] }, f?: Fetch) =>
    postJson<ReaderAskAnswer>(`${root(id)}/ask`, body, f),
}
