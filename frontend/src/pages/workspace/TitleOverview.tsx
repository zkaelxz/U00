/** The Overview, Activity and Files tabs of an audio or video title's own page. */
import { useEffect, useState } from 'react'

import { mediaStreamUrl } from '../../api/media'
import { listVersions } from '../../api/review'
import type { SeriesPageData } from '../../api/series'
import { getMediaStatus } from '../../api/workspace'
import { ButtonLink } from '../../components/Button'
import { badgeClass, buttonClass } from '../../components/uiClasses'
import { useJobs } from '../../hooks/useJobs'
import { routeHref } from '../../router'
import { jobName, jobOutcomeText, shownStatus, type JobRecord } from '../../types/jobs'
import type { VersionItem } from '../../types/review'
import type { TitleOverview } from '../../types/workspace'
import { activeJobsFor, jobPercent } from './jobPillState'
import { SettingSources } from './SettingSources'
import { CompareVersions } from './stages/review/ReviewChecks'
import { useTitleSpeakers } from './stages/review/useTitleSpeakers'
import { StepRow, type TitleProgressInput } from './TitleTop'
import { costText, episodeWindow, madeText, stripItems, versionsText } from './titleOverviewModel'
import { sortedEpisodes } from './titleView'

export function OverviewPanel({ id, progress, facts, series, refreshKey, onActivity }: {
  id: number
  progress: TitleProgressInput
  facts: TitleOverview | null
  series: SeriesPageData | null
  /** Changes when a job finishes, which may have saved a new version. */
  refreshKey: number
  onActivity: () => void
}) {
  const [versions, setVersions] = useState<VersionItem[]>([])
  const [comparing, setComparing] = useState(false)
  useEffect(() => {
    let cancelled = false
    // Versions are a summary here; a failed read only leaves the row out.
    listVersions(id).then((v) => !cancelled && setVersions(v), () => undefined)
    return () => {
      cancelled = true
    }
  }, [id, refreshKey])
  const speakers = useTitleSpeakers(id, true) ?? []
  const made = facts ? madeText(facts.made) : null

  return (
    <div className="title-overview">
      <StepRow id={id} input={progress} openStep={null} />
      <div className="panel title-facts-card">
        <dl className="title-facts">
          {made && (
            <div><dt>Made</dt><dd data-testid="title-made">{made}</dd></div>
          )}
          {facts && (
            <div>
              <dt>Cost</dt>
              <dd data-testid="title-cost">
                {costText(facts.cost)} · <button type="button" className="link" onClick={onActivity}>Activity ›</button>
              </dd>
            </div>
          )}
          {versions.length > 0 && (
            <div>
              <dt>Versions</dt>
              <dd data-testid="title-versions">
                {versionsText(versions)}
                {versions.length >= 2 && (
                  <button type="button" className={buttonClass('secondary', 'sm', 'title-facts-compare')} aria-expanded={comparing} onClick={() => setComparing((c) => !c)}>
                    Compare
                  </button>
                )}
              </dd>
            </div>
          )}
          {speakers.length > 0 && (
            <div>
              <dt>Speakers</dt>
              <dd className="title-facts-pills" data-testid="title-speakers">
                {speakers.map((s) => <span key={s} className={badgeClass('accent')}>{s}</span>)}
              </dd>
            </div>
          )}
          {series && series.titles.length > 1 && (
            <div><dt>Episodes</dt><dd><EpisodesStrip id={id} series={series} /></dd></div>
          )}
        </dl>
        {comparing && versions.length >= 2 && <CompareVersions dramaId={id} versions={versions} />}
      </div>
    </div>
  )
}

/** The series' episodes in order as one scrolling row, this one marked, each with ✓ or the progress of a job on it. */
function EpisodesStrip({ id, series }: { id: number; series: SeriesPageData }) {
  const { jobs } = useJobs()
  const items = stripItems(sortedEpisodes(series.titles).map((t) => {
    const running = activeJobsFor(jobs ?? [], t.id)[0]
    return {
      id: t.id,
      title: t.title_en || t.title_zh || `Title #${t.id}`,
      episode: t.episode_number,
      translated: t.line_count > 0 && t.translated_count >= t.line_count,
      ...(running ? { making: jobPercent(running.progress) } : {}),
    }
  }))
  const [all, setAll] = useState(false)
  const { shown, hidden } = all ? { shown: items, hidden: 0 } : episodeWindow(items, id)
  return (
    <div className="title-episodes-wrap">
      <ol className="title-episodes" aria-label="Episodes">
        {shown.map((e) => (
          <li key={e.id}>
            <a href={routeHref({ name: 'drama', id: e.id, stage: null })} aria-current={e.id === id ? 'page' : undefined}>
              {e.name}
              {e.state && <span className="muted"> {e.state}</span>}
            </a>
          </li>
        ))}
      </ol>
      {hidden > 0 && (
        <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => setAll(true)}>
          Show all {items.length} episodes
        </button>
      )}
    </div>
  )
}

const when = (job: JobRecord) => job.finished_at ?? job.updated_at ?? job.started_at ?? 0

const dayTime = (seconds: number) =>
  new Date(seconds * 1000).toLocaleString(undefined, { day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' })

/** What has run on this title, newest first, as the app's job list still holds it, under what it has cost. */
export function ActivityPanel({ id, facts }: { id: number; facts: TitleOverview | null }) {
  const { jobs } = useJobs()
  const mine = (jobs ?? []).filter((j) => j.drama_id === id).sort((a, b) => when(b) - when(a))
  return (
    <div className="title-activity">
      {facts && <p data-testid="activity-cost">{costText(facts.cost)}</p>}
      {mine.length === 0 ? (
        <p className="muted">No recent work on this title.</p>
      ) : (
        <ul className="title-activity-list" aria-label="Recent work">
          {mine.map((j) => {
            const percent = shownStatus(j) === 'running' ? jobPercent(j.progress) : null
            return (
              <li key={j.job_id}>
                <span>{jobName(j)}</span>
                <span className="muted">
                  {jobOutcomeText(j) ?? (percent !== null ? `Running ${percent}%` : shownStatus(j))}
                  {when(j) > 0 && ` · ${dayTime(when(j))}`}
                </span>
              </li>
            )
          })}
        </ul>
      )}
    </div>
  )
}

/** The title's source video, its media and exports, and where its settings come from (Open folder is in the ⋯ menu). */
export function FilesPanel({ id }: { id: number }) {
  const [hasVideo, setHasVideo] = useState<boolean | null>(null)
  useEffect(() => {
    let cancelled = false
    getMediaStatus(id).then((s) => !cancelled && setHasVideo(!!s.has_source_video), () => !cancelled && setHasVideo(false))
    return () => {
      cancelled = true
    }
  }, [id])
  return (
    <div className="title-files">
      {hasVideo && <video className="title-files-video" controls preload="metadata" src={mediaStreamUrl(id, 'video')} />}
      <div className="actions">
        <ButtonLink href={routeHref({ name: 'drama', id, stage: 'source', tab: 'add' })}>Add or change media</ButtonLink>
        <ButtonLink href={routeHref({ name: 'drama', id, stage: 'export' })}>Export subtitles</ButtonLink>
      </div>
      <SettingSources id={id} />
    </div>
  )
}
