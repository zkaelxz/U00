// Hand-written mirrors of api/schemas/reader.py (Reader models).
import type { components } from '../api/generated/schema'

type Schemas = components['schemas']

export interface ReaderPage {
  html: string
  page: number
  page_count: number
  total_lines: number
  // The line each page starts at: a novel's pages start at its chapters.
  page_starts: number[]
}

export interface ReaderPageParams {
  page: number
  chapter_size: number
  theme: 'light' | 'sepia' | 'dark'
  font_size: number
  line_height: number
  // Omitted on phones: the page then uses the server default and the iframe's own width.
  max_width?: number
  font: string
  readings: boolean
  // Single lines with an edit button instead of joined paragraphs.
  edit?: boolean
  // Answer with the page that holds this line instead of `page`.
  line?: number
}

export type ReaderOverview = Schemas['ReaderOverview']

export type ReaderProgress = Schemas['ReaderProgress']

export type ReaderNotes = Schemas['ReaderNotes']

export type WatchBookmark = Schemas['WatchBookmark']

export type CaptionTrack = 'Source' | 'English' | 'Bilingual'

export type ReaderMediaAvailability = Schemas['ReaderMediaAvailability']
export type ReaderWatchPosition = Schemas['ReaderWatchPosition']
export type EarMarks = Schemas['EarMarks']
export type EarSide = Schemas['EarMark']['side']
export type EarMarksStarted = Schemas['EarMarksStarted']

// Every LLM request. An omitted engine means Claude on the server, or Ollama for an
// account without paid engines, so the page sends the chosen engine unless the
// engine is chosen for the viewer (hooks/useChosenForYou).
export interface ReaderEngineFields {
  engine?: string
  model?: string
}

export interface ReaderLookupRequest extends ReaderEngineFields {
  page: number
  chapter_size: number
  use_llm: boolean
}

export type ReaderLookupResult = Schemas['ReaderLookupResult']

export type StudyLine = Schemas['StudyLine']

export type ReaderVocabList = Schemas['ReaderVocabList']

export type ReaderRichExportResult = Schemas['ReaderRichExportResult']

export type ReaderAnswer = Schemas['ReaderAnswer']

export type ReaderAskAnswer = Schemas['ReaderAskAnswer']

export type ReaderRecap = Schemas['ReaderRecap']

export type ReaderRelationshipMap = Schemas['ReaderRelationshipMap']

export type ReaderWikiList = Schemas['ReaderWikiList']

export type ReaderWikiUpdateResult = Schemas['ReaderWikiUpdateResult']

export type ReaderWikiClearResult = Schemas['ReaderWikiClearResult']

export type ReaderChatTurn = Schemas['ReaderChatTurn']

// The rich sentence-card deck, fetched in JS so its headers can be read.
export interface RichDeckDownload {
  blob: Blob
  filename: string
  audioOmitted: boolean
  // Some cards lost their clip (ffmpeg failed or the time budget ran out).
  clipsMissing: boolean
  cardsCapped: number | null
}
