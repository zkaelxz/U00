import { useEffect, useRef, useState, type MutableRefObject } from 'react'

import { uploadProgressFetch } from '../../../api/client'
import { analyzeMedia } from '../../../api/metadata'
import { getSettings } from '../../../api/settings'
import {
  getTranscribeConfig,
  startDiarization,
  startTranscribe,
  updateTranscribeConfig,
  uploadAndTranscribe,
} from '../../../api/workspace'
import { ErrorBanner } from '../../../components/ErrorBanner'
import { UploadProgress, type UploadSent } from '../../../components/UploadProgress'
import { Field } from '../../../components/Field'
import { Section } from '../../../components/Section'
import { Toggle } from '../../../components/Toggle'
import { buttonClass } from '../../../components/uiClasses'
import { parseRoute } from '../../../router'
import { AsrAdviceLine } from './AsrAdviceLine'
import { usePcOnly } from '../../../hooks/usePcOnly'
import { usePersistedState } from '../../../hooks/usePersistedState'
import { useReadiness } from '../../../hooks/useReadiness'
import type {
  MediaStatus,
  TranscribeConfig,
  TranscribeConfigUpdate,
  TranscribeRunRequest,
} from '../../../types/workspace'
import {
  advancedSummary,
  parseExpectedSpeakers,
  parseSpeakerHints,
  runChoicesUnsaved,
  runChoicesUpdate,
  runOptionProblem,
  runProblemFromError,
  validateConfig,
  DEFAULT_WHISPER_SIZE,
  whisperExclusionReason,
  whisperSizeChoices,
  type RunChoices,
  type RunField,
  type RunFieldProblem,
  whisperModelWarning,
} from '../sourceForm'
import { useDeveloperMode } from '../../../hooks/developerMode'
import { shellSwitch } from '../../../phoneShell'
import { GpuBanner } from '../../diagnostics/GpuBanner'
import { PreflightCard } from '../../preflight/PreflightCard'
import { NeedRows, type ListedNeed } from '../../readiness/NeedRows'
import { NeedsInstall } from '../../readiness/NeedsInstall'
import { QWEN3_BACKENDS, nemotronWillRun, whisperSizeCached, qwen3Warning, runBlockers, transcribeNeeds, usesLocalWhisper, type TranscribeNeedsForm } from '../../readiness/needs'
import { useSimple, useStage } from '../StageContext'
import type { MediaTab } from '../mediaTabs'
import { titleKind } from '../titleKind'
import { AutoTune } from './AutoTune'
import { MediaTabPanel } from './MediaTabPanel'
import { TranscribeAdvanced } from './TranscribeAdvanced'
import { useTranscribeForm } from './useTranscribeForm'
import { formFromConfig, toUpdate, withoutUntouchedSeparateVocals, withSeparateTouched, type ConfigForm } from './transcribeConfigForm'
import { NovelFilePanel } from './NovelFilePanel'
import { startAsNovel } from './novelSetup'
import { useNovelFilesVersion } from './novelFileEvents'
import { SpeakerDetectionNotice } from './SpeakerDetectionNotice'
import { CaptionSpeakers } from './CaptionSpeakers'
import { ClaudeReadField } from './ClaudeReadField'
import { MisheardNote } from './MisheardNote'
import { SpeechCoverage } from './SpeechCoverage'
import { mediaFileInputId, needsReplaceConfirm, replaceBoxId } from './stageBlockers'
import { withoutUntouchedBackend } from './transcribeBackendField'
import { longRunWarning, measuredRunSeconds, transcribeEstimate, whisperEstimateSeconds } from './transcribeEstimate'
import { promptFields } from './transcribePrompt'
import { replacementModel, runLine, runSettingsLine, startAtFields, whisperOnlyControlReason } from './transcribeRun'
import { StartAtField } from './StartAtField'
import './source.css'
import { useCancellableEffect } from '../../../hooks/useCancellableEffect'

// Tools was a tab of its own: an old link to it opens the Tools fold, also when the stage is already showing.
function linksToTools(dramaId: number): boolean {
  const hash = window.location.hash
  const r = parseRoute(hash)
  return r.name === 'drama' && r.id === dramaId && new URLSearchParams(hash.split('?')[1] ?? '').get('tab') === 'tools'
}

// The value stays the model name; the option leads with what the choice means and the name sits in muted text beside the picker.
const WHISPER_LABELS: Record<string, string> = {
  'large-v3': 'Most accurate (recommended)',
  'large-v3-turbo': 'Faster',
  'ja-1.5b': 'Japanese only: whisper-ja 1.5B, anime and games, opt-in, about 3 GB, needs a GPU',
  'kotoba-v2': 'Japanese only: kotoba-whisper v2.0, opt-in, about 1.5 GB, fast; line timing only',
  'breeze-asr-25': 'Chinese only: Breeze-ASR-25 (Taiwanese Mandarin), opt-in, about 3 GB',
  'thonburian-large-v3': 'Thai only: Thonburian, about 3 GB; line timing only',
}
// Breeze measured ahead of large-v3 on the hand-checked Chinese titles, and is the default for Chinese once downloaded,
// so on a Chinese title it takes the "recommended" wording and large-v3 loses it.
const ZH_WHISPER_LABELS: Record<string, string> = {
  'large-v3': 'Most accurate',
  'breeze-asr-25': 'Recommended for Chinese: Breeze-ASR-25 (Taiwanese Mandarin), about 3 GB',
}
// Thonburian measured ahead of large-v3 on the Thai stream test and is the default for Thai once downloaded.
const TH_WHISPER_LABELS: Record<string, string> = {
  'large-v3': 'All-language model',
  'thonburian-large-v3': 'Recommended for Thai: Thonburian, about 3 GB; line timing only',
}
// Download sizes, mirrored from services/transcribe_pipeline._MODEL_DOWNLOAD_SIZES for the two models the picker offers.
const WHISPER_DOWNLOAD: Record<string, string> = { 'large-v3': 'about 3 GB', 'large-v3-turbo': 'about 1.6 GB' }
function whisperModelHelp(size: string, notDownloaded: boolean, notUsed: string | null, replacement: string | null): string | undefined {
  if (notUsed) return `${notUsed}. This run will use ${replacement}.`
  const parts = [
    notDownloaded ? `This model will be downloaded on first use${WHISPER_DOWNLOAD[size] ? ` (${WHISPER_DOWNLOAD[size]})` : ''}.` : '',
    size === 'ja-1.5b' ? 'Its licence is not declared; use it for personal work.' : '',
    size === 'thonburian-large-v3' ? 'It writes text only: each line takes its times from where speech was detected, and long lines are cut by length.' : '',
    size === 'kotoba-v2' ? 'It gives line timing only. The Qwen3 forced aligner refines it when installed; otherwise the Whisper line times are kept and the job says so.' : '',
  ].filter(Boolean)
  return parts.length ? parts.join(' ') : undefined
}
const FIX_HIGHLIGHTED = 'Fix the highlighted option, then transcribe again.'
const LANGUAGE_NAMES: Record<string, string> = { zh: 'Chinese', ja: 'Japanese', ko: 'Korean', id: 'Indonesian', th: 'Thai' }
interface Props {
  // The selected Media sub-tab; the Transcribe and Tools panels stay mounted and hide when not selected.
  tab: MediaTab
  goTab: (tab: MediaTab) => void
  // Where the lines come from, as the picker on Add media last saved it (null until it changes).
  transcriptMode: string | null
  media: MediaStatus | null
  // A pre-checked file chosen in the media picker, or null.
  file: File | null
  // The picker's "Replace the current audio/video" box, sent with an upload of `file`.
  confirmReplace: boolean
  // The drama has audio/video and that box is not ticked yet.
  replaceUnconfirmed: boolean
  // The server refused the upload until replacing is confirmed.
  onReplaceRefused: () => void
  busy: boolean
  // False when the raw-novel upload is not shown here (no novel on this title).
  showRawNovel?: boolean
  // expectedSeconds: this PC's recorded speed applied to this media, when there is one.
  // sentFile: the run was started by uploading `file`.
  onJobStarted: (jobId: string, expectedSeconds?: number | null, sentFile?: boolean) => void
  // A run with a picked file failed: the server keeps an audio file it saved even when the run is refused.
  onSendFailed: () => void
  // Set to the Transcribe action, so the Source stage's Last run card can run it again with this form.
  retryRef?: MutableRefObject<(() => void) | null>
}

// The server's Developer Mode is PC-only and unreachable from a phone, so the phone app has its own switch for these fields.
function useDeveloperFields(): boolean {
  const serverMode = useDeveloperMode()
  return serverMode || shellSwitch('dev_fields_on')
}

export default function TranscribeStage({
  tab, goTab, transcriptMode, media, file, confirmReplace, replaceUnconfirmed, onReplaceRefused, busy, showRawNovel = true, onJobStarted, onSendFailed, retryRef,
}: Props) {
  const { dramaId, drama, refetchDrama } = useStage()
  const simple = useSimple()
  const developerMode = useDeveloperFields()
  const pc = usePcOnly()
  const { readiness, refresh: refreshReadiness } = useReadiness()
  // Nemotron takes no speaker count: its boxes are hidden, and a value typed earlier isn't sent.
  const speakerCountIgnored = nemotronWillRun(readiness)
  const [saved, setSaved] = useState(false)
  // The server does not say whether a title's options were ever saved, so remember a save here; options
  // that already differ from the defaults count as saved too. It only picks which fold opens first.
  const [savedBefore, setSavedBefore] = usePersistedState(`source.optionsSaved.${dramaId}`, false)
  const defaultLanguage = drama.source_language ?? 'zh'
  // Run-only: the title keeps its saved language until the run has heard which one it is.
  const [autoLanguage, setAutoLanguage] = useState(false)
  // Settings are not readable from away from the PC, so the run config's copy of the flag backs it up.
  const [settingsGpu, setUseGpu] = useState<boolean | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  // Set once the person has seen the long-run warning: the next Transcribe click goes through.
  const [longAsk, setLongAsk] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  // A refused option, shown on its own field instead of a generic banner.
  const [fieldProblem, setFieldProblem] = useState<RunFieldProblem | null>(null)
  const form = useTranscribeForm({
    dramaId, defaultLanguage, busy, onLoadError: setError,
    onResetStage: () => {
      setProblem(null)
      setFieldProblem(null)
    },
  })
  const {
    config, setConfig, cf, setCf, setSeparateTouched, language, setLanguage, script, setScript, transcriptText, setTranscriptText,
    runDiarize, setRunDiarize, speakers, minSpeakers, maxSpeakers, extraNames, override, diar,
    overwriteManual, setOverwriteManual, overwriteAck, setOverwriteAck, resetUndo, resetToDefaults,
  } = form
  const useGpu = settingsGpu ?? config?.use_gpu ?? null
  const panelRef = useRef<HTMLDivElement>(null)
  const [toolsLinked, setToolsLinked] = useState(() => (linksToTools(dramaId) ? 1 : 0))
  useEffect(() => {
    const onHash = () => { if (linksToTools(dramaId)) setToolsLinked((n) => n + 1) }
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
    // eslint-disable-next-line react-hooks/exhaustive-deps -- dramaId is fixed for the stage's life
  }, [])
  const transcriptRef = useRef<HTMLTextAreaElement>(null)
  // The stored media's length, for the time estimates (null = unknown).
  const [duration, setDuration] = useState<number | null>(null)
  useCancellableEffect((cancelled) => {
    getSettings().then(
      (s) => !cancelled() && setUseGpu(s.use_gpu),
      () => undefined, // the GPU note is informational; skip it if settings can't load
    )
  }, [])

  // The card installed Whisper: take the server's new answer without touching unsaved form edits.
  const reloadConfigWhenReady = (ok: boolean) => {
    if (!ok) return
    getTranscribeConfig(dramaId).then(
      (c) => setConfig((cur) => (cur ? { ...cur, whisper_installed: c.whisper_installed } : c)),
      () => undefined,
    )
  }

  // The raw novel feeds the automatic prompt: refresh only that, keeping unsaved form edits.
  const reloadAutoPrompt = () => {
    getTranscribeConfig(dramaId).then(
      (c) => setConfig((cur) => (cur ? { ...cur, auto_initial_prompt: c.auto_initial_prompt } : c)),
      () => undefined,
    )
  }

  // A raw novel saved from the Source stage's optional novel row changes the prompt too.
  const novelFilesVersion = useNovelFilesVersion()
  useEffect(() => {
    if (novelFilesVersion > 0 && !showRawNovel) reloadAutoPrompt()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [novelFilesVersion])

  // Open the folded sections around the flagged field and bring it into view.
  useEffect(() => {
    if (!fieldProblem) return
    const el = panelRef.current?.querySelector<HTMLElement>('[aria-invalid="true"]')
    // Only fields that are always in the DOM are flagged (runProblemFromError); a hidden one shows the banner text instead.
    if (!el) return
    for (let d = el.closest('details'); d; d = d.parentElement?.closest('details') ?? null) d.open = true
    el.scrollIntoView({ block: 'center' })
    el.focus()
  }, [fieldProblem])

  // Every flaggable field is in the Tools part of the Transcribe tab, so bring that tab forward for the focus below to land.
  const flag = (p: RunFieldProblem | null) => {
    setFieldProblem(p)
    if (p) goTab('transcribe')
  }
  // A refused run or save: name the option when the server's sentence does, else show the banner.
  const startingRef = useRef(false)
  const [starting, setStarting] = useState(false)
  const [sent, setSent] = useState<UploadSent | null>(null)
  const fail = (e: unknown) => {
    if (needsReplaceConfirm(e)) onReplaceRefused()
    const p = runProblemFromError(e)
    if (p) {
      setError(null)
      flag(p)
    } else setError(e)
  }
  const fieldError = (f: RunField) => (fieldProblem?.field === f ? fieldProblem.message : null)
  // The language picker above can leave a model behind that is not recommended for the new language;
  // the server would refuse the run, so switch to the default and say so.
  const [switchedNotice, setSwitchedNotice] = useState<string | null>(null)
  useEffect(() => {
    const reason = cf && whisperExclusionReason(config?.whisper_exclusions, cf.whisper_size, language)
    if (cf && reason) {
      setSwitchedNotice(`${reason} Switched to ${DEFAULT_WHISPER_SIZE}.`)
      setCf((s) => (s ? { ...s, whisper_size: DEFAULT_WHISPER_SIZE } : s))
    }
  }, [cf, setCf, config, language])

  const setC = <K extends keyof ConfigForm>(k: K, v: ConfigForm[K]) => {
    setSaved(false)
    setFieldProblem(null)
    if (k === 'whisper_size') setSwitchedNotice(null)
    if (k === 'separate_vocals_first') setSeparateTouched(true)
    setCf((s) => (s ? { ...s, [k]: v } : s))
  }

  // The picker on Add media saves its own change; until it changes, the saved config says.
  const mode = transcriptMode ?? config?.transcript_mode
  const haveTranscript = mode === 'have_transcript'
  // The summary leaves out sentence lines, so that switch is checked on its own.
  const optionsSaved = savedBefore || (!!config && (!!config.split_by_sentences || advancedSummary({ ...formFromConfig(config), prompt: '', source_language: language }, true) !== 'defaults'))
  const hasMedia = !!media && (media.has_audio || media.has_source_video)

  // ffprobe on the stored file (read-only); without it the captions say less.
  useEffect(() => {
    if (!hasMedia) return
    let cancelled = false
    analyzeMedia(dramaId).then(
      (a) => !cancelled && setDuration(a.duration_seconds > 0 ? a.duration_seconds : null),
      () => !cancelled && setDuration(null),
    )
    return () => {
      cancelled = true
    }
    // `media` is re-read after an upload or removal, so a replaced file is measured again.
  }, [dramaId, hasMedia, media])
  // What the primary button still needs, in words (empty = ready).
  const needed = !config || !media
    ? ''
    : !file && !hasMedia && !haveTranscript
      ? 'an audio or video file'
      : haveTranscript && !transcriptText.trim()
        ? 'the transcript text'
        : ''
  const [adopting, setAdopting] = useState(false)
  // Text with no audio is a novel to translate, not a transcript to line up.
  const asNovel = () => {
    setAdopting(true)
    startAsNovel(dramaId, transcriptText).then(
      () => {
        setError(null)
        setTranscriptText('')
        refetchDrama()
        goTab('add')
      },
      setError,
    ).finally(() => setAdopting(false))
  }
  // A staged file that Replace is not ticked for is not part of this run: the stored media is transcribed.
  const uploadFile = file && !replaceUnconfirmed ? file : null

  const formUpdate = (f: ConfigForm, c: TranscribeConfig) =>
    withoutUntouchedSeparateVocals(withoutUntouchedBackend(toUpdate(f), c.asr_backend_choice), c, form.separateTouched)
  // Validates the options; null means "ok" (problem is set otherwise).
  const checkConfig = (): TranscribeConfigUpdate | null => {
    if (!cf) return null
    const update = config ? formUpdate(cf, config) : toUpdate(cf)
    const bad = validateConfig(update)
    setProblem(bad)
    return bad ? null : update
  }

  const runChoices = (): RunChoices => ({ language, runDiarize, speakers, minSpeakers, maxSpeakers, extraNames, override })
  // The form's language and run choices go to the title with its options, so the Queue and other browsers repeat them.
  const withRunChoices = (update: TranscribeConfigUpdate) => withSeparateTouched({ ...update, ...runChoicesUpdate(runChoices(), script) }, form.separateTouched)
  const afterSave = (c: TranscribeConfig) => {
    setSaved(true)
    setSavedBefore(true)
    setConfig(c)
    // What the server kept is now the switch's state: a value it did not save follows the default again.
    setSeparateTouched(false)
    // The title's own language may have changed with this save.
    refetchDrama()
  }

  const runSettingsUnsaved = !!config && !!cf && (
    runChoicesUnsaved(runChoices(), script, config, defaultLanguage)
    || (() => {
      const update = formUpdate(cf, config)
      const savedOptions = toUpdate(formFromConfig(config))
      return (Object.keys(update) as (keyof TranscribeConfigUpdate)[]).some((k) => update[k] !== savedOptions[k])
    })()
  )

  const saveOptions = () => {
    const update = checkConfig()
    if (!update) return
    updateTranscribeConfig(dramaId, withRunChoices(update)).then(
      (c) => {
        setError(null)
        afterSave(c)
      },
      fail,
    )
  }

  // Builds the run body, or reports why it can't (returns null).
  const buildRequest = (): TranscribeRunRequest | null => {
    const expected = speakerCountIgnored ? undefined : parseExpectedSpeakers(speakers)
    if (expected === null) {
      setProblem('Expected speakers must be a whole number from 0 to 20.')
      return null
    }
    // The Min/Max range goes with speaker detection after transcribing too.
    const hints = runDiarize && !speakerCountIgnored ? parseSpeakerHints(speakers, minSpeakers, maxSpeakers) : null
    if (typeof hints === 'string') {
      setProblem(hints)
      return null
    }
    if (haveTranscript && !transcriptText.trim()) {
      setProblem('Paste the transcript first: this title transcribes from a transcript you supply.')
      return null
    }
    setProblem(null)
    setFieldProblem(null)
    return {
      source_language: language,
      ...(autoLanguage ? { detect_language: true } : {}),
      ...(language === 'zh' && script ? { chinese_script: script } : {}),
      ...(haveTranscript ? { transcript_text: transcriptText } : {}),
      run_diarize: runDiarize,
      ...(expected !== undefined ? { expected_speakers: expected } : {}),
      ...(hints?.min !== undefined ? { min_speakers: hints.min } : {}),
      ...(hints?.max !== undefined ? { max_speakers: hints.max } : {}),
      ...promptFields(override, extraNames), ...(haveTranscript ? {} : startAtFields(form.startAt)),
    }
  }

  const transcribe = () => {
    if (startingRef.current) return
    const req = buildRequest()
    if (!req || !config || !cf) return
    const update = checkConfig()
    if (!update) return
    const refused = runOptionProblem(mode ?? config.transcript_mode, cf.alignment_method)
    if (refused) {
      flag(refused)
      return
    }
    // A file picked but not uploaded yet has no known length, and a cloud run's time isn't this PC's.
    const speed = config.whisper_size === cf.whisper_size ? config.measured_speed : null
    const expectedRunSeconds = whisperRun && !uploadFile && !cf.use_groq
      ? measuredRunSeconds({
          audioSeconds: duration, whisperSize: cf.whisper_size, useGpu, measuredSpeed: speed,
          measuredStages: speed ? config.measured_stage_seconds : undefined, separateVocals: cf.separate_vocals_first,
          realignLong: cf.realign_long_segments,
        })
      : null
    const longWarning = whisperRun && !uploadFile && !cf.use_groq
      ? longRunWarning(whisperEstimateSeconds({
          audioSeconds: duration, whisperSize: cf.whisper_size, useGpu, fastMode: cf.whisper_fast_mode, measuredSpeed: speed,
          measuredRuns: config.measured_speed_runs, measuredStages: speed ? config.measured_stage_seconds : undefined,
          separateVocals: cf.separate_vocals_first, realignLong: cf.realign_long_segments,
        }))
      : null
    if (longWarning && !longAsk) {
      setLongAsk(longWarning)
      return
    }
    setLongAsk(null)
    const start = () => {
      if (!uploadFile) return startTranscribe(dramaId, req)
      setSent(null)
      return uploadAndTranscribe(dramaId, uploadFile, req, confirmReplace,
        uploadProgressFetch((loaded, total) => setSent({ loaded, total })))
    }
    // Auto-save changed options first so the run uses what the form shows.
    const current = toUpdate(formFromConfig(config))
    const changed = (Object.keys(update) as (keyof TranscribeConfigUpdate)[]).some((k) => update[k] !== current[k])
      || runChoicesUnsaved(runChoices(), script, config, defaultLanguage)
    const saveFirst = changed ? updateTranscribeConfig(dramaId, withRunChoices(update)).then(afterSave) : Promise.resolve()
    // Held until the server answers: `busy` only follows once the job id arrives, so a second click would start a second run.
    startingRef.current = true
    setStarting(true)
    saveFirst.then(start).then((r) => {
      setError(null)
      onJobStarted(r.job_id, expectedRunSeconds, !!uploadFile)
    }, (e) => {
      if (uploadFile) onSendFailed()
      fail(e)
    }).finally(() => {
      startingRef.current = false
      setStarting(false)
    })
  }

  useEffect(() => {
    if (retryRef) retryRef.current = transcribe
  })

  const diarize = () => {
    const hints = speakerCountIgnored ? {} : parseSpeakerHints(speakers, minSpeakers, maxSpeakers)
    if (typeof hints === 'string') {
      setProblem(hints)
      return
    }
    setProblem(null)
    const overwrite = manualCount > 0 && overwriteManual && overwriteAck
    startDiarization(dramaId, {
      expectedSpeakers: hints.expected,
      minSpeakers: hints.min,
      maxSpeakers: hints.max,
      ...(overwrite ? { overwriteManual: true } : {}),
    }).then((r) => {
      setError(null)
      setOverwriteManual(false)
      setOverwriteAck(false)
      onJobStarted(r.job_id)
    }, setError)
  }
  const manualCount = diar?.manual_speaker_count ?? 0
  const needsAck = manualCount > 0 && overwriteManual && !overwriteAck
  const corrections = `${manualCount} speaker correction${manualCount === 1 ? '' : 's'}`

  // Rule 22: the reason's fix focuses the missing field.
  // The file picker and the Replace tick are on Add media: switch there and focus once that tab's panel has mounted.
  const pendingFocus = useRef<'file' | 'replace' | null>(null)
  const runPendingFocus = () => {
    const which = pendingFocus.current
    if (!which) return
    pendingFocus.current = null
    if (which === 'replace') {
      document.getElementById(replaceBoxId(dramaId))?.focus()
      return
    }
    const input = document.getElementById(mediaFileInputId(dramaId))
    if (input) {
      input.scrollIntoView({ block: 'center' })
      input.focus()
    } else {
      // "From a URL" is showing: switch back to the file picker.
      document.querySelector<HTMLInputElement>('[aria-label="Get audio or video"] input[type="radio"]')?.click()
    }
  }
  useEffect(() => {
    if (tab === 'add') runPendingFocus()
    // eslint-disable-next-line react-hooks/exhaustive-deps -- only when the tab changes
  }, [tab])
  const focusOnAddTab = (which: 'file' | 'replace') => {
    pendingFocus.current = which
    if (tab === 'add') runPendingFocus()
    else goTab('add')
  }
  const showReplaceBox = () => focusOnAddTab('replace')
  const fixNeeded = () => {
    if (needed === 'the transcript text') {
      const box = transcriptRef.current
      const fold = box?.closest('details')
      if (fold) fold.open = true
      return box?.focus()
    }
    focusOnAddTab('file')
  }

  const whisperChoices = cf ? whisperSizeChoices(language, cf.whisper_size, config?.whisper_exclusions, config?.selectable_whisper_sizes) : []
  const hiddenChoice = whisperChoices.find((o) => o.hidden)
  // A pasted transcript is aligned, not transcribed, so the ASR backend choice does not apply to it.
  const backendNotUsed = cf && !haveTranscript ? whisperOnlyControlReason(cf.asr_backend_choice, 'model') : null
  const turboWarning = cf ? whisperModelWarning(cf.whisper_size, language) : ''
  // Only runs that go through Whisper (plain ASR, or aligning a pasted
  // transcript with whisper_diff); a file picked but not uploaded yet has no
  // known length.
  const whisperRun = !!cf && (mode === 'whisper'
    ? cf.asr_backend_choice === 'whisper'
    : mode === 'have_transcript' && cf.alignment_method === 'whisper_diff')
  // What the settings on screen need from this PC (unknown readiness needs nothing: the server still refuses).
  const needsForm: TranscribeNeedsForm | null = cf
    ? {
        backend: cf.asr_backend_choice, separateVocals: cf.separate_vocals_first,
        alignmentMethod: cf.alignment_method, realignLong: cf.realign_long_segments, useGroq: cf.use_groq,
        runDiarize, language, mode: mode ?? 'whisper',
      }
    : null
  const needs = needsForm ? transcribeNeeds(readiness, needsForm) : null
  const blockers = needs && needsForm ? runBlockers(needs, needsForm) : []
  // The stage's own answer (config.whisper_installed, undefined from an older server counts as installed)
  // and readiness agree on the package; Groq replaces the local Whisper step, so it needs none.
  const notInstalled = (needsForm ? usesLocalWhisper(needsForm) : whisperRun) && (config?.whisper_installed === false || !!needs?.whisper)
  // The switch stays off while speaker detection cannot run; once on (a kept draft) it can still be turned off.
  const speakersOff = needs && needs.speakers.length > 0 ? needs.speakers : null
  const otherBlockers = blockers.filter((b) => b.id !== 'whisper')
  const qwen3Chosen = !!needsForm && needsForm.mode === 'whisper' && QWEN3_BACKENDS.includes(needsForm.backend)
  const aligning = !!needsForm && needsForm.mode === 'have_transcript' && needsForm.alignmentMethod === 'qwen3_forced_align'
  const listed: ListedNeed[] = [
    ...otherBlockers.map((need) => ({ need, blocking: true })),
    // Speaker detection only skips a step when it cannot run, so it is shown but never stops the run.
    ...(runDiarize && needs ? needs.speakers.map((need) => ({ need, blocking: false })) : []),
    ...(needs?.gpuTorch ? [{ need: needs.gpuTorch, blocking: false }] : []),
  ]
  const qwenWarnings = [qwen3Chosen && qwen3Warning(), aligning && qwen3Warning(true)].filter((w): w is string => !!w)
  const gpuUnavailable = useGpu === true && config?.gpu_runtime.status === 'missing'
  const showBeforeYouRun = notInstalled || listed.length > 0 || qwenWarnings.length > 0
  const pickedCached = cf ? whisperSizeCached(readiness, cf.whisper_size, config ? { size: config.whisper_size, cached: config.whisper_model_cached } : null) : null
  const estimate = cf && whisperRun && !uploadFile && hasMedia
    ? transcribeEstimate({
        audioSeconds: duration,
        whisperSize: cf.whisper_size,
        useGpu,
        fastMode: cf.whisper_fast_mode,
        modelCached: pickedCached ?? undefined,
        measuredSpeed: config?.whisper_size === cf.whisper_size ? config.measured_speed : null,
        measuredRuns: config?.measured_speed_runs,
        measuredStages: config?.whisper_size === cf.whisper_size ? config.measured_stage_seconds : undefined,
        separateVocals: cf.separate_vocals_first,
        realignLong: cf.realign_long_segments,
        measuredDiarizeSpeed: config?.measured_diarize_speed,
        measuredDiarizeRuns: config?.measured_diarize_runs,
        useGroq: cf.use_groq,
        detectSpeakers: runDiarize,
      })
    : null

  // Shown once, above both parts of the Transcribe tab (and not on other tabs): the hidden panel keeping the same text would answer a text search twice.
  const feedback = (
    <>
      {(fieldProblem || problem) && (
        <p className="error" role="alert">{fieldProblem ? FIX_HIGHLIGHTED : problem}</p>
      )}
      <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ serverText: true }} />
    </>
  )

  const modelLabel = (size: string) =>
    (language === 'zh' && ZH_WHISPER_LABELS[size]) || (language === 'th' && TH_WHISPER_LABELS[size]) || WHISPER_LABELS[size] || size
  const moreSummary = cf
    ? [
        backendNotUsed ? replacementModel(cf.asr_backend_choice) : modelLabel(cf.whisper_size).split(',')[0].replace(/\s*\(.*?\)/g, '').trim(),
        language === 'zh' && (script === 'simplified' ? 'Simplified' : script === 'traditional' ? 'Traditional' : 'Keep current script'),
        haveTranscript && (transcriptText.trim() ? 'Transcript pasted' : 'No transcript yet'),
        `Speakers ${runDiarize ? 'on' : 'off'}`,
      ].filter(Boolean).join(' · ')
    : undefined

  return (
    <div ref={panelRef}>
      <MediaTabPanel id="transcribe" active={tab} className="source-panel media-tabpanel transcribe-run">
        <div className="transcribe-lang-row">
          <Field label="Source language">
            <select className="w-sm" value={language} onChange={(e) => setLanguage(e.target.value)}>
              <option value="zh">Chinese</option>
              <option value="ja">Japanese</option>
              <option value="ko">Korean</option>
              <option value="id">Indonesian</option>
              <option value="th">Thai</option>
            </select>
          </Field>
          {mode === 'whisper' && (
            <Field label="Auto (any language)">
              <Toggle checked={autoLanguage} onChange={setAutoLanguage} />
            </Field>
          )}
        </div>
        {showBeforeYouRun && (
          <div id={notInstalled ? 'transcribe-not-installed' : 'transcribe-before-you-run'}>
            <PreflightCard
              needs={notInstalled ? ['whisper'] : []} whisperInstalled={false} onReady={reloadConfigWhenReady}
              hasExtra={listed.length > 0 || qwenWarnings.length > 0}
              extra={<NeedRows items={listed} warnings={qwenWarnings} onInstalled={() => void refreshReadiness()} />}
            />
          </div>
        )}
        <ClaudeReadField dramaId={dramaId} mode={mode} cf={cf} config={config} duration={duration} language={language} onChange={setC} />
        <div className="actions">
          <button
            type="button"
            className={buttonClass('primary')}
            disabled={busy || starting || !cf || !!needed || notInstalled || otherBlockers.length > 0}
            aria-describedby={[showBeforeYouRun && (notInstalled ? 'transcribe-not-installed' : 'transcribe-before-you-run'), needed && !busy && 'transcribe-needed'].filter(Boolean).join(' ') || undefined}
            onClick={transcribe}
          >
            Transcribe
          </button>
          {longAsk && !busy && (
            <span role="alert" className="translate-warning" data-testid="transcribe-long-run">
              {longAsk}{' '}
              <button type="button" className={buttonClass('ghost', 'sm')} onClick={transcribe}>Start anyway</button>
              <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => setLongAsk(null)}>Not now</button>
            </span>
          )}
          {starting && uploadFile && <UploadProgress sent={sent} />}
          {estimate && !busy && <span className="muted" role="note" data-testid="transcribe-estimate">{estimate}</span>}
          {cf?.separate_vocals_first && whisperRun && !busy && (
            <span className="muted" role="note" data-testid="separation-note">Vocal separation adds time, a lot on CPU.</span>
          )}
        </div>
        {file && replaceUnconfirmed && !busy && (
          <p className="muted" role="note" data-testid="transcribe-staged-unused">
            This run uses the current audio/video, not the chosen file. To use the new file, tick "Replace the current
            audio/video" on Add media.{' '}
            <button type="button" className={buttonClass('ghost', 'sm')} onClick={showReplaceBox}>Open Add media</button>
          </p>
        )}
        {needed && !busy && (
          <div className="warn-bar transcribe-needed" id="transcribe-needed" role="note">
            <span className="warn-bar-text">Still needed: {needed}.</span>
            <span className="warn-bar-action">
              <button type="button" className={buttonClass('secondary', 'sm')} onClick={fixNeeded}>
                {needed === 'the transcript text' ? 'Paste transcript' : 'Choose a file'}
              </button>
            </span>
          </div>
        )}
        {busy && (
          <p className="muted" role="status">
            A job for this title is already running. Wait for it or cancel it first.
          </p>
        )}
        {tab === 'transcribe' && feedback}
        {cf ? (
          <p className="muted source-summary" data-testid="settings-summary">
            {LANGUAGE_NAMES[language] ?? language}
            {useGpu !== null && (
              <span data-testid="gpu-note">
                {' · '}
                {gpuUnavailable
                  ? <>Your graphics card isn't set up for Baihe, so this will be slow. {pc === 'remote' ? 'Ask the person who runs Baihe.' : <>Fix it in <a href="#/diagnostics">Diagnostics</a>.</>}</>
                  : <>GPU {useGpu ? 'on' : 'off'} · change in <a className="touch-link" href="#/settings">Settings</a></>}
              </span>
            )}
          </p>
        ) : (
          <p className="muted source-summary" aria-hidden="true">&nbsp;</p>
        )}
        <Section title="More options" storageKey="transcribe.more" summary={moreSummary}>
          <div className="source-grid">
            {cf && (
              <Field label="Accuracy and speed" unit={cf.whisper_size} help={whisperModelHelp(cf.whisper_size, pickedCached === false, backendNotUsed, replacementModel(cf.asr_backend_choice))}>
                <select className="w-md" value={cf.whisper_size} disabled={!!backendNotUsed} title={backendNotUsed ?? undefined} onChange={(e) => setC('whisper_size', e.target.value)}>
                  {whisperChoices.map((o) => (
                    <option key={o.size} value={o.size} disabled={!!o.reason} title={o.reason ?? undefined}>
                      {o.hidden ? `${o.size} (older choice, hidden)` : modelLabel(o.size)}{o.reason ? ` (not for ${LANGUAGE_NAMES[language] ?? language})` : ''}
                    </option>
                  ))}
                </select>
              </Field>
            )}
            {!haveTranscript && <StartAtField value={form.startAt} onChange={form.setStartAt} />}
            {language === 'zh' && (
              <Field label="Chinese script">
                <select className="w-md" value={script} onChange={(e) => setScript(e.target.value)}>
                  <option value="">Keep current</option>
                  <option value="simplified">Simplified (Mainland)</option>
                  <option value="traditional">Traditional (Taiwan, Hong Kong)</option>
                </select>
              </Field>
            )}
          </div>
          {haveTranscript && (
            <Field label="Transcript text">
              <textarea ref={transcriptRef} rows={4} value={transcriptText} onChange={(e) => setTranscriptText(e.target.value)} />
            </Field>
          )}
          {haveTranscript && !hasMedia && !file && (
            <p className="muted" role="note" data-testid="transcript-no-audio">
              The transcript is matched to the audio, and this title has none yet. If it is text to translate, not speech:{' '}
              <button type="button" className={buttonClass('secondary', 'sm')} disabled={adopting || !transcriptText.trim()} onClick={asNovel}>
                Set up as novel
              </button>
            </p>
          )}
          <div className="setting-list">
            <Field label="Detect speakers">
              <Toggle checked={runDiarize} disabled={speakersOff !== null && !runDiarize} aria-describedby={speakersOff && !runDiarize ? `needs-install-${speakersOff[0].id}` : undefined} onChange={setRunDiarize} />
            </Field>
          </div>
          {speakersOff && !runDiarize && speakersOff.map((n) => <NeedsInstall key={n.id} need={n} onInstalled={() => void refreshReadiness()} />)}
          <SpeakerDetectionNotice dramaId={dramaId} active={runDiarize} />
          {cf && (
            <details className="muted" data-testid="before-you-run">
              <summary>Before you run</summary>
              {hiddenChoice && !backendNotUsed && (
                <p role="note" data-testid="whisper-hidden-size">
                  This title uses {hiddenChoice.size}, which is no longer offered.{' '}
                  <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => setC('whisper_size', DEFAULT_WHISPER_SIZE)}>
                    Switch to {DEFAULT_WHISPER_SIZE}
                  </button>
                </p>
              )}
              {backendNotUsed && (
                <p role="note" data-testid="whisper-not-used">
                  {backendNotUsed}: this run will use {replacementModel(cf.asr_backend_choice)}.
                </p>
              )}
              {turboWarning && !backendNotUsed && <p role="note">{turboWarning}</p>}
              <AsrAdviceLine
                request={{
                  language, media_type: drama.media_type ?? '', asr_backend: cf.asr_backend_choice, whisper_size: cf.whisper_size,
                  separate_vocals_first: cf.separate_vocals_first, whisper_fast_mode: cf.whisper_fast_mode, use_groq: cf.use_groq,
                  has_transcript: haveTranscript, alignment_method: cf.alignment_method, use_gpu: useGpu, check_environment: true,
                }}
                onApply={(fix) => Object.entries(fix).forEach(([k, v]) => setC(k as keyof ConfigForm, v as never))}
              />
              {(switchedNotice ?? config?.whisper_size_notice) && (
                <p role="note" data-testid="whisper-size-notice">{switchedNotice ?? config?.whisper_size_notice}</p>
              )}
              {whisperChoices.filter((o) => o.reason && o.size === cf.whisper_size).map((o) => (
                <p key={o.size} data-testid="whisper-exclusion-reason">{o.size}: {o.reason}</p>
              ))}
              {gpuUnavailable && <p data-testid="gpu-unavailable-reason">GPU unavailable: {config?.gpu_runtime.reason ?? 'the CUDA libraries are missing'}</p>}
              <p data-testid="run-line">
                {runLine({
                  backend: cf.asr_backend_choice, whisperSize: cf.whisper_size, useGroq: cf.use_groq, useGpu,
                  gpuRuntime: config?.gpu_runtime.status, gpuFound: readiness?.gpu_found, haveTranscript, alignmentMethod: cf.alignment_method,
                })}
              </p>
              <GpuBanner onTurnedOn={() => setUseGpu(true)} />
            </details>
          )}
          {cf && config && (
            <p className="muted" data-testid="run-settings">
              {'Also: '}
              {runSettingsLine({
                language, script, titleScript: config.chinese_script, voiceDetection: cf.sensitivity_preset, beamSize: Number(cf.beam_size),
                separateVocals: cf.separate_vocals_first, useGroq: cf.use_groq, runDiarize, speakers, speakerCountIgnored, extraNames, promptOverride: override,
              })}
              {' · '}
              <span data-testid="run-settings-saved">{runSettingsUnsaved ? 'not saved yet (Transcribe saves it)' : 'saved with this title'}</span>
            </p>
          )}
        </Section>
      </MediaTabPanel>
      <MediaTabPanel id="tools" shownOn="transcribe" active={tab} className="source-panel media-tabpanel transcribe-tools">
        <Section title="Tools" storageKey="transcribe.tools" openSignal={toolsLinked} summary={simple && !fieldProblem ? 'Speakers, auto-tune, speech coverage' : 'Tuning, Auto-tune, speech coverage and more'}>
          {cf && (
            <TranscribeAdvanced
              onlySpeakers={simple && !fieldProblem}
              dramaId={dramaId}
              cf={cf}
              form={form}
              setC={setC}
              kind={titleKind(drama.media_type, drama.content_mode)}
              developerMode={developerMode}
              haveTranscript={haveTranscript}
              needs={needs}
              speakersExplainedAbove={speakersOff !== null && !runDiarize}
              speakerCountIgnored={speakerCountIgnored}
              onNeedInstalled={() => void refreshReadiness()}
              optionsSaved={optionsSaved}
              fieldError={fieldError}
              speakers={{
                expected: speakers,
                min: minSpeakers,
                max: maxSpeakers,
                set: (field, value) => {
                  setFieldProblem(null)
                  if (field === 'expected') form.setSpeakers(value)
                  else if (field === 'min') form.setMinSpeakers(value)
                  else form.setMaxSpeakers(value)
                },
              }}
              manualCount={manualCount}
              corrections={corrections}
              needsAck={needsAck}
              onDiarize={diarize}
              busy={busy}
              hasMedia={hasMedia}
              duration={duration}
              onSave={saveOptions}
              onReset={resetToDefaults}
              resetOffered={resetUndo.offered}
              onUndoReset={resetUndo.undo}
              saved={saved}
              problem={null}
              error={null}
              onDismissError={() => setError(null)}
            />
          )}
          <AutoTune
            hasAudio={!!media?.has_audio}
            busy={busy}
            override={override}
            extraNames={extraNames}
            onApplied={(c) => {
              setConfig(c)
              // Keep any other unsaved edits; only min silence changed.
              setCf((cur) => (cur ? { ...cur, min_silence_ms: String(c.min_silence_ms) } : formFromConfig(c)))
            }}
          />
          <SpeechCoverage hasAudio={!!media?.has_audio} busy={busy} />
          <MisheardNote busy={busy} />
          <CaptionSpeakers hasVideo={!!media?.has_source_video} hasLines={!!drama?.line_count} busy={busy} />
          {showRawNovel && <NovelFilePanel kind="raw" busy={busy} onChanged={reloadAutoPrompt} />}
        </Section>
      </MediaTabPanel>
    </div>
  )
}
