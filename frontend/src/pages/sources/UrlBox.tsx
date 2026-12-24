/*
 * UrlBox: what shows under Browse's box for a link typed or pasted there: a
 * check of the site, then, once the link is opened, its preview (S-5, R1: a
 * paced job, sources_url_preview, owned by SearchPanel) and what can be done:
 *
 *   series / chapter link  "Open series" (the chapter is ticked)
 *   novel page             pick a drama, "Import text" (R2, NovelUrlImport)
 *   comic page             pick a drama, "Import pages" (SO06, ComicUrlImport)
 *   video                  pick a drama, download it (R5, PC only, urlmedia_<drama>);
 *                          no adapter: "Identify media" picks a resource (SO08)
 *   unknown                a short explanation
 *
 * A browser check shows a handoff card ("Open in your browser", "Try again",
 * or paste the page source once past the check: PastedSource, SO03, whose
 * preview and novel import read the paste instead of the site); nothing
 * retries by itself. "Will this site work?" (SiteCheck, SO02) checks the
 * typed link once without importing. The link is kept in memory only: a preview
 * found still running on load shows, but importing needs the link again.
 */
import { useEffect, useState } from 'react'

import { hasStatus } from '../../api/client'
import { getMediaStatus } from '../../api/workspace'
import { Badge } from '../../components/Badge'
import { ButtonLink } from '../../components/Button'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import { useJob, useJobRun } from '../../hooks/useJob'
import { usePcOnly } from '../../hooks/usePcOnly'
import type { OpenSeries, SourceSummary } from '../../types/sources'
import type { UrlPreview } from '../../types/sourcesImport'
import type { PastedPreview } from '../../types/sourcesTools'
import type { MediaStatus } from '../../types/workspace'
import { JobPanel } from '../workspace/stages/JobPanel'
import { UrlDownload } from '../workspace/stages/UrlDownload'
import { ComicUrlImport } from './ComicUrlImport'
import { DramaPicker } from './DramaPicker'
import { IdentifyMedia } from './IdentifyMedia'
import { NovelUrlImport } from './NovelUrlImport'
import { PastedSource } from './PastedSource'
import { SiteCheck } from './SiteCheck'
import { useAddToLibrary } from './useAddToLibrary'
import { useDramaList } from './useDramaList'
import { describeSourceError, sourceProgressPercent } from './sourcesFormat'
import { seriesSafeHref } from './sourcesSeries'
import {
  PASTED_COMIC_NOTE, PREVIEW_NOTES, contentTypeLabel, dramaLabel, previewAction, previewFacts, videoDramas,
} from './urlImportFormat'
import type { SourcesJob } from './useSourcesJob'

type Props = {
  // The link in the box, once it can be opened.
  typed: string | null
  // The link the preview is for (null: none opened yet, or a preview found running on load).
  url: string | null
  job: SourcesJob<UrlPreview>
  // Source name -> display name.
  display: (name: string) => string
  onOpen: (url: string) => void
  onOpenSeries: (s: OpenSeries, chapterId: string | null) => void
  onClear: () => void
  // The sites, so a series link can be added to the Library in one press.
  sources: SourceSummary[]
}

const isHandoff = (e: unknown) =>
  hasStatus(e, 409) && !!(e.details as { handoff?: unknown } | null)?.handoff

export function UrlBox({ typed, url, job, display, onOpen, onOpenSeries, onClear, sources }: Props) {
  // SO03: a preview read from page source pasted after a verification page.
  const [pasted, setPasted] = useState<{ url: string; html: string; preview: PastedPreview } | null>(null)
  const running = job.status === 'running'
  if (running && pasted) setPasted(null)
  // A preview found on load shows only if it was still running: a finished one would come back on every visit.
  const [seenRunning, setSeenRunning] = useState(false)
  if (running && !seenRunning) setSeenRunning(true)
  const looking = url !== null || (seenRunning && (running || job.status === 'done'))
  if (!typed && !looking) return null

  const link = typed ?? url
  const failed = job.startedHere && job.status === 'error' ? job.error : null
  const preview = looking && job.status === 'done' && job.result?.kind === 'url_preview' ? job.result : null

  return (
    <div className="sources-url">
      {!looking && <p className="muted">A series, chapter, novel or video page. Baihe checks what it is first; nothing is imported yet.</p>}
      <div className="sources-url-tools">
        <SiteCheck url={link ?? ''} disabled={!link} />
        {/* A running look has its own Cancel. */}
        {!running && <button type="button" className={buttonClass('ghost', 'sm')} onClick={onClear}>Clear link</button>}
      </div>

      <div aria-live="polite" className="sources-running">
        {running && (
          <div className="sources-url-running">
            <progress value={job.progress ?? undefined} max={1} aria-label="Preview progress" />
            <p>
              {job.message || 'Checking the link…'}
              {sourceProgressPercent(job.progress)} ·{' '}
              <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => void job.cancel()}>
                Cancel
              </button>
            </p>
          </div>
        )}
      </div>
      <ErrorBanner error={job.startError} onDismiss={job.clearStartError} describe={{ serverText: true }} />
      {pasted ? (
        <PreviewCard
          key={`pasted:${pasted.url}`}
          preview={pasted.preview}
          url={pasted.url}
          html={pasted.html}
          display={display}
          onOpenSeries={onOpenSeries}
          sources={sources}
        />
      ) : failed && isHandoff(failed) ? (
        <HandoffCard
          error={failed}
          onRetry={url ? () => onOpen(url) : undefined}
          onPasted={url ? (html, p) => setPasted({ url, html, preview: p }) : undefined}
          url={url}
        />
      ) : (
        failed && (
          <p className="warn source-error" role="alert">
            {describeSourceError(failed, 'The site').text}
          </p>
        )
      )}
      {preview && !pasted && (
        <PreviewCard key={url ?? ''} preview={preview} url={url} display={display} onOpenSeries={onOpenSeries} sources={sources} />
      )}
    </div>
  )
}

function HandoffCard({ error, onRetry, onPasted, url }: {
  error: unknown
  onRetry?: () => void
  onPasted?: (html: string, p: PastedPreview) => void
  url: string | null
}) {
  const copy = describeSourceError(error, 'The site')
  return (
    <div className="sources-card sources-handoff" role="alert">
      <p>{copy.text}</p>
      <p className="muted">
        {onPasted && url
          ? "Getting past the check in your own browser doesn't change what Baihe's own fetch sees. Open the page there, get past the check, then paste its page source below, or send the page with the browser extension."
          : "Getting past the check in your own browser doesn't change what Baihe's own fetch sees. Open the page there, get past the check, then send the page with the browser extension."}
      </p>
      <div className="actions">
        {copy.openUrl && (
          <ButtonLink href={copy.openUrl} target="_blank" rel="noopener noreferrer">
            Open in your browser ↗
          </ButtonLink>
        )}
        {onRetry && (
          <button type="button" className={buttonClass('secondary')} onClick={onRetry}>
            Try again
          </button>
        )}
      </div>
      {onPasted && url && <PastedSource url={url} onPreview={onPasted} />}
    </div>
  )
}

function PreviewCard({ preview: p, url, html = null, display, onOpenSeries, sources }: {
  preview: UrlPreview
  url: string | null
  // SO03: the pasted page source this preview was read from.
  html?: string | null
  display: (name: string) => string
  onOpenSeries: Props['onOpenSeries']
  sources: SourceSummary[]
}) {
  const library = useAddToLibrary(sources)
  const action = previewAction(p)
  const facts = previewFacts(p)
  const link = seriesSafeHref(p.display_url)
  const title = p.title?.trim() || p.chapter?.trim() || 'Untitled page'
  const needLink = (action === 'novel' || action === 'video' || action === 'comic') && !url
  return (
    <article className="sources-card sources-preview" aria-label="Link preview" data-testid="url-preview">
      <div className="sources-series-head">
        <h2>{title}</h2>
        <Badge tone="info">{contentTypeLabel(p.content_type)}</Badge>
      </div>
      {facts.length > 0 && <p className="sources-meta">{facts.join(' · ')}</p>}
      {p.notes.length > 0 && (
        <ul className="sources-notes">
          {p.notes.map((n, i) => (
            <li key={i}>{n}</li>
          ))}
        </ul>
      )}
      {link && <p className="muted sources-link">{link}</p>}
      {html && <p className="muted">Read from the page source you pasted.</p>}

      {action === 'series' && p.adapter && p.series_id && (
        <div className="actions">
          <button
            type="button"
            className={buttonClass('primary')}
            onClick={() => onOpenSeries({ source: p.adapter!, series_id: p.series_id!, title: p.title ?? '' }, p.chapter_id)}
          >
            Open series
          </button>
          {url && library.action({ source: p.adapter, series_id: p.series_id, url }, p.title?.trim() || p.series_id)}
          <span className="muted">
            On {display(p.adapter)}
            {p.chapter_id ? '; this chapter will be ticked.' : '.'}
          </span>
        </div>
      )}
      {needLink && <p className="muted">Paste the link again and press Open link to import it.</p>}
      {action === 'novel' && url && <NovelUrlImport url={url} html={html} title={title} language={p.language} />}
      {action === 'video' && url && <VideoImport url={url} html={html} identify={!p.adapter} />}
      {action === 'comic' && url && !html && <ComicUrlImport url={url} title={title} language={p.language} />}
      {action === 'comic' && html && <p className="muted">{PASTED_COMIC_NOTE}</p>}
      {action === 'unknown' && <p className="muted">{PREVIEW_NOTES[action]}</p>}
    </article>
  )
}

function VideoImport({ url, html, identify }: { url: string; html: string | null; identify: boolean }) {
  const dramas = useDramaList()
  // SO08: a resource picked on the page, downloaded instead of the page link.
  const [picked, setPicked] = useState<string | null>(null)
  const [dramaId, setDramaId] = useState<number | null>(null)
  const [media, setMedia] = useState<MediaStatus | null>(null)
  const [mediaError, setMediaError] = useState<unknown>(null)
  const [jobId, setJobId, runKey] = useJobRun()
  const { job, done, error: pollError } = useJob(jobId, { runKey })
  const busy = jobId !== null && !done && !pollError
  const list = dramas.items ? videoDramas(dramas.items) : null
  const drama = list?.find((d) => d.id === dramaId) ?? null
  const remote = usePcOnly() === 'remote'

  useEffect(() => {
    if (!dramaId) return
    let live = true
    getMediaStatus(dramaId).then(
      (m) => live && setMedia(m),
      (e: unknown) => live && setMediaError(e),
    )
    return () => {
      live = false
    }
  }, [dramaId])

  if (remote) return null

  const choose = (id: number | null) => {
    // The shown download belongs to the drama it was started for.
    setJobId(null)
    setMedia(null)
    setMediaError(null)
    setDramaId(id)
  }

  return (
    <div className="sources-import" role="group" aria-label="Download video">
      <DramaPicker
        dramas={list}
        value={dramaId}
        onChange={choose}
        disabled={busy}
        help="Audio drama or streamer VOD titles only."
      />
      <ErrorBanner error={dramas.error ?? mediaError} />
      {identify && <IdentifyMedia url={url} html={html} disabled={busy} onPick={setPicked} />}
      {drama && media && media.drama_id === drama.id && (
        <UrlDownload
          key={drama.id}
          dramaId={drama.id}
          hasAudio={media.has_audio}
          hasSourceVideo={media.has_source_video}
          readsBurnedInSubtitles={media.reads_burned_in_subtitles}
          url={picked ?? url}
          busy={busy}
          onStarted={setJobId}
        />
      )}
      {jobId && (
        <>
          <JobPanel job={job} pollError={pollError} />
          {drama && done && (
            <ButtonLink href={`#/drama/${drama.id}/source`}>Open {dramaLabel(drama)} in the workspace</ButtonLink>
          )}
        </>
      )}
    </div>
  )
}
