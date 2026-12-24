import type {
  AddressTermChoice,
  AddressTerms,
  AddressTermsSaveResult,
  BulkCancelResult,
  BulkJobList,
  BulkResumeResult,
  CharacterEntry,
  CloneEngines,
  CharacterUpdate,
  EpisodeSummaryGenerated,
  EpisodeSummaryOptions,
  TopicChaptersState,
  EstimateParams,
  GlossaryAffectedParams,
  GlossaryAffectedPreview,
  GlossaryAffectedRunBody,
  GlossaryAffectedRunStarted,
  GlossaryCatalogues,
  GlossaryInstructions,
  InstructionsDraft,
  GlossaryBulkDeleteResult,
  GlossaryCopyTitleTermsResult,
  GlossaryTitleTerm,
  GlossaryImportBody,
  GlossaryImportResult,
  GlossaryInbox,
  GlossaryNameClusters,
  GlossaryTerm,
  WordReplacement,
  GlossaryTermUpsert,
  GlossaryVariants,
  NameConsistency,
  NameMark,
  NameReportStatus,
  RetryFailedBody,
  RetryFailedStarted,
  SpellingSuggestStatus,
  SourceChangedRunBody,
  SourceChangedRunStarted,
  TranslateErrorsDismissed,
  TranslatePresetBody,
  TranslatePresetUpdateBody,
  TranslatePresetSaved,
  TranslateRunConfig,
  TranslateRunEstimate,
  TranslateRunStartBody,
  TranslateRunStarted,
  VoiceBankEntry,
  TranslatePresetApplied,
  WorkflowTierApplied,
} from '../types/translateStage'
import type { JobCancelResult } from '../types/jobs'
import type { LibraryPreset, ProfileField } from '../types/library'
import type { TranslateEngine } from '../types/translate'
import { apiUrl, deleteJson, fetchBody, getJson, hasStatus, postJson, queryOf, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

export function buildEstimateQuery(p: EstimateParams): string {
  const q = new URLSearchParams()
  if (p.engine) q.set('engine', p.engine)
  if (p.model) q.set('model', p.model)
  if (p.force_retranslate) q.set('force_retranslate', 'true')
  if (p.keep_checked) q.set('keep_checked', 'true')
  if (p.reflect) q.set('reflect', 'true')
  if (p.bulk) q.set('bulk', 'true')
  if (p.job_cost_cap_usd !== undefined) q.set('job_cost_cap_usd', String(p.job_cost_cap_usd))
  if (p.batch_size !== undefined) q.set('batch_size', String(p.batch_size))
  for (const id of p.line_ids ?? []) q.append('line_ids', String(id))
  if (p.chapter_from !== undefined) q.set('chapter_from', String(p.chapter_from))
  if (p.chapter_to !== undefined) q.set('chapter_to', String(p.chapter_to))
  if (p.style_preset) q.set('style_preset', p.style_preset)
  return queryOf(q)
}

export const getTranslateConfig = (id: number, f?: Fetch) =>
  getJson<TranslateRunConfig>(`/api/translate-run/dramas/${id}/config`, f)
export const getTranslateEstimate = (id: number, p: EstimateParams, f?: Fetch) =>
  getJson<TranslateRunEstimate>(`/api/translate-run/dramas/${id}/estimate${buildEstimateQuery(p)}`, f)
export const startTranslateRun = (id: number, body: TranslateRunStartBody, f?: Fetch) =>
  postJson<TranslateRunStarted>(`/api/translate-run/dramas/${id}/run`, body, f)
export function buildGlossaryAffectedQuery(p: GlossaryAffectedParams): string {
  const q = new URLSearchParams()
  for (const id of p.term_ids ?? []) q.append('term_ids', String(id))
  if (p.engine) q.set('engine', p.engine)
  if (p.model) q.set('model', p.model)
  if (p.reflect) q.set('reflect', 'true')
  if (p.job_cost_cap_usd !== undefined) q.set('job_cost_cap_usd', String(p.job_cost_cap_usd))
  if (p.style_preset) q.set('style_preset', p.style_preset)
  if (p.batch_size !== undefined) q.set('batch_size', String(p.batch_size))
  return queryOf(q)
}
/** Read-only: no engine call, no change. */
export const getGlossaryAffected = (id: number, p: GlossaryAffectedParams, f?: Fetch) =>
  getJson<GlossaryAffectedPreview>(`/api/translate-run/dramas/${id}/glossary-affected${buildGlossaryAffectedQuery(p)}`, f)
/** 409 when the lines or glossary changed since the preview. */
export const startGlossaryAffectedRun = (id: number, body: GlossaryAffectedRunBody, f?: Fetch) =>
  postJson<GlossaryAffectedRunStarted>(`/api/translate-run/dramas/${id}/glossary-affected/run`, body, f)
/** Translates the given lines still flagged source_changed; 409 when none is. */
export const startSourceChangedRun = (id: number, body: SourceChangedRunBody, f?: Fetch) =>
  postJson<SourceChangedRunStarted>(`/api/translate-run/dramas/${id}/source-changed/run`, body, f)
/** Translates exactly the lines the last run failed on, with the form's engine. */
export const retryFailedLines = (id: number, body: RetryFailedBody, f?: Fetch) =>
  postJson<RetryFailedStarted>(`/api/translate-run/dramas/${id}/retry-failed/run`, body, f)
/** Redoes the lines flagged for a missing glossary name (or, with lineIds, exactly those lines) with the Settings stronger engine. */
export const redoGlossaryFlagged = (id: number, lineIds?: number[], f?: Fetch) =>
  postJson<RetryFailedStarted>(`/api/translate-run/dramas/${id}/glossary-flagged/run`, lineIds ? { line_ids: lineIds } : {}, f)
/** Redoes the lines flagged as not matching their source or as uncertain by the AI, with the Settings stronger engine. */
export const redoDoubtfulLines = (id: number, f?: Fetch) =>
  postJson<RetryFailedStarted>(`/api/translate-run/dramas/${id}/glossary-flagged/run`, { kind: 'doubtful' }, f)
export const getEpisodeSummaryOptions = (id: number, f?: Fetch) =>
  getJson<EpisodeSummaryOptions>(`/api/translate-run/dramas/${id}/episode-summary`, f)
/** Spends on the chosen engine; returns the text without saving it. */
export const generateEpisodeSummary = (id: number, engine: string, f?: Fetch) =>
  postJson<EpisodeSummaryGenerated>(`/api/translate-run/dramas/${id}/episode-summary/generate`, { engine }, f)
export const getTopicChapters = (id: number, f?: Fetch) =>
  getJson<TopicChaptersState>(`/api/translate-run/dramas/${id}/topic-chapters`, f)
/** Spends on the chosen engine and saves the chapters it makes over any earlier ones. */
export const generateTopicChapters = (id: number, engine: string, f?: Fetch) =>
  postJson<{ chapters: TopicChaptersState['chapters'] }>(`/api/translate-run/dramas/${id}/topic-chapters/generate`, { engine }, f)
export const clearTopicChapters = (id: number, f?: Fetch) =>
  postJson<{ chapters: [] }>(`/api/translate-run/dramas/${id}/topic-chapters`, { chapters: [] }, f)
export const topicChaptersTextUrl = (id: number) => apiUrl(`/api/export/dramas/${id}/chapters-text`)
export const applyWorkflowTier = (id: number, tier: string, f?: Fetch) =>
  postJson<WorkflowTierApplied>(`/api/translate-run/dramas/${id}/workflow-tier`, { tier }, f)
export const applyTranslatePreset = (id: number, presetId: number, f?: Fetch) =>
  postJson<TranslatePresetApplied>(`/api/translate-run/dramas/${id}/apply-preset`, { preset_id: presetId }, f)

// X01: clears only the last run's failed-batch record; lines are untouched.
export const dismissTranslateErrors = (id: number, f?: Fetch) =>
  postJson<TranslateErrorsDismissed>(`/api/translate-run/dramas/${id}/errors/dismiss`, {}, f)
export const saveTranslatePreset = (body: TranslatePresetBody, f?: Fetch) =>
  postJson<TranslatePresetSaved>('/api/translate-run/presets', body, f)
// Profile management (Library Tools). Editing replaces every field, so it is PC only like an overwrite.
export const updateTranslatePreset = (id: number, body: TranslatePresetUpdateBody, f?: Fetch) =>
  postJson<{ preset: LibraryPreset }>(`/api/translate-run/presets/${id}/update`, body, pcOnlyFetch(f))
export const setDefaultTranslatePreset = (id: number, isDefault: boolean, f?: Fetch) =>
  postJson<LibraryPreset>(`/api/translate-run/presets/${id}/default`, { is_default: isDefault }, f)
export const getProfileEditorFields = (f?: Fetch) =>
  getJson<{ engines: TranslateEngine[]; style_presets: { key: string; label: string }[]; fields: ProfileField[] }>(
    '/api/translate-run/profile-fields', f)
export const resumeBulkTranslations = (id: number, f?: Fetch) =>
  postJson<BulkResumeResult>(`/api/translate-run/dramas/${id}/bulk/resume`, {}, f)
export const listBulkTranslations = (id: number, f?: Fetch) =>
  getJson<BulkJobList>(`/api/translate-run/dramas/${id}/bulk`, f)
export const cancelBulkTranslation = (id: number, bulkJobId: number, f?: Fetch) =>
  postJson<BulkCancelResult>(`/api/translate-run/dramas/${id}/bulk/${bulkJobId}/cancel`, {}, f)

export const getGlossaryTerms = (id: number, f?: Fetch) =>
  getJson<GlossaryTerm[]>(`/api/glossary/dramas/${id}/terms`, f)
export const getWordReplacements = (id: number, f?: Fetch) =>
  getJson<WordReplacement[]>(`/api/glossary/dramas/${id}/word-replacements`, f)
export const saveWordReplacement = (id: number, body: { find_text: string; replace_text: string }, f?: Fetch) =>
  postJson<WordReplacement>(`/api/glossary/dramas/${id}/word-replacements`, body, f)
export const deleteWordReplacement = (id: number, replacementId: number, f?: Fetch) =>
  deleteJson<{ deleted: number[] }>(`/api/glossary/dramas/${id}/word-replacements/${replacementId}`, f)
export const saveGlossaryTerm = (id: number, term: GlossaryTermUpsert, f?: Fetch) =>
  postJson<GlossaryTerm>(`/api/glossary/dramas/${id}/terms`, term, f)
/** Saves a term from a form: null once saved. Adding one the glossary already has writes nothing and gives that term,
 * so the form can offer to open it. */
export async function saveOrFindGlossaryTerm(id: number, term: GlossaryTermUpsert, f?: Fetch): Promise<GlossaryTerm | null> {
  try {
    await saveGlossaryTerm(id, term, f)
    return null
  } catch (e) {
    const details = hasStatus(e, 409) ? (e.details as { reason?: unknown; term_id?: unknown } | null) : null
    const found = details?.reason === 'term_exists' ? (await getGlossaryTerms(id, f)).find((t) => t.id === details.term_id) : undefined
    if (!found) throw e
    return found
  }
}
/** Other spellings of `term` in the source lines (read-only, no engine, no cost). */
export const getGlossaryVariants = (id: number, term: string, f?: Fetch) =>
  getJson<GlossaryVariants>(`/api/glossary/dramas/${id}/variants?term=${encodeURIComponent(term)}`, f)
/** Names that recur under several sound-alike spellings (read-only, no engine, no cost). */
export const getAddressTerms = (id: number, f?: Fetch) =>
  getJson<AddressTerms>(`/api/glossary/dramas/${id}/address-terms`, f)
export const saveAddressTerms = (id: number, terms: AddressTermChoice[], f?: Fetch) =>
  postJson<AddressTermsSaveResult>(`/api/glossary/dramas/${id}/address-terms`, { terms }, f)
export const getGlossaryNameClusters = (id: number, f?: Fetch) =>
  getJson<GlossaryNameClusters>(`/api/glossary/dramas/${id}/name-clusters`, f)
/** Names the app found after translate runs, waiting for Add or Ignore. */
export const getGlossaryInbox = (id: number, f?: Fetch) =>
  getJson<GlossaryInbox>(`/api/glossary/dramas/${id}/inbox`, f)
export const acceptGlossaryInbox = (id: number, term: string, translation: string, f?: Fetch) =>
  postJson<GlossaryInbox>(`/api/glossary/dramas/${id}/inbox/accept`, { term, translation }, f)
export const rejectGlossaryInbox = (id: number, term: string, f?: Fetch) =>
  postJson<GlossaryInbox>(`/api/glossary/dramas/${id}/inbox/reject`, { term }, f)
export const restoreGlossaryInbox = (id: number, terms: string[], f?: Fetch) =>
  postJson<GlossaryInbox>(`/api/glossary/dramas/${id}/inbox/restore`, { terms }, f)
/** Deletes the named terms in one request (by id); ids no longer in the glossary come back in not_found. */
export const deleteGlossaryTerms = (id: number, termIds: number[], f?: Fetch) =>
  postJson<GlossaryBulkDeleteResult>(`/api/glossary/dramas/${id}/terms/bulk-delete`, { term_ids: termIds, confirm: true }, f)
/** The title's own terms while it is in a series (they win over the series' terms in a run). */
export const getTitleTerms = (id: number, f?: Fetch) =>
  getJson<GlossaryTitleTerm[]>(`/api/glossary/dramas/${id}/title-terms`, f)
/** Copies the title's own terms into its series; terms the series already has are skipped. */
export const copyTitleTermsToSeries = (id: number, f?: Fetch) =>
  postJson<GlossaryCopyTitleTermsResult>(`/api/glossary/dramas/${id}/terms/copy-title-terms`, {}, f)
export const importGlossary = (id: number, body: GlossaryImportBody, f?: Fetch) =>
  postJson<GlossaryImportResult>(`/api/glossary/dramas/${id}/import`, body, f)
/** A plain download link (Content-Disposition: attachment). */
export const glossaryCsvUrl = (id: number) => apiUrl(`/api/glossary/dramas/${id}/export.csv`)
export const glossaryJsonUrl = (id: number) => apiUrl(`/api/glossary/dramas/${id}/export.json`)
export const getGlossaryCatalogues = (f?: Fetch) =>
  getJson<GlossaryCatalogues>('/api/glossary/catalogues', f)
export const getInstructions = (id: number, f?: Fetch) =>
  getJson<GlossaryInstructions>(`/api/glossary/dramas/${id}/instructions`, f)
export const draftInstructions = (id: number, f?: Fetch) =>
  postJson<InstructionsDraft>(`/api/glossary/dramas/${id}/instructions/draft`, {}, f)
export const saveInstructions = (id: number, scope: 'project' | 'series', text: string, f?: Fetch) =>
  postJson<GlossaryInstructions>(`/api/glossary/dramas/${id}/instructions/${scope}`, { text }, f)

export const getCharacters = (id: number, f?: Fetch) =>
  getJson<CharacterEntry[]>(`/api/characters/dramas/${id}`, f)
export const saveCharacter = (id: number, update: CharacterUpdate, f?: Fetch) =>
  postJson<CharacterEntry>(`/api/characters/dramas/${id}/character`, update, f)
export const getCloneEngines = (id: number, f?: Fetch) =>
  getJson<CloneEngines>(`/api/characters/dramas/${id}/clone-engines`, f)
export const getVoiceBank = (f?: Fetch) => getJson<VoiceBankEntry[]>('/api/characters/voice-bank', f)
export const applyVoiceBankEntry = (id: number, speakerLabel: string, voiceBankId: number, f?: Fetch) =>
  postJson<CharacterEntry>(
    `/api/characters/dramas/${id}/voice-bank/apply`,
    { speaker_label: speakerLabel, voice_bank_id: voiceBankId },
    f,
  )

/** One model call (paid unless the engine is free) proposing how a known name may be spelled in the lines. */
export const startSpellingSuggestions = (id: number, termId: number, english: string, f?: Fetch) =>
  postJson<{ job_id: string; engine: string }>(`/api/glossary/dramas/${id}/spelling-suggestions`, { term_id: termId, english }, f)
export const getSpellingSuggestions = (id: number, f?: Fetch) =>
  getJson<SpellingSuggestStatus>(`/api/glossary/dramas/${id}/spelling-suggestions`, f)
export const cancelSpellingSuggestions = (id: number, runId: string, f?: Fetch) =>
  postJson<JobCancelResult>(`/api/glossary/dramas/${id}/spelling-suggestions/cancel`, { run_id: runId }, f)
/** Lines where the term's name is not rendered as `english` (read-only, no engine, no cost). */
export const getNameConsistency = (id: number, termId: number, english: string, f?: Fetch) =>
  getJson<NameConsistency>(
    `/api/glossary/dramas/${id}/name-consistency?term_id=${termId}&english=${encodeURIComponent(english)}`, f)

/** Starts the name check over every title the caller may see (read-only; one runs at a time). */
export const startNameReport = (f?: Fetch) => postJson<{ job_id: string }>('/api/glossary/name-report', {}, f)
export const getNameReport = (f?: Fetch) => getJson<NameReportStatus>('/api/glossary/name-report', f)
export const cancelNameReport = (f?: Fetch) => postJson<JobCancelResult>('/api/glossary/name-report/cancel', {}, f)
/** Marks a name group right, wrong or skip; "clear" removes the mark. */
export const markNameGroup = (key: string, mark: NameMark | 'clear', f?: Fetch) =>
  postJson<{ key: string; mark: NameMark | null }>('/api/glossary/name-report/marks', { key, mark }, f)
/** The unresolved groups as plain text (names, counts and example lines only). */
export const getNameReportText = (f?: Fetch) =>
  fetchBody('/api/glossary/name-report/export.md', {}, (r) => r.text(), f)
