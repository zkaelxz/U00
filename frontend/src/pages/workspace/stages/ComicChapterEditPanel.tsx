import { useEffect, useState } from 'react'

import { deleteComicChapters, reorderComicChapters } from '../../../api/comicChapterEdit'
import { getRestructure } from '../../../api/titleRestructure'
import { ErrorBanner } from '../../../components/ErrorBanner'
import { Section } from '../../../components/Section'
import { buttonClass } from '../../../components/uiClasses'
import { usePcOnly } from '../../../hooks/usePcOnly'
import type { TitleRestructureChapter } from '../../../types/titleRestructure'
import { useStage } from '../StageContext'
import { chapterSize } from './titleRestructureModel'
import { deleteQuestion, moveChapter, sortedByNumber } from './comicChapterEditModel'
import './titleRestructure.css'

// Put a comic title's chapters in a different order, or delete single chapters. PC only, as moving
// chapters is: the delete moves picture files on disk.
export function ComicChapterEditPanel() {
  const pc = usePcOnly()
  const [open, setOpen] = useState(false)
  if (pc === 'remote') return null
  return (
    <section className="panel" aria-label="Reorder or delete chapters">
      <Section
        title="Reorder or delete chapters"
        summary="Change the reading order, or delete one chapter"
        onToggle={setOpen}
      >
        {open && <EditBody />}
      </Section>
    </section>
  )
}

function EditBody() {
  const { dramaId, refetchDrama } = useStage()
  const [chapters, setChapters] = useState<TitleRestructureChapter[] | null>(null)
  const [reloads, setReloads] = useState(0)
  const [asking, setAsking] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [done, setDone] = useState<string | null>(null)
  const [warnings, setWarnings] = useState<string[]>([])
  const [error, setError] = useState<unknown>(null)

  useEffect(() => {
    let cancelled = false
    getRestructure(dramaId).then(
      (r) => !cancelled && setChapters(r.kind === 'comic' ? r.chapters : []),
      (e: unknown) => !cancelled && setError(e),
    )
    return () => {
      cancelled = true
    }
  }, [dramaId, reloads])

  if (!chapters) return error ? <ErrorBanner error={error} onDismiss={() => setError(null)} /> : <p className="muted">Loading chapters…</p>

  const run = (work: Promise<unknown>, after: () => void) => {
    setBusy(true)
    setError(null)
    setDone(null)
    setWarnings([])
    work.then(
      () => {
        setBusy(false)
        after()
        setAsking(null)
        setReloads((n) => n + 1)
        refetchDrama()
      },
      (e: unknown) => {
        setBusy(false)
        setAsking(null)
        setError(e)
        setReloads((n) => n + 1) // the list the person saw may be stale
      },
    )
  }
  const ids = chapters.map((c) => c.id)
  const reorder = (order: string[]) => run(reorderComicChapters(dramaId, order), () => setDone('Order saved.'))
  const byNumber = sortedByNumber(chapters)
  const remove = (c: TitleRestructureChapter) =>
    run(
      deleteComicChapters(dramaId, [c.id]).then((r) => {
        setWarnings(r.warnings)
        setDone(
          `Deleted “${c.title}”. A copy of the database and its pictures were saved in the library's ` +
            `backups/deleted-chapters folder as ${r.snapshot}.`,
        )
      }),
      () => undefined,
    )

  return (
    <div className="title-restructure" data-testid="comic-chapter-edit">
      {chapters.length === 0 && <p className="muted">This title has no chapters yet.</p>}
      {chapters.length > 1 && byNumber && byNumber.join() !== ids.join() && (
        <div className="actions">
          <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy} onClick={() => reorder(byNumber)}>
            Sort by chapter number
          </button>
        </div>
      )}
      <ul className="title-restructure-edit-list">
        {chapters.map((c, i) => (
          <li key={c.id}>
            <span className="title-restructure-name">{c.title}</span>
            <span className="muted">{chapterSize(c)}</span>
            <span className="title-restructure-edit-actions">
              <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy || i === 0} aria-label={`Move “${c.title}” earlier`} onClick={() => reorder(moveChapter(ids, i, -1))}>
                Move earlier
              </button>
              <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy || i === chapters.length - 1} aria-label={`Move “${c.title}” later`} onClick={() => reorder(moveChapter(ids, i, 1))}>
                Move later
              </button>
              <button type="button" className={buttonClass('danger', 'sm')} disabled={busy} aria-label={`Delete “${c.title}”`} onClick={() => setAsking(c.id)}>
                Delete
              </button>
            </span>
            {asking === c.id && (
              <div className="title-restructure-preview" role="alertdialog" aria-label="Confirm delete">
                <p>{deleteQuestion(c)}</p>
                <div className="actions">
                  <button type="button" className={buttonClass('danger', 'sm')} disabled={busy} onClick={() => remove(c)}>
                    Delete this chapter
                  </button>
                  <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy} onClick={() => setAsking(null)}>
                    Keep it
                  </button>
                </div>
              </div>
            )}
          </li>
        ))}
      </ul>
      {done && <p role="status">{done}</p>}
      {warnings.map((w) => <p key={w} className="warn">{w}</p>)}
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
    </div>
  )
}
