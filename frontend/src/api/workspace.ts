import type {
  AsrAdviceNote,
  AsrAdviceRequest,
  CompareApplyRequest,
  CompareApplyResult,
  CompareEstimate,
  CompareFlagResult,
  CompareEstimateRequest,
  CompareOptions,
  CompareResult,
  CompareRunRequest,
  CompareRunResult,
  RetimeApplyRequest,
  RetimeApplyResult,
  RetimeResult,
  RetimeRunRequest,
  DiarizationConfig,
  JobStarted,
  LncrawlImportRequest,
  LncrawlStatus,
  MediaStatus,
  MediaUploadResult,
  NovelAttachResult,
  NovelChaptersAdded,
  NovelMode,
  NovelStatus,
  GapAddLinesRequest,
  GapAddLinesResult,
  TalkOverAddResult,
  RetranscribeApplyRequest,
  RetranscribeApplyResult,
  RetranscribeLineRequest,
  RetranscribeLineResult,
  RetranscribeManyApplyItem,
  RetranscribeManyApplyResult,
  RetranscribeManyRequest,
  RetranscribeManyResult,
  RetranscribeManyStarted,
  RetranscribeResult,
  TranscribeGaps,
  ClaudeReadEstimate,
  TranscribeConfig,
  TranscribeConfigUpdate,
  TranscribeRunRequest,
  UploadAndTranscribeResult,
  WorkflowProgress,
  TitleOverview,
} from '../types/workspace'
import { getJson, postJson, postMultipart, queryOf, uploadProgressFetch, type Fetch } from './client'
import { pcOnlyFetch } from './pcOnly'

export const getMediaStatus = (id: number, f?: Fetch) =>
  getJson<MediaStatus>(`/api/media/dramas/${id}/status`, f)

// confirmReplace: the drama already has audio/video (the server refuses with
// 422 reason "confirm_replace_audio" otherwise); the old file is kept.
export const uploadMedia = (
  id: number, file: File, confirmReplace: boolean, f?: Fetch,
  onProgress?: (sent: number, total: number) => void,
) => {
  const form = new FormData()
  form.append('file', file)
  if (confirmReplace) form.append('confirm_replace_audio', 'true')
  return postMultipart<MediaUploadResult>(`/api/media/dramas/${id}/upload`, form, f ?? (onProgress && uploadProgressFetch(onProgress)))
}

// Options travel as form fields (the endpoint takes Form(...), not JSON).
export const uploadAndTranscribe = (
  id: number,
  file: File,
  opts: TranscribeRunRequest,
  confirmReplace: boolean,
  f?: Fetch,
) => {
  const form = new FormData()
  form.append('file', file)
  if (confirmReplace) form.append('confirm_replace_audio', 'true')
  for (const [key, value] of Object.entries(opts)) {
    if (value !== undefined && value !== null) form.append(key, String(value))
  }
  return postMultipart<UploadAndTranscribeResult>(
    `/api/media/dramas/${id}/upload-and-transcribe`,
    form,
    f,
  )
}

export const getTranscribeConfig = (id: number, f?: Fetch) =>
  getJson<TranscribeConfig>(`/api/transcribe/dramas/${id}/config`, f)

export const updateTranscribeConfig = (id: number, update: TranscribeConfigUpdate, f?: Fetch) =>
  postJson<TranscribeConfig>(`/api/transcribe/dramas/${id}/config`, update, f)

export const getClaudeReadEstimate = (id: number, f?: Fetch) =>
  getJson<ClaudeReadEstimate>(`/api/transcribe/dramas/${id}/claude-read-estimate`, f)

export const getAsrAdvice = (req: AsrAdviceRequest, f?: Fetch) => {
  const query = new URLSearchParams()
  for (const [k, v] of Object.entries(req)) if (v !== null) query.set(k, String(v))
  return getJson<{ notes: AsrAdviceNote[] }>(`/api/transcribe/asr-advice?${query}`, f).then((r) => r.notes)
}

export const startTranscribe = (id: number, req: TranscribeRunRequest, f?: Fetch) =>
  postJson<JobStarted>(`/api/transcribe/dramas/${id}/run`, req, f)

// Speaker-count hints for a diarization run: an exact count, or a min/max
// range. The server rejects a count combined with a range.
interface SpeakerHints {
  expectedSpeakers?: number | null
  minSpeakers?: number | null
  maxSpeakers?: number | null
  // Replace hand-corrected speakers; the server also needs confirm.
  overwriteManual?: boolean
}

// Last run's speaker counts and the hand-corrected speaker count.
export const getDiarizationConfig = (id: number, f?: Fetch) =>
  getJson<DiarizationConfig>(`/api/diarization/dramas/${id}/config`, f)

export const startDiarization = (id: number, hints: SpeakerHints = {}, f?: Fetch) => {
  const params = new URLSearchParams()
  if (hints.expectedSpeakers != null) params.set('expected_speakers', String(hints.expectedSpeakers))
  if (hints.minSpeakers != null) params.set('min_speakers', String(hints.minSpeakers))
  if (hints.maxSpeakers != null) params.set('max_speakers', String(hints.maxSpeakers))
  if (hints.overwriteManual) {
    params.set('overwrite_manual', 'true')
    params.set('confirm', 'true')
  }
  return postJson<JobStarted>(`/api/diarization/dramas/${id}/run${queryOf(params)}`, undefined, f)
}

export const getNovelStatus = (id: number, f?: Fetch) =>
  getJson<NovelStatus>(`/api/novel/dramas/${id}/status`, f)

export const attachNovelText = (id: number, text: string, mode: NovelMode, f?: Fetch) =>
  postJson<NovelAttachResult>(`/api/novel/dramas/${id}/attach-text`, { text, mode }, f)

// `range`: 1-based, inclusive chapter numbers; either end may be left out.
export const attachNovelEpub = (
  id: number, file: File, mode: NovelMode, f?: Fetch, range: { from?: number; to?: number } = {},
) => {
  const form = new FormData()
  form.append('file', file)
  form.append('mode', mode)
  if (range.from) form.append('chapter_from', String(range.from))
  if (range.to) form.append('chapter_to', String(range.to))
  return postMultipart<NovelAttachResult>(`/api/novel/dramas/${id}/attach-epub`, form, f)
}

// The chapters imported in Sources (raw_novel_context.txt) become the narration text.
export const attachNovelFromSources = (id: number, mode: NovelMode, f?: Fetch) =>
  postJson<NovelAttachResult>(`/api/novel/dramas/${id}/attach-from-sources`, { mode }, f)

// Appends the saved chapters the translation text does not hold yet; 409 when it is not exactly the first saved chapters (edited, pasted, cut).
export const addChaptersFromSources = (id: number, fromChapter?: number, f?: Fetch) =>
  postJson<NovelChaptersAdded>(
    `/api/novel/dramas/${id}/add-chapters-from-sources`, fromChapter ? { from_chapter: fromChapter } : {}, f)

export const startNovelOcr = (
  id: number,
  files: File[],
  backend: string,
  mode: NovelMode,
  tesseractCmd?: string,
  f?: Fetch,
) => {
  const form = new FormData()
  for (const file of files) form.append('files', file)
  form.append('backend', backend)
  form.append('mode', mode)
  if (tesseractCmd?.trim()) form.append('tesseract_cmd', tesseractCmd.trim())
  return postMultipart<JobStarted>(`/api/novel/dramas/${id}/ocr-chapter`, form, f)
}

// The user-installed lightnovel-crawler program (PC only). The
// import runs as job lncrawl_{id}; poll it with getJob, cancel with cancelJob.
export const getLncrawlStatus = (f?: Fetch) => getJson<LncrawlStatus>('/api/novel/lncrawl', f)

export const lncrawlJobId = (id: number) => `lncrawl_${id}`

export const startLncrawlImport = (id: number, body: LncrawlImportRequest, f?: Fetch) =>
  postJson<JobStarted>(`/api/novel/dramas/${id}/lncrawl`, body, pcOnlyFetch(f))

// Parity R23: re-run Whisper on one line's audio window; the job
// proposes text without writing. Poll GET /api/jobs/{job_id} for status (its
// result carries only line_id), then read the proposal with getRetranscribeResult.
export const startRetranscribeLine = (
  id: number,
  lineId: number,
  req: RetranscribeLineRequest = {},
  f?: Fetch,
) => postJson<RetranscribeLineResult>(`/api/transcribe/dramas/${id}/lines/${lineId}/retranscribe`, req, f)

export const getRetranscribeResult = (id: number, lineId: number, f?: Fetch) =>
  getJson<RetranscribeResult>(`/api/transcribe/dramas/${id}/lines/${lineId}/retranscribe`, f)

// "Use this": writes exactly the proposal shown, only if the line still has
// expected_zh and the run is the one shown (409 otherwise).
export const applyRetranscribeLine = (id: number, lineId: number, req: RetranscribeApplyRequest, f?: Fetch) =>
  postJson<RetranscribeApplyResult>(`/api/transcribe/dramas/${id}/lines/${lineId}/retranscribe/apply`, req, f)

// Review > Re-transcribe selected: one job re-hears the ticked lines' windows and
// proposes text (GET result, raw); apply writes the chosen ones and clears their English.
const retranscribeLinesBase = (id: number) => `/api/transcribe/dramas/${id}/retranscribe-lines`

export const startRetranscribeLines = (id: number, req: RetranscribeManyRequest, f?: Fetch) =>
  postJson<RetranscribeManyStarted>(retranscribeLinesBase(id), req, f)

export const getRetranscribeLinesResult = (id: number, f?: Fetch) =>
  getJson<RetranscribeManyResult>(retranscribeLinesBase(id), f)

export const applyRetranscribeLines = (
  id: number,
  req: { job_id: string; items: RetranscribeManyApplyItem[] },
  f?: Fetch,
) => postJson<RetranscribeManyApplyResult>(`${retranscribeLinesBase(id)}/apply`, req, f)

// Stretches no line covers (from the saved lines; speech marked when the coverage check ran).
export const getTranscribeGaps = (id: number, signal?: AbortSignal, f: Fetch = fetch) =>
  getJson<TranscribeGaps>(`/api/transcribe/dramas/${id}/gaps`, (input, init) => f(input, { ...init, signal }))

export const addGapLines = (id: number, req: GapAddLinesRequest, f?: Fetch) =>
  postJson<GapAddLinesResult>(`/api/transcribe/dramas/${id}/gaps/add-lines`, req, f)

// Blank flagged lines where a second speaker talks over a line (from the saved speaker detection).
export const addTalkOverLines = (id: number, f?: Fetch) =>
  postJson<TalkOverAddResult>(`/api/transcribe/dramas/${id}/talk-over/add-lines`, undefined, f)

// Review > Compare transcription: re-hear chosen lines with other settings,
// proposals only (GET result), written per line by apply.
const compareBase = (id: number) => `/api/transcribe/dramas/${id}/compare-transcription`

export const getCompareOptions = (id: number, f?: Fetch) => getJson<CompareOptions>(`${compareBase(id)}/options`, f)

export const estimateCompare = (id: number, req: CompareEstimateRequest, f?: Fetch) =>
  postJson<CompareEstimate>(`${compareBase(id)}/estimate`, req, f)

export const startCompare = (id: number, req: CompareRunRequest, f?: Fetch) =>
  postJson<CompareRunResult>(`${compareBase(id)}/run`, req, f)

export const getCompareResult = (id: number, f?: Fetch) => getJson<CompareResult | null>(`${compareBase(id)}/result`, f)

export const flagCompareDisagreements = (id: number, jobId: string, f?: Fetch) =>
  postJson<CompareFlagResult>(`${compareBase(id)}/flag-disagreements`, { job_id: jobId }, f)

export const applyCompare = (id: number, req: CompareApplyRequest, f?: Fetch) =>
  postJson<CompareApplyResult>(`${compareBase(id)}/apply`, req, f)

// P16/P17: the drama's current stage and per-stage state for the stage bar.
export const getWorkflowProgress = (id: number, f?: Fetch) =>
  getJson<WorkflowProgress>(`/api/workflow/dramas/${id}/progress`, f)

export const getTitleOverview = (id: number, f?: Fetch) =>
  getJson<TitleOverview>(`/api/workflow/dramas/${id}/overview`, f)

// Review > Re-time with the Qwen3 aligner: new start/end for lines that already exist.
const retimeBase = (id: number) => `/api/transcribe/dramas/${id}/retime`

export const startRetime = (id: number, req: RetimeRunRequest, f?: Fetch) =>
  postJson<CompareRunResult>(`${retimeBase(id)}/run`, req, f)

export const getRetimeResult = (id: number, f?: Fetch) => getJson<RetimeResult>(`${retimeBase(id)}/result`, f)

export const applyRetime = (id: number, req: RetimeApplyRequest, f?: Fetch) =>
  postJson<RetimeApplyResult>(`${retimeBase(id)}/apply`, req, f)
