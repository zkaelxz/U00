// Hand-written mirrors of api/schemas/review.py (ReviewLines*, ReviewRecords*, Lines*,
// ReviewJob*). Identity is always the permanent line `id`; `idx` is display-only.
import type { components } from '../api/generated/schema'

type Schemas = components['schemas']

export type LineFilter = 'all' | 'flagged' | 'untranslated' | 'unreviewed' | 'shaky' | 'risk' | 'marked'

export type ReviewLine = Schemas['ReviewLinesLine']
export type ReviewLineIndexEntry = Schemas['ReviewLineIndexEntry']

// The person's own verdict on a line; "good" is Checked.
export type LineMark = 'wrong' | 'mixed'

export type ReviewLinesPage = Schemas['ReviewLinesPage']

// Lines flagged source_changed (source text changed after translation), in line order.
export interface SourceChanged {
  count: number
  line_ids: number[]
  // Those of them marked Checked: "Retranslate these" leaves them as they are.
  checked_count: number
}

export type EpisodeReviewedResult = Schemas['LinesEpisodeReviewedResult']

export interface KeepEnglishResult {
  cleared: number
  line_ids: number[]
  // Not this title's lines, or not flagged source_changed any more.
  skipped_ids: number[]
}

export interface FindReplaceRequest {
  find: string
  replace: string
  case_sensitive: boolean
  use_regex: boolean
  whole_word?: boolean
}

export interface ReviewMatch {
  id: number
  idx: number
  old_text: string
  new_text: string
}

export interface LinePatch {
  start?: number
  end?: number
  zh?: string
  en?: string
  speaker?: string
  sfx?: boolean
  // '' sets the drama's source language.
  lang?: string
  // Field -> the old value the client saw; a mismatch is a 409.
  expected?: Record<string, unknown>
}

// Exactly one of line_ids / speaker. lang null sets the drama's source language.
export type SetLanguageRequest = { lang: string | null } & ({ line_ids: number[] } | { speaker: string })

export interface SetLanguageResult {
  updated: number
  line_ids: number[]
  skipped_ids: number[]
}

export interface ApplyResult {
  applied: number
  stale: number
  applied_ids: number[]
  stale_ids: number[]
  // The Line history copy of the lines as they were before; null when nothing was written.
  history_id: number | null
}

export interface LineNoteCreate {
  line_id: number
  term: string
  note_type: string
  note: string
}

export interface ReviewNote {
  id: number
  drama_id: number
  line_id: number | null
  line_idx: number | null
  term: string | null
  note_type: string | null
  note: string | null
  created_at: string | null
}

export interface NoteDeleteResult {
  deleted: boolean
  note_id: number
}

export interface HistoryItem {
  id: number
  drama_id: number
  label: string | null
  created_at: string | null
}

export interface HistorySnapshotLine {
  id: number | null
  idx: number | null
  start: number | null
  end: number | null
  zh: string
  en: string
  speaker: string | null
  speaker_manual: boolean
  dub_filename: string | null
}

export interface HistorySnapshot extends HistoryItem {
  lines: HistorySnapshotLine[]
  // Current lines with a note or emotion tag that restoring this would remove (with them).
  lines_with_notes_removed?: number
  // Current lines whose flag, flag note, SFX mark or language restoring this changes.
  marks_changed_line_ids?: number[]
}

export interface VersionItem {
  id: number
  drama_id: number
  label: string | null
  engine: string
  model: string
  is_active: boolean
  created_at: string | null
}

export interface TmSuggestion {
  line_id: number | null
  line_idx: number
  zh: string
  en: string
  suggestion: string
  similarity: number
  exact: boolean
  entry_id: number
}

export type ReviewJobKind = 'consistency' | 'emotion' | 'notes' | 'flag' | 'fix-flagged'

// ReviewJobStart / EmotionJobStart / FixFlaggedJobStart: every field
// optional (server default).
export interface ReviewJobBody {
  engine?: string
  model?: string
  use_audio_cues?: boolean // emotion only; default: on when the drama has audio
  job_cost_cap_usd?: number // fix-flagged only
  // Parity R49: half price through Claude's/Gemini's batch API; results
  // arrive later. Not fix-flagged (the server refuses it there).
  bulk?: boolean
}

export type ReviewJobStarted = Schemas['ReviewJobStarted']

export type LineImprovement = Schemas['LineImprovement']

export type LineExplanation = Schemas['LineExplanation']

export type LineAlternatives = Schemas['LineAlternatives']

export type LineGrammar = Schemas['LineGrammar']

// Review parity R28: auto-shorten lines too long for their time slot.
export interface ShortenResult {
  shortened: number
  unchanged: number
  stale: number
  remaining: number
  snapshot_saved: boolean
  lines: { id: number; idx: number; before: string; after: string }[]
}

// Speakers offered for a line with none, most-supported first (nothing is applied).
export type SpeakerGuess = Schemas['ReviewSpeakerGuess']
export type LineSpeakerGuesses = Schemas['ReviewLineSpeakerGuesses']

// What previous/next steps to: flagged lines, unchecked translations, or lines still needing a speaker.
export type StepKind = 'flagged' | 'unreviewed' | 'no_speaker'

// Review parity R08: the nearest flagged line across pages (all null: none).
export interface FlaggedPosition {
  line_id: number | null
  idx: number | null
  page: number | null
  page_all: number | null
}

// ---- stored AI results and checks (ReviewRecords*, ReviewLines*) ----

// Not tied to one line: a source term translated more than one way.
export interface ConsistencyIssue {
  id: number
  term: string
  variants: string[]
  note: string
  created_at: string | null
}

// line_idx is the line's CURRENT position (the server joins on line id); the
// route returns no line id.
interface EmotionTag {
  line_idx: number
  emotion: string
  intensity: number | null
  note: string
}

export interface EmotionSummary {
  drama_id: number
  total: number
  by_emotion: Record<string, number>
  high_risk: number
  lines: EmotionTag[]
}

export interface Tendencies {
  drama_id: number
  scope: string
  tendencies: { total: number; shortened: number; expanded: number; rephrased: number; avg_word_delta: number }
  profile: {
    summary: string
    confidence: unknown
    preferences: string[]
    sample_count: number
    updated_at: string | null
  } | null
}

interface VersionDiff {
  idx: number
  zh: string
  left_en: string
  right_en: string
}

export interface VersionCompare {
  drama_id: number
  left: { id: number; label: string | null }
  right: { id: number; label: string | null }
  left_line_count: number
  diff_count: number
  diffs: VersionDiff[]
}

// Which fields are set depends on the list the entry is in.
export interface CoverageEntry {
  idx?: number | null
  id?: number | null
  start?: number | null
  end?: number | null
  duration?: number | null
  zh?: string | null
  char_count?: number | null
  note?: string | null
  after_idx?: number | null
  before_idx?: number | null
  after_id?: number | null
  before_id?: number | null
  gap_start?: number | null
  gap_end?: number | null
  gap_seconds?: number | null
}

export interface Coverage {
  long_lines: CoverageEntry[]
  large_gaps: CoverageEntry[]
  blank_zh: CoverageEntry[]
  blank_en: CoverageEntry[]
}

export interface PacingFlag {
  id: number | null
  idx: number
  issue: string
  severity?: number | null
  detail: string | null
}

export interface Pacing {
  flags: PacingFlag[]
  count: number
}

// debug_view.explain_line; list sections have variable row shapes.
export interface LineProvenance {
  line_id: number
  line_idx: number
  zh: string
  en: string
  speaker: string | null
  speaker_manual: boolean
  flag: string | null
  flag_reason: string | null
  flag_note: string | null
  translation_notes: unknown[]
  emotion: unknown
  edit_samples: unknown[]
  consistency_issues: unknown[]
  glossary_matches: unknown[]
  glossary_matches_note: string | null
  context_window_used: unknown
  context_window_note: string | null
  current_neighbors_before: unknown[]
  current_neighbors_after: unknown[]
  engine: string | null
  model: string | null
  engine_source: string | null
  prompt_version_note: string | null
}

export type LineWord = Schemas['ReviewLineWord']
export type LineWords = Schemas['ReviewLineWords']
export type RealignWordsStarted = Schemas['RealignWordsStarted']

export interface LineOriginalText {
  line_id: number
  idx: number
  current_zh: string
  has_raw_transcript: boolean
  original_text: string | null
  differs: boolean
}

// Review parity R39: POST /api/review/dramas/{id}/versions/{vid}/activate
export interface VersionActivateResult {
  drama_id: number
  version_id: number
  label: string
  activated: boolean
  lines_changed: number
  // Ids of lines edited after the server read them; they kept their English.
  conflicts: number[]
}

// Review parity R10: POST /api/lines/dramas/{id}/lines/{lid}/retry-blocked
export type BlockedRetryResult = Schemas['BlockedRetryResult']
