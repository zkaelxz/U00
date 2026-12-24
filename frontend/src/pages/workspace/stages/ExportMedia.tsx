import { useState, type ReactNode } from 'react'

import { artifactUrl } from '../../../api/client'
import {
  getArtifactInfo,
  getEpub,
  type EpubField,
  markExported,
  startAudiobook,
  startBurnedVideo,
  startDubbedVideo,
  startExportVideo,
  startSoftsubVideo,
} from '../../../api/export'
import { openExportVideoFolder } from '../../../api/library'
import { downloadBlob } from '../../../components/downloadBlob'
import { ErrorBanner } from '../../../components/ErrorBanner'
import { Field } from '../../../components/Field'
import { OpenFolderButton } from '../../../components/OpenFolderButton'
import { Toggle } from '../../../components/Toggle'
import { buttonClass } from '../../../components/uiClasses'
import { useJob, useJobRun } from '../../../hooks/useJob'
import { useReattachJob } from '../../../hooks/useReattachJob'
import { jobSucceeded } from '../../../types/jobs'
import type {
  ArtifactInfo,
  AssExportRequest,
  MediaExportStarted,
  ExportMediaKind,
  SoftsubVideoRequest,
} from '../../../types/export'
import { formatBytes, type buildVideoRequest, type VideoChoices } from '../exportForm'
import type { ExportBlockId } from '../exportBlocks'
import { mediaExportJobId } from '../stageJobIds'
import { useStage } from '../StageContext'
import { ExportBlock } from './ExportBlock'
import { JobPanel } from './JobPanel'
import { useCancellableEffect } from '../../../hooks/useCancellableEffect'
import { useHolds } from '../../../hooks/useHolds'

export function ExportEpub({ reason, opening }: { reason: string | null; opening: boolean }) {
  const { dramaId, drama } = useStage()
  const sourceLanguage = drama.source_language
  const [field, setField] = useState<EpubField>('en')
  const [readings, setReadings] = useState(false)
  const [error, setError] = useState<unknown>(null)
  // Korean is written in Hangul, which already spells the sound.
  const canRead = field !== 'en' && (sourceLanguage === 'zh' || sourceLanguage === 'ja')

  const download = () =>
    getEpub(dramaId, field, canRead && readings).then((blob) => {
      setError(null)
      downloadBlob(blob, `drama_${dramaId}_${field}.epub`)
    }, setError)

  return (
    <ExportBlock id="epub" opening={opening} reason={reason} hint="Novel narration">
      <Field label="Language">
        <select value={field} onChange={(e) => setField(e.target.value as EpubField)}>
          <option value="en">English</option>
          <option value="zh">Source language</option>
          <option value="bilingual">Both: original, then English</option>
        </select>
      </Field>
      {canRead && (
        <Field label={sourceLanguage === 'ja' ? 'Furigana over the original' : 'Pinyin over the original'}>
          <Toggle checked={readings} onChange={setReadings} />
        </Field>
      )}
      <button type="button" className={buttonClass('secondary')} disabled={reason !== null} onClick={download}>Download EPUB</button>
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
    </ExportBlock>
  )
}

interface JobProps {
  id: ExportBlockId
  label: string
  kind: ExportMediaKind
  // Starts the job, or returns a plain-language reason it cannot start yet.
  start: () => Promise<MediaExportStarted> | string
  // A reason already known up front: the button stays disabled and shows it.
  blockedReason?: string | null
  opening: boolean
  startError: StartError | null
  onStartError: (error: StartError | null) => void
  note: string
  // Shown beside the title while the block is folded and nothing blocks it.
  hint: string
  // Distinguishes the download link when several sections share a kind.
  testId?: string
  // Adds Open folder beside the finished file; the button hides itself away from the PC.
  openFolder?: () => Promise<unknown>
  children?: ReactNode
}

function MediaJobSection({ id, label, kind, start, blockedReason, opening, startError, onStartError, note, hint, testId, openFolder, children }: JobProps) {
  const { dramaId } = useStage()
  const [jobId, setJobId, runKey, adoptJob] = useJobRun()
  const [artifact, setArtifact] = useState<ArtifactInfo | null>(null)
  const [problem, setProblem] = useState<string | null>(null)
  useReattachJob([mediaExportJobId(dramaId, kind)], adoptJob)

  // A file exported on an earlier visit stays downloadable; none yet answers null and shows nothing.
  useCancellableEffect((cancelled) => {
    getArtifactInfo(dramaId, kind).then((a) => !cancelled() && setArtifact(a), () => undefined)
  }, [dramaId, kind])

  const { job, done, error: pollError } = useJob(jobId, {
    runKey,
    onDone: (j) => {
      if (j.status !== 'done') return
      getArtifactInfo(dramaId, kind).then(setArtifact, (e) => onStartError({ kind: testId ?? kind, error: e }))
    },
  })
  // Covers the gap between the click and the job id arriving, when a second click would start a second export.
  const [starting, setStarting] = useState(false)
  const busy = starting || (jobId !== null && !done && !pollError)
  const busyId = `export-busy-${testId ?? kind}`
  const blockedId = `export-blocked-${testId ?? kind}`
  const blocked = blockedReason ?? null
  const run = () => {
    if (busy) return
    const p = start()
    setArtifact(null)
    if (typeof p === 'string') {
      setProblem(p)
      return
    }
    setProblem(null)
    setStarting(true)
    p.then(
      (r) => {
        onStartError(null)
        setJobId(r.job_id)
        setStarting(false)
      },
      (e) => {
        onStartError({ kind: testId ?? kind, error: e })
        setStarting(false)
      },
    )
  }

  return (
    <ExportBlock
      id={id}
      opening={opening}
      reason={blocked}
      hint={hint}
      status={
        <>
          {busy && <p className="muted" id={busyId}>This export is running. Progress is shown below.</p>}
          {problem && <p className="error" role="alert">{problem}</p>}
          {startError?.kind === (testId ?? kind) && (
            <ErrorBanner error={startError.error} describe={{ reasonAsTitle: true }} onDismiss={() => onStartError(null)} />
          )}
          <JobPanel jobId={jobId} job={job} pollError={pollError} lastRun={{ dramaId, ids: [mediaExportJobId(dramaId, kind)], retryFor: () => run }} />
          {artifact && (jobId === null || jobSucceeded(job)) && (
            <div className="export-actions" data-testid={`artifact-${testId ?? kind}`}>
              <span>
                <a href={artifactUrl(dramaId, kind)} download>Download {artifact.name}</a>{' '}
                <span className="muted">({formatBytes(artifact.size)})</span>
              </span>
              {openFolder && <OpenFolderButton open={openFolder} size="sm" title="Show this file on the PC" inside={`exports\\${kind}`} />}
            </div>
          )}
        </>
      }
    >
      {note && <p className="muted">{note}</p>}
      {children}
      {blocked && <p className="muted" id={blockedId}>{blocked}</p>}
      <button
        type="button"
        className={buttonClass('secondary')}
        disabled={busy || blocked !== null}
        aria-describedby={busy ? busyId : blocked ? blockedId : undefined}
        onClick={run}
      >
        {label}
      </button>
    </ExportBlock>
  )
}

export interface StartError {
  kind: string
  error: unknown
}

// One start error is shown for the whole list, so the same failure never stacks.
interface BlockShare {
  startError: StartError | null
  onStartError: (error: StartError | null) => void
  reason: string | null
  opening: boolean
}

export function AudiobookBlock({ reason, opening, startError, onStartError }: BlockShare) {
  const { dramaId } = useStage()
  return (
    <MediaJobSection
      id="audiobook"
      label="Start audiobook export"
      kind="audio"
      hint=".m4b with chapter markers"
      note="Encodes the narration audio to an .m4b file with chapter markers."
      start={() => startAudiobook(dramaId)}
      blockedReason={reason}
      opening={opening}
      startError={startError}
      onStartError={onStartError}
    />
  )
}

const VIDEO_LANGUAGES: [VideoChoices['field'], string][] = [['en', 'English'], ['zh', 'Source language']]
const ASS_TRACK_HELP = 'ASS keeps overlapping lines and speaker colours. It plays in VLC and mpv; some TVs and phone players ignore the styling.'

// The subtitles and the dub in one file, where each of the three video blocks below does one of those.
export function ExportVideoBlock({ choices, onChange, hasDub, request, reason, opening, startError, onStartError, children }: BlockShare & {
  // Already narrowed to what goes together (usableVideoChoices).
  choices: VideoChoices
  onChange: (change: Partial<VideoChoices>) => void
  hasDub: boolean
  request: () => ReturnType<typeof buildVideoRequest>
  children?: ReactNode
}) {
  const { dramaId } = useStage()
  const burned = choices.subtitles === 'burned'
  const pick = <K extends keyof VideoChoices>(key: K, label: string, options: [VideoChoices[K], string][], help?: string) => (
    <Field label={label} help={help}>
      <select value={choices[key]} onChange={(e) => onChange({ [key]: e.target.value })}>
        {options.map(([value, text]) => <option key={value} value={value}>{text}</option>)}
      </select>
    </Field>
  )
  return (
    <MediaJobSection
      id="export_video"
      label="Start video export"
      kind="export_video"
      hint="MP4 or MKV with the subtitles in it"
      note="Makes a new video file with the subtitles in it. The original stays as it is."
      start={() => {
        const r = request()
        return r.request ? startExportVideo(dramaId, r.request) : r.error
      }}
      openFolder={() => openExportVideoFolder(dramaId)}
      blockedReason={reason}
      opening={opening}
      startError={startError}
      onStartError={onStartError}
    >
      <div className="export-form export-video-form">
        {pick('container', 'File type', [['mp4', 'MP4'], ['mkv', 'MKV']], 'MP4 plays on most phones and TVs. MKV holds any video, and ASS subtitles.')}
        {pick('subtitles', 'Subtitles', [['soft', 'Track to turn on and off'], ['burned', 'Burned into the picture']])}
        {pick('field', 'Language', burned ? VIDEO_LANGUAGES : [...VIDEO_LANGUAGES, ['both', 'Both (two tracks)']], burned ? 'Only one language can be burned in here. For both, choose a track.' : undefined)}
        {choices.container === 'mkv' && !burned && pick('subtitle_format', 'Subtitle format', [['srt', 'SRT (works everywhere)'], ['ass', 'ASS (keeps the styling)']], ASS_TRACK_HELP)}
        {hasDub && pick('dub', 'Dub track', [['none', 'Leave out'], ['add', 'Add as a second audio track'], ['replace', 'Replace the original sound']])}
        {choices.dub === 'add' && pick('default_audio', 'Plays first', [['original', 'Original sound'], ['dub', 'Dub']], 'The audio track that plays unless another one is picked in the player.')}
      </div>
      {children}
      <p className="muted">{burned ? 'Burning in re-encodes the video and takes a while.' : "The picture is copied as it is, so this is quick. If a phone or TV can't play the file, burn the subtitles in instead."}</p>
    </MediaJobSection>
  )
}

export function BurnedVideoBlock({ request, reason, opening, startError, onStartError, children }: BlockShare & {
  request: () => { request?: AssExportRequest; error?: string }
  children?: ReactNode
}) {
  const { dramaId } = useStage()
  return (
    <MediaJobSection
      id="burned_video"
      label="Start burned-in video export"
      kind="video"
      hint="Subtitles drawn into the picture"
      note="Burns the subtitles into the source video using the ASS style. This can take a while."
      start={() => {
        const r = request()
        return r.request ? startBurnedVideo(dramaId, r.request) : (r.error ?? 'Fix the ASS style settings first.')
      }}
      blockedReason={reason}
      opening={opening}
      startError={startError}
      onStartError={onStartError}
    >
      {children}
    </MediaJobSection>
  )
}

// Parity E17: the subtitles as a track viewers can switch on and off.
export function SoftsubVideoBlock({ reason, opening, startError, onStartError }: BlockShare) {
  const { dramaId } = useStage()
  const [field, setField] = useState<SoftsubVideoRequest['field']>('en')
  const [format, setFormat] = useState<NonNullable<SoftsubVideoRequest['subtitle_format']>>('srt')
  return (
    <MediaJobSection
      id="softsub_video"
      label="Start subtitle-track video export"
      kind="softsub_video"
      testId="softsub"
      hint="Subtitles the viewer can turn on and off"
      note="Adds the subtitles as a track the viewer can turn on and off; the picture and sound are copied unchanged. MP4 and MKV keep their format, anything else becomes MKV."
      start={() => startSoftsubVideo(dramaId, { field, subtitle_format: format })}
      blockedReason={reason}
      opening={opening}
      startError={startError}
      onStartError={onStartError}
    >
      <Field label="Subtitles">
        <select value={field} onChange={(e) => setField(e.target.value as SoftsubVideoRequest['field'])}>
          <option value="en">English</option>
          <option value="zh">Source language</option>
          <option value="bilingual">Both</option>
        </select>
      </Field>
      <Field
        label="Subtitle format"
        help={format === 'ass' ? `${ASS_TRACK_HELP} The video is saved as MKV, because MP4 cannot hold ASS styling.` : ASS_TRACK_HELP}
      >
        <select value={format} onChange={(e) => setFormat(e.target.value as typeof format)}>
          <option value="srt">SRT (works everywhere)</option>
          <option value="ass">ASS (saved as MKV)</option>
        </select>
      </Field>
    </MediaJobSection>
  )
}

// Parity E19: the dub track in place of (or over) the original audio.
export function DubbedVideoBlock({ reason, opening, startError, onStartError }: BlockShare) {
  const { dramaId } = useStage()
  const [keepOriginal, setKeepOriginal] = useState(false)
  return (
    <MediaJobSection
      id="dubbed_video"
      label="Start dubbed video export"
      kind="dubbed_video"
      testId="dubbed"
      hint="The dub track in place of the original sound"
      note="Replaces the video's sound with the title's existing dub track."
      start={() => startDubbedVideo(dramaId, { keep_original: keepOriginal })}
      blockedReason={reason}
      opening={opening}
      startError={startError}
      onStartError={onStartError}
    >
      <div className="setting-list">
        <Field label="Mix the original audio in quietly underneath">
          <Toggle checked={keepOriginal} onChange={setKeepOriginal} />
        </Field>
      </div>
    </MediaJobSection>
  )
}

// "Mark as exported" (sets the drama's status only).
export function MarkExported() {
  const { dramaId, drama, refetchDrama } = useStage()
  const [error, setError] = useState<unknown>(null)
  const [pending, setPending] = useState(false)
  const [done, setDone] = useState(false)
  const canMark = useHolds('admin.library')
  const exported = done || drama.status === 'exported'
  if (!exported && !canMark) return null
  const mark = () => {
    setPending(true)
    markExported(dramaId)
      .then(
        () => {
          setError(null)
          setDone(true)
          refetchDrama()
        },
        setError,
      )
      .finally(() => setPending(false))
  }
  return (
    <div className="export-actions" data-testid="mark-exported">
      {exported ? (
        <span className="muted" role="status">This title is marked as exported.</span>
      ) : (
        <>
          <button type="button" className={buttonClass('secondary')} disabled={pending} onClick={mark}>
            Mark as exported
          </button>
          <span className="muted">Sets the Library status only; nothing else changes.</span>
        </>
      )}
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
    </div>
  )
}
