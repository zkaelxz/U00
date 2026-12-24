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
 * its Retry is the same save, for those chapters. Both blocks share one useSaveRun, and only
 * the one that started a save shows how it goes.
 */
import { openSaveFolder } from '../../api/savedComics'
import { OpenFolderButton } from '../../components/OpenFolderButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { buttonClass } from '../../components/uiClasses'
import { pluralLocale } from '../../labels'
import type { SeriesChapter, SourceFailedChapter } from '../../types/sources'
import { describeSourceError, failingNote, sourceProgressPercent } from './sourcesFormat'
import {
  MAX_CHAPTERS, importIds, retryNote, saveLabel, saveOutcomeText, saveOutcomeTone, saveReason, saveSummary,
} from './urlImportFormat'
import type { SaveRun as Run } from './useSaveRun'

type CommonProps = {
  run: Run
  display: string
  // An import is running for this series: its job holds the source's pace.
  busy: boolean
}

/** How a save started here is going, and what became of each chapter. */
function SaveRun({ run: { job, running, result, failed }, display }: Pick<CommonProps, 'run' | 'display'>) {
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

export function ChapterSave({ run, display, chapters, selected, busy }: CommonProps & {
  chapters: SeriesChapter[]
  selected: string[]
}) {
  const mine = run.block === 'chosen'
  const saving = mine && run.running
  const ids = importIds(selected, chapters)
  const reason = saveReason(ids.length)
  const start = () => {
    if (reason || run.running || busy) return
    run.save('chosen', ids)
  }
  // The save bar shows only while chapters are selected; a save in progress or its outcomes stay.
  if (ids.length === 0 && !run.shows('chosen')) return null
  return (
    <div className="sources-save" role="group" aria-label="Save as CBZ" data-testid="save-cbz">
      <div className="actions">
        <button type="button" className={buttonClass('secondary')} disabled={!!reason || run.running || busy} onClick={start}>
          {saving ? 'Saving…' : saveLabel(ids.length)}
        </button>
        {saving ? (
          <button type="button" className={buttonClass('secondary')} onClick={() => void run.job.cancel()}>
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
      {mine && <SaveRun run={run} display={display} />}
    </div>
  )
}

export function FailingSaves({ run, display, failing, busy }: CommonProps & { failing: SourceFailedChapter[] }) {
  // A chapter leaves the list when its Retry starts a new count, also when that Retry failed: how it went stays.
  if (failing.length === 0 && !run.shows('failing')) return null
  const mine = run.block === 'failing'
  const held = run.running || busy
  const retry = (which: SourceFailedChapter[]) => run.save('failing', which.slice(0, MAX_CHAPTERS).map((c) => c.chapter_id))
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
                <button type="button" className={buttonClass('secondary', 'sm')} aria-label={`Retry saving ${c.title || c.chapter_id}`} disabled={held} onClick={() => retry([c])}>
                  Retry
                </button>
                <span className="bad">Keeps failing: {failingNote(c)}</span>
              </li>
            ))}
          </ul>
          {failing.length > 1 && (
            <div className="actions">
              <button type="button" className={buttonClass('secondary', 'sm')} disabled={held} onClick={() => retry(failing)}>
                Retry all {failing.length}
              </button>
              {retryNote(failing.length) && <span className="muted">{retryNote(failing.length)}</span>}
            </div>
          )}
        </div>
      )}
      {mine && <SaveRun run={run} display={display} />}
      {mine && run.running && (
        <div className="actions">
          <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => void run.job.cancel()}>
            Cancel
          </button>
        </div>
      )}
    </div>
  )
}
