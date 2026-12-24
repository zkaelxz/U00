import { useEffect, useState, type ReactNode } from 'react'

import { featureOn } from '../../../api/features'
import { useFeatures } from '../../../hooks/useFeatures'
import { useResetUndo } from '../../../hooks/useResetUndo'
import { ResetButton } from '../../../components/ResetButton'
import { getAssStyleOptions, getReadiness } from '../../../api/export'
import { ErrorBanner } from '../../../components/ErrorBanner'
import { RetryBanner } from '../../../components/RetryBanner'
import { WarnBar } from '../../../components/WarnBar'
import type { AssStyleOptions, ExportReadiness } from '../../../types/export'
import { routeHref } from '../../../router'
import { browserStorage, readPref, usePersistedState, writePref } from '../../../hooks/usePersistedState'
import { useReadiness } from '../../../hooks/useReadiness'
import { useStageDraft } from '../../../hooks/useStageDraft'
import {
  assFormFromDraft, buildAssRequest, buildVideoRequest, DEFAULT_VIDEO_CHOICES, emptyAssForm, EXPORT_DRAFT_STAGE,
  parseVideoChoices, usableVideoChoices, videoAssField, videoUsesAssStyle, type AssForm,
} from '../exportForm'
import { useSimple, useStage } from '../StageContext'
import { ExportAss } from './ExportAss'
import { ExportJellyfin } from './ExportJellyfin'
import { PreflightCard } from '../../preflight/PreflightCard'
import { NeedsInstall } from '../../readiness/NeedsInstall'
import { libassNeed, NO_LIBASS } from '../../readiness/needs'
import { EXPORT_BLOCK_TITLES, exportBlockReason, openingExportBlock, shownExportBlocks, type ExportBlockId } from '../exportBlocks'
import { TITLE_KIND_LABEL, titleKind } from '../titleKind'
import { useExportInputs } from '../useExportInputs'
import { AudiobookBlock, BurnedVideoBlock, DubbedVideoBlock, ExportEpub, ExportVideoBlock, MarkExported, SoftsubVideoBlock, type StartError } from './ExportMedia'
import { ExportBlock } from './ExportBlock'
import { ExportChoices, ShownExportBlocks } from './ShownExportBlocks'
import { ExportSubtitles, type SubtitleExportFormat } from './ExportSubtitles'
import { SourceChangedWarning } from './SourceChangedWarning'
import './export.css'
import { plural } from '../../../labels'
import { useCancellableEffect } from '../../../hooks/useCancellableEffect'

const FORMATS: readonly SubtitleExportFormat[] = ['srt', 'vtt', 'lrc', 'ass']
const FIELDS: readonly AssForm['field'][] = ['en', 'zh', 'bilingual']
const allowed = <T extends string>(options: readonly T[], v: unknown, fallback: T): T => options.find((o) => o === v) ?? fallback
// A title with no draft yet starts from the viewer's last format and language (rule 12).
const LAST_CHOICE_PREF = 'export.last'
const LAST_VIDEO_PREF = 'export.video'
const EXPORT_DRAFT_SHAPE = { fmt: 'srt' }
// A read that hangs must not keep the exports off the page; past this the pick uses what is known.
const PICK_WAIT_MS = 2000

export default function ExportStage() {
  const features = useFeatures()
  const { dramaId, drama } = useStage()
  const simple = useSimple()
  const [readiness, setReadiness] = useState<ExportReadiness | null>(null)
  const [readinessError, setReadinessError] = useState<unknown>(null)
  const [readinessTry, setReadinessTry] = useState(0)
  const [options, setOptions] = useState<AssStyleOptions | null>(null)
  const [optionsError, setOptionsError] = useState<unknown>(null)
  const [startError, setStartError] = useState<StartError | null>(null)
  const kind = titleKind(drama.media_type, drama.content_mode)
  const { inputs, settled } = useExportInputs(dramaId, kind, drama.content_mode === 'novel_narration')
  const { readiness: setup } = useReadiness()
  // A missing FFmpeg has its own card above; this is only the build that lacks libass.
  const libass = setup?.ffmpeg ? libassNeed(setup) : null
  const { draft, raw: rawDraft, save: saveDraft, clear: clearDraft } = useStageDraft(dramaId, EXPORT_DRAFT_STAGE, EXPORT_DRAFT_SHAPE)
  const [form, setForm] = useState<AssForm>(() => {
    const kept = assFormFromDraft(rawDraft)
    if (kept) return kept
    const last = readPref(browserStorage(), LAST_CHOICE_PREF, { fmt: 'srt', field: 'en' })
    return { ...emptyAssForm(''), field: allowed(FIELDS, last.field, 'en') }
  })
  const [fmt, setFmt] = useState<SubtitleExportFormat>(() => {
    const last = readPref(browserStorage(), LAST_CHOICE_PREF, { fmt: 'srt', field: 'en' })
    return allowed(FORMATS, draft.fmt ?? last.fmt, 'srt')
  })
  useEffect(() => {
    saveDraft({ fmt, form })
    writePref(browserStorage(), LAST_CHOICE_PREF, { fmt, field: form.field })
  }, [saveDraft, fmt, form])
  const [videoKept, setVideoKept] = usePersistedState(LAST_VIDEO_PREF, DEFAULT_VIDEO_CHOICES, parseVideoChoices)
  const video = usableVideoChoices(videoKept, inputs.hasDub === true)
  const resetUndo = useResetUndo()
  const resetToDefaults = () => {
    const prev = { fmt, form }
    resetUndo.reset(() => {
      clearDraft()
      setFmt('srt')
      setForm(emptyAssForm(options?.default_preset ?? ''))
    }, () => {
      setFmt(prev.fmt)
      setForm(prev.form)
    })
  }

  useCancellableEffect((cancelled) => {
    getReadiness(dramaId).then(
      (r) => !cancelled() && (setReadiness(r), setReadinessError(null)),
      (e: unknown) => !cancelled() && setReadinessError(e),
    )
  }, [dramaId, readinessTry])

  useEffect(() => {
    let cancelled = false
    getAssStyleOptions().then(
      (o) => {
        if (cancelled) return
        setOptions(o)
        setForm((f) => ({ ...f, preset: o.presets[f.preset] ? f.preset : o.default_preset }))
      },
      (e: unknown) => !cancelled && setOptionsError(e),
    )
    return () => {
      cancelled = true
    }
  }, [])

  const r = readiness
  const review: string[] = []
  if (r) {
    if (r.auto_qc_issue_count > 0) review.push(plural(r.auto_qc_issue_count, 'auto-QC issue'))
    if (r.dense_line_count > 0) review.push(plural(r.dense_line_count, 'dense line'))
  }
  const untranslated = r !== null && r.total_lines > 0 && !r.fully_translated
  const counts = !r ? '' : `${TITLE_KIND_LABEL[kind]} · ${
    r.total_lines === 0 ? '0 lines' : r.fully_translated ? `all ${plural(r.total_lines, 'line')} translated` : `${r.en_filled} of ${plural(r.total_lines, 'line')} translated`}`
  // One thin line: the short words show, and the full sentences are its tooltip.
  const notes: { short: string; full: string }[] = []
  if (untranslated) notes.push({ short: 'untranslated lines export empty', full: 'Some lines are not translated yet, so English exports will have empty cues for them.' })
  if (r && r.overlap_count > 0) {
    notes.push({ short: `${plural(r.overlap_count, 'cue')} overlap`, full: `${plural(r.overlap_count, 'cue')} overlap; both stay fully visible in ASS and VTT and are shortened in SRT.` })
  }
  if (review.length > 0) notes.push({ short: review.join(' · '), full: `${review.join(', ')}.` })
  const reviewLink = !!r && (r.overlap_count > 0 || review.length > 0)
  // Ear placement fits only a stereo title whose lines have current ear marks, so it is offered and sent only then.
  const earMarks = (r?.ear_marked_lines ?? 0) > 0
  const sentForm = earMarks || !form.earPlacement ? form : { ...form, earPlacement: false }
  // The ASS style is one form for every export that uses it, so it renders once: in the first of these blocks that does.
  const styleHome: ExportBlockId = fmt === 'ass' ? 'subtitles' : videoUsesAssStyle(video) ? 'export_video' : 'burned_video'
  // Export video has its own language, so one of those exports can hold source text while another is English.
  const shown = shownExportBlocks(kind, simple, inputs)
  const fileText = fmt === 'ass' || shown.includes('burned_video') ? form.field : 'en'
  const videoText = shown.includes('export_video') && videoUsesAssStyle(video) ? videoAssField(video) : 'en'
  const assStyle = options
    ? (
      <ExportAss
        form={form}
        setForm={setForm}
        options={options}
        sourceText={fileText !== 'en' || videoText !== 'en'}
        earMarks={earMarks}
        sourceLanguage={drama.source_language}
      />
    )
    : <ErrorBanner error={optionsError} />
  const styleIn = (id: ExportBlockId) => styleHome === id ? assStyle : <p className="muted">Uses the ASS style set in {EXPORT_BLOCK_TITLES[styleHome]}.</p>
  const mediaRequest = (field = form.field) =>
    options
      ? buildAssRequest({ ...sentForm, field, soundCaptions: !!r?.sound_captioned_lines && form.soundCaptions }, options)
      : { error: 'The style options have not loaded yet.' }
  const reasonOf = (id: ExportBlockId) => exportBlockReason(id, inputs) ?? (id === 'burned_video' && libass ? NO_LIBASS : null)
  // Picked once, after the reads that decide the reasons have answered, and the blocks mount only then: a block that
  // opened later could fold under a click aimed at it, and remounting one would drop a started export. From then on
  // only the viewer opens and folds blocks. The libass check is not awaited: Burned-in video always comes after Export
  // video, which can run whenever Burned-in video could, and without libass still adds a track.
  const [picked, setPicked] = useState<{ dramaId: number; id: ExportBlockId } | null>(null)
  const [waitedFor, setWaitedFor] = useState<number | null>(null)
  useEffect(() => {
    const t = setTimeout(() => setWaitedFor(dramaId), PICK_WAIT_MS)
    return () => clearTimeout(t)
  }, [dramaId])
  if ((settled || waitedFor === dramaId) && picked?.dramaId !== dramaId) setPicked({ dramaId, id: openingExportBlock(shown, reasonOf) })
  const opening = picked?.dramaId === dramaId ? picked.id : null
  // Without libass Export video can still add a track, so it is held back only while burning in is chosen.
  const burnNeed = video.subtitles === 'burned' ? libass : null
  const share = (id: ExportBlockId) => ({ startError, onStartError: setStartError, reason: reasonOf(id), opening: opening === id })
  const blocks: Record<ExportBlockId, ReactNode> = {
    subtitles: (
      <ExportBlock key="subtitles" id="subtitles" opening={opening === 'subtitles'} hint="SRT, VTT, LRC or ASS">
        <ExportSubtitles
          fmt={fmt}
          setFmt={setFmt}
          form={sentForm}
          setForm={setForm}
          options={options}
          totalLines={r ? r.total_lines : null}
          soundLines={r ? r.sound_captioned_lines : null}
        />
        {fmt === 'ass' && assStyle}
        <div className="actions">
          <ResetButton offered={resetUndo.offered} onReset={resetToDefaults} onUndo={resetUndo.undo} />
        </div>
      </ExportBlock>
    ),
    export_video: (
      <ExportVideoBlock
        key="export_video"
        choices={video}
        onChange={(change) => setVideoKept({ ...videoKept, ...change })}
        hasDub={inputs.hasDub === true}
        request={() => buildVideoRequest(video, mediaRequest)}
        {...share('export_video')}
        reason={reasonOf('export_video') ?? (burnNeed ? NO_LIBASS : null)}
      >
        {burnNeed && <NeedsInstall need={burnNeed} />}
        {videoUsesAssStyle(video) && styleIn('export_video')}
      </ExportVideoBlock>
    ),
    softsub_video: <SoftsubVideoBlock key="softsub_video" {...share('softsub_video')} />,
    burned_video: (
      <BurnedVideoBlock key="burned_video" request={mediaRequest} {...share('burned_video')}>
        {libass && <NeedsInstall need={libass} />}
        {styleIn('burned_video')}
      </BurnedVideoBlock>
    ),
    dubbed_video: <DubbedVideoBlock key="dubbed_video" {...share('dubbed_video')} />,
    audiobook: <AudiobookBlock key="audiobook" {...share('audiobook')} />,
    epub: <ExportEpub key="epub" reason={reasonOf('epub')} opening={opening === 'epub'} />,
  }
  return (
    <div className="stage-export">
      <section className="panel" aria-label="Export">
        <RetryBanner error={readinessError} what="the export checks" onRetry={() => { setReadinessError(null); setReadinessTry((n) => n + 1) }} />
        {!r && !readinessError && <div className="skeleton-block export-readiness-skeleton" aria-hidden="true" />}
        {r && (notes.length > 0 ? (
          <WarnBar
            testId="readiness-warnings"
            title={notes.map((n) => n.full).join(' ')}
            action={reviewLink && <a className="touch-link" href={routeHref({ name: 'drama', id: dramaId, stage: 'review' })}>Open Review checks ›</a>}
          >
            <span data-testid="readiness">{counts}</span>
            <span aria-hidden="true">{notes.map((n) => ` · ${n.short}`).join('')}</span>
            <span className="visually-hidden">. {notes.map((n) => n.full).join(' ')}</span>
          </WarnBar>
        ) : (
          <p className="muted export-line" data-testid="readiness">{counts}</p>
        ))}
        <SourceChangedWarning dramaId={dramaId} />
        {inputs.ffmpegFound === false && <PreflightCard needs={['ffmpeg']} />}
      </section>
      {opening === null ? <div className="skeleton-block export-blocks-skeleton" aria-hidden="true" /> : (
        <ShownExportBlocks.Provider value={shown}>
          {simple ? (
            <ExportChoices.Provider value={{ main: opening }}>
              <div className="export-choices">{shown.map((id) => blocks[id])}</div>
            </ExportChoices.Provider>
          ) : shown.map((id) => blocks[id])}
        </ShownExportBlocks.Provider>
      )}
      {!simple && featureOn('jellyfin', features) && <ExportJellyfin field={form.field} inputs={inputs} assRequest={mediaRequest} />}
      {/* After the exports, so the status isn't offered before there is anything to mark. */}
      <div className="panel">
        <MarkExported />
      </div>
    </div>
  )
}
