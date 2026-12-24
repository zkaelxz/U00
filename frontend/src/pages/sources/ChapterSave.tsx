/*
 * "Save N chapters as CBZ" for the open comic series: the ticked chapters
 * are written as CBZ files into the save folder on the PC (the saved_comics
 * folder in the app's data folder, or one picked in Settings), without
 * a drama; they are read in the app under Library tools. One save runs at a time (job
 * sources_save); the server answers per chapter (saved / already saved /
 * failed / not found) and never returns a path. A finished result is shown
 * only for a run started here: the job id is shared by every series.
 *
 * <FailingSaves> lists the chapters a followed series' own saving keeps failing to get;
 * its Retry is the same save, for those chapters.
 */
import { useEffect, useState } from 'react'

import { openSaveFolder } from '../../api/savedComics'
import { SAVE_JOB_ID, startChapterSave } from '../../api/sourcesImport'
import { OpenFolderButton } from '../../components/OpenFolderButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import { useLatest } from '../../hooks/useLatest'
import { pluralLocale } from '../../labels'
import type { SeriesChapter, SourceFailedChapter } from '../../types/sources'
import type { ChapterSaveResult } from '../../types/sourcesImport'
import { describeSourceError, sourceProgressPercent } from './sourcesFormat'
import { MAX_CHAPTERS, failingNote, importIds, saveLabel, saveOutcomeText, saveOutcomeTone, saveReason, saveSummary } from './urlImportFormat'
import { useSourcesJob } from './useSourcesJob'

type CommonProps = {
  source: string
  seriesId: string
  display: string
  // An import is running for this series: its job holds the source's pace.
  busy: boolean
  // A save started here has finished or failed.
  onEnded: () => void
}

function useSaveRun(jobId: string | null, onEnded: () => void) {
  const job = useSourcesJob<ChapterSaveResult>(jobId, { reattachOn409: false })
  const result = job.startedHere && job.status === 'done' && job.result?.kind === 'chapter_save' ? job.result : null
  const failed = job.startedHere && job.status === 'error' ? job.error : null
  const ended = !!result || !!failed
  const tellEnded = useLatest(onEnded)
  useEffect(() => {
    if (ended) tellEnded.current()
  }, [ended, tellEnded])
  return { job, running: job.startedHere && job.status === 'running', result, failed }
}

/** How a save started here is going, and what became of each chapter. */
function SaveRun({ run: { job, running, result, failed }, display }: { run: ReturnType<typeof useSaveRun>; display: string }) {
  return (
    <>
      <ErrorBanner error={job.startError} onDismiss={job.clearStartError} describe={{ serverText: true }} />
      <div aria-live="polite">
        {running && (
          <p data-testid="save-progress">
            {job.message || 'Saving…'}
            {sourceProgressPercent(job.progress)}
          </p>
        )}
        {failed && <p className="warn" role="alert">{describeSourceError(failed, display).text}</p>}
        {result && (
          <div className="sources-outcomes" data-testid="save-outcomes">
            <p className={result.partial ? 'warn' : undefined}>
              <strong>{saveSummary(result)}</strong>
            </p>
            {!!result.handoff && (
              <p className="warn">{display} showed a browser check; the rest was not saved. Try later.</p>
            )}
            <ul className="sources-outcome-list">
              {result.chapters.map((c) => (
                <li key={c.chapter_id}>
                  <span>{c.title || c.chapter_id}</span>
                  <span className={saveOutcomeTone(c.outcome)}>{saveOutcomeText(c)}</span>
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </>
  )
}

export function ChapterSave({ source, seriesId, display, chapters, selected, busy, onEnded }: CommonProps & {
  chapters: SeriesChapter[]
  selected: string[]
}) {
  const run = useSaveRun(SAVE_JOB_ID, onEnded)
  const { job, running } = run
  const ids = importIds(selected, chapters)
  const reason = saveReason(ids.length)
  const start = () => {
    if (reason || running || busy) return
    job.start(() => startChapterSave(source, { series_id: seriesId, chapter_ids: ids }))
  }
  // The save bar shows only while chapters are selected; a save in progress or its outcomes stay.
  if (ids.length === 0 && !running && !run.result && !run.failed) return null
  return (
    <div className="sources-save" role="group" aria-label="Save as CBZ" data-testid="save-cbz">
      <div className="actions">
        <button type="button" className={buttonClass('secondary')} disabled={!!reason || running || busy} onClick={start}>
          {running ? 'Saving…' : saveLabel(ids.length)}
        </button>
        {running ? (
          <button type="button" className={buttonClass('secondary')} onClick={() => void job.cancel()}>
            Cancel
          </button>
        ) : (
          <>
            <span className="muted">
              Saved to the manga folder on the PC. <a href="#/manga">Read saved manga</a>
            </span>
            <OpenFolderButton open={openSaveFolder} size="sm" />
          </>
        )}
      </div>
      <SaveRun run={run} display={display} />
    </div>
  )
}

export function FailingSaves({ source, seriesId, display, failing, busy, onEnded }: CommonProps & { failing: SourceFailedChapter[] }) {
  // Most series have none, so the job is looked up only once there is one. It stays looked up after the list
  // empties: a chapter leaves the list when its Retry starts a new count, also when that Retry failed.
  const [had, setHad] = useState(failing.length > 0)
  if (failing.length > 0 && !had) setHad(true)
  const run = useSaveRun(had ? SAVE_JOB_ID : null, onEnded)
  const { job, running } = run
  if (failing.length === 0 && !running && !run.result && !run.failed) return null
  const retry = (which: SourceFailedChapter[]) =>
    job.start(() => startChapterSave(source, { series_id: seriesId, chapter_ids: which.slice(0, MAX_CHAPTERS).map((c) => c.chapter_id) }))
  return (
    <div className="sources-save" role="group" aria-label="Chapters that keep failing to save" data-testid="save-failing">
      {failing.length > 0 && (
        <div className="sources-outcomes">
          <p className="warn">
            <strong>{pluralLocale(failing.length, 'chapter')} not saved as CBZ.</strong> Later checks try again, less and less often.
          </p>
          <ul className="sources-outcome-list sources-failing">
            {failing.map((c) => (
              <li key={c.chapter_id}>
                <span>{c.title || c.chapter_id}</span>
                <button type="button" className={buttonClass('secondary', 'sm')} aria-label={`Retry saving ${c.title || c.chapter_id}`} disabled={running || busy} onClick={() => retry([c])}>
                  Retry
                </button>
                <span className="bad">Keeps failing: {failingNote(c)}</span>
              </li>
            ))}
          </ul>
          {failing.length > 1 && (
            <div className="actions">
              <button type="button" className={buttonClass('secondary', 'sm')} disabled={running || busy} onClick={() => retry(failing)}>
                Retry all {failing.length}
              </button>
            </div>
          )}
        </div>
      )}
      <SaveRun run={run} display={display} />
      {running && (
        <div className="actions">
          <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => void job.cancel()}>
            Cancel
          </button>
        </div>
      )}
    </div>
  )
}
