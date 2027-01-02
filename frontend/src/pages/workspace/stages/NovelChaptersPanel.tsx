/*
 * NovelChaptersPanel: the chapters saved in a novel title's raw source text
 * (api/routers/novel_files_routes.py, GET .../raw-novel/chapters), so the
 * owner can see what and how many chapters there are and read the raws
 * before translating. Read-only; saving and removing stay in the Raw source
 * novel section.
 *
 * Rows come a page at a time and a preview loads one chapter a slice at a
 * time ("Show all" fetches the rest), so a many-megabyte file never reaches
 * the browser in one response. Titles saved before chapter tracking show as
 * one "Unsplit text" block. The marks say which chapters are already in the
 * text used for translation.
 */
import { featureOn } from '../../../api/features'
import { useFeatures } from '../../../hooks/useFeatures'
import { usePcOnly } from '../../../hooks/usePcOnly'
import { useCallback, useEffect, useRef, useState } from 'react'

import { deleteRawChapter, getRawChapterText, getRawChapters, moveRawChapter, renameRawChapter } from '../../../api/novelChapters'
import { ButtonLink } from '../../../components/Button'
import { ErrorBanner } from '../../../components/ErrorBanner'
import { Section } from '../../../components/Section'
import { SourceLink } from '../../../components/ExternalLink'
import { copyText } from '../../../components/clipboard'
import { buttonClass } from '../../../components/uiClasses'
import { routeHref } from '../../../router'
import type { NovelChapterList, NovelChapterRow, NovelChapterText } from '../../../types/novelChapters'
import { useStage } from '../StageContext'
import { appendChapters, chaptersHeadline, chaptersSummary, loadedLabel, neighbour, optionLabel, rowMeta, rowTitle, translationLine } from './novelChapters'
import { useNovelFilesVersion } from './novelFileEvents'
import './novelChapters.css'

const PAGE = 100
const FIRST_SLICE = 20000
const SLICE = 50000
// "Show all" stops after this many slices and offers itself again, so one
// click on a huge chapter can't pull in the whole file.
const SHOW_ALL_SLICES = 10

interface Preview {
  number: number
  head: NovelChapterText
  text: string
  next: number | null
}

export function NovelChaptersPanel() {
  const features = useFeatures()
  const { dramaId } = useStage()
  const filesVersion = useNovelFilesVersion()
  const [list, setList] = useState<NovelChapterList | null>(null)
  const [rows, setRows] = useState<NovelChapterRow[]>([])
  const [reloads, setReloads] = useState(0)
  const [preview, setPreview] = useState<Preview | null>(null)
  const [loading, setLoading] = useState(false)
  const [notice, setNotice] = useState<string | null>(null)
  const [error, setError] = useState<unknown>(null)
  const requestId = useRef(0)
  // The new title being typed for the open chapter; null while not renaming.
  const [renaming, setRenaming] = useState<string | null>(null)
  // The chapter number a move is waiting to be confirmed for, and whether one is running.
  const [movingTo, setMovingTo] = useState<number | null>(null)
  const [moveBusy, setMoveBusy] = useState(false)
  // Whether a delete is waiting for its confirmation (PC only), reusing moveBusy while it runs.
  const [deleting, setDeleting] = useState(false)
  const pc = usePcOnly()
  // A message to show once the reload that follows a move has cleared the old notice.
  const [afterReload, setAfterReload] = useState<string | null>(null)

  // Bumped by every first-page load, so a "Show more" page fetched for the old list is dropped.
  const listLoad = useRef(0)
  const [moreBusy, setMoreBusy] = useState(false)
  const moreInFlight = useRef(false)

  useEffect(() => {
    let cancelled = false
    listLoad.current += 1
    getRawChapters(dramaId, 0, PAGE).then(
      (l) => {
        if (cancelled) return
        // Again on arrival: a "Show more" pressed while this page was loading asked for the old list's offset.
        listLoad.current += 1
        setList(l)
        setRows(l.chapters)
        setError(null)
      },
      (e: unknown) => !cancelled && setError(e),
    )
    return () => {
      cancelled = true
    }
  }, [dramaId, reloads, filesVersion])

  // A different file (replaced, removed) makes an open preview stale.
  const reloadKey = `${dramaId}|${reloads}|${filesVersion}`
  const [seenReloadKey, setSeenReloadKey] = useState(reloadKey)
  if (seenReloadKey !== reloadKey) {
    setSeenReloadKey(reloadKey)
    setPreview(null)
    setMovingTo(null)
    setDeleting(false)
    setNotice(afterReload)
    setAfterReload(null)
  }
  useEffect(() => {
    requestId.current += 1
  }, [dramaId, reloads, filesVersion])

  const more = useCallback(() => {
    // A second press before the page arrives would ask for the same offset again.
    if (moreInFlight.current) return
    moreInFlight.current = true
    setMoreBusy(true)
    const load = listLoad.current
    getRawChapters(dramaId, rows.length, PAGE).then(
      (l) => load === listLoad.current && setRows((r) => appendChapters(r, l.chapters)),
      (e: unknown) => load === listLoad.current && setError(e),
    ).finally(() => {
      moreInFlight.current = false
      setMoreBusy(false)
    })
  }, [dramaId, rows.length])

  const open = (number: number) => {
    const id = ++requestId.current
    // A name or move waiting for the chapter that was open must not land on the next one.
    setRenaming(null)
    setMovingTo(null)
    setDeleting(false)
    setNotice(null)
    setLoading(true)
    getRawChapterText(dramaId, number, 0, FIRST_SLICE).then(
      (t) => {
        if (id !== requestId.current) return
        setLoading(false)
        setPreview({ number, head: t, text: t.text, next: t.next_offset })
      },
      (e: unknown) => {
        if (id !== requestId.current) return
        setLoading(false)
        setError(e)
      },
    )
  }

  const showAll = async () => {
    if (!preview || preview.next === null) return
    const id = requestId.current
    setLoading(true)
    let text = preview.text
    let next: number | null = preview.next
    try {
      for (let i = 0; i < SHOW_ALL_SLICES && next !== null; i++) {
        const t: NovelChapterText = await getRawChapterText(dramaId, preview.number, next, SLICE)
        if (id !== requestId.current) return
        text += t.text
        next = t.next_offset
      }
      setPreview({ ...preview, text, next })
    } catch (e) {
      if (id === requestId.current) setError(e)
    }
    if (id === requestId.current) setLoading(false)
  }

  const saveRename = async () => {
    if (!preview || renaming === null || !renaming.trim()) return
    try {
      await renameRawChapter(dramaId, preview.number, renaming.trim())
      setRenaming(null)
      setReloads((n) => n + 1)
    } catch (e) {
      setError(e)
    }
  }

  const move = async () => {
    if (!preview || movingTo === null || moveBusy) return
    setMoveBusy(true)
    try {
      const done = await moveRawChapter(dramaId, preview.number, movingTo)
      setAfterReload(done.translation_text_stale
        ? 'Moved. The translation text was not changed because it is not a copy of the saved chapters, so splitting it into lines again would bring the old order back.'
        : 'Moved.')
      setReloads((n) => n + 1)
    } catch (e) {
      setError(e)
      setMovingTo(null)
    }
    setMoveBusy(false)
  }

  const remove = async () => {
    if (!preview || moveBusy) return
    setMoveBusy(true)
    try {
      const done = await deleteRawChapter(dramaId, preview.number, preview.head.title)
      setAfterReload(
        `Deleted “${done.title}” and its ${done.lines_deleted} lines. A copy is in the library's backups/deleted-chapters folder as ${done.snapshot}.` +
          (done.translation_text_stale ? ' The translation text still holds the chapter, because it is not a copy of the saved chapters.' : ''),
      )
      setPreview(null)
      setReloads((n) => n + 1)
    } catch (e) {
      setError(e)
    }
    setDeleting(false)
    setMoveBusy(false)
  }

  const copy = async () => {
    if (!preview) return
    const ok = await copyText(preview.text)
    setNotice(
      !ok
        ? 'Could not copy. Select the text and copy it yourself.'
        : preview.next === null
          ? 'Copied.'
          : `Copied the ${preview.text.length.toLocaleString()} characters shown. Use Show all to copy the rest.`,
    )
  }

  const hasText = !!list && list.present && list.char_count > 0
  const translation = list ? translationLine(list) : ''
  const marks = !!list && list.translation_chars > 0
  const prev = preview && list ? neighbour(preview.number, list.total, -1) : null
  const following = preview && list ? neighbour(preview.number, list.total, 1) : null

  return (
    <section className="panel" aria-label="Saved chapters">
      <Section storageKey="source.novel.chapters" title="Saved chapters" summary={chaptersSummary(list)}>
        <p className="muted" data-testid="chapters-headline">{chaptersHeadline(list)}</p>
        {list && !hasText && featureOn('sources', features) && (
          <div className="actions">
            <ButtonLink href={routeHref({ name: 'sources' })}>Import from Sources</ButtonLink>
          </div>
        )}
        {hasText && translation && <p className="muted" data-testid="chapters-translation">{translation}</p>}
        {hasText && !list.split && (
          <p className="muted">
            Chapter boundaries are not known for this text (saved before chapters were tracked). Chapters imported from now on are listed one by one.
          </p>
        )}
        {hasText && list.split && list.total > 1 && (
          <div className="chapters-nav" role="group" aria-label="Chapter selector">
            <button type="button" className={buttonClass('secondary')} aria-label="Previous chapter" disabled={loading || prev === null} onClick={() => prev !== null && open(prev)}>‹</button>
            <select
              aria-label="Chapter"
              value={preview?.number ?? ''}
              onChange={(e) => e.target.value && open(Number(e.target.value))}
            >
              {!preview && <option value="">Choose a chapter</option>}
              {preview && !rows.some((r) => r.number === preview.number) && (
                <option value={preview.number}>{preview.number}. {preview.head.title || `Chapter ${preview.number}`}</option>
              )}
              {rows.map((r) => (
                <option key={r.number} value={r.number}>{optionLabel(r)}</option>
              ))}
            </select>
            <button type="button" className={buttonClass('secondary')} aria-label="Next chapter" disabled={loading || following === null} onClick={() => following !== null && open(following)}>›</button>
          </div>
        )}
        {hasText && (
          <ul className="chapters-list" aria-label="Saved chapters">
            {rows.map((r) => (
              <li key={r.number} className="chapters-item">
                <button
                  type="button"
                  className="chapters-row"
                  aria-pressed={preview?.number === r.number}
                  onClick={() => open(r.number)}
                >
                  <span className="chapters-num">{r.unsplit && !r.title ? '' : r.number}</span>
                  <span className="chapters-title">{rowTitle(r)}</span>
                  <span className="chapters-meta muted">
                    {r.chars.toLocaleString()} chars{rowMeta(r) ? ` · ${rowMeta(r)}` : ''}
                  </span>
                  {marks && (
                    <span className={`chapters-mark${r.in_translation ? ' chapters-mark-in' : ''}`}>
                      {r.in_translation ? 'In translation text' : 'Not in translation text'}
                    </span>
                  )}
                </button>
                <SourceLink href={r.url} aria-label={`Open chapter page: ${optionLabel(r)}`}>Open chapter page</SourceLink>
              </li>
            ))}
          </ul>
        )}
        {list && rows.length < list.total && (
          <div className="actions">
            <button type="button" disabled={moreBusy} onClick={more}>Show more chapters</button>
            <span className="muted">{rows.length.toLocaleString()} of {list.total.toLocaleString()}</span>
          </div>
        )}
        {preview && (
          <div className="chapters-preview" role="region" aria-label="Chapter preview">
            <h2 className="source-subhead subhead">{preview.head.title || `Chapter ${preview.number}`}</h2>
            <p className="muted">
              <SourceLink href={preview.head.url}>Open chapter page</SourceLink>{preview.head.url ? ' · ' : ''}
              {loadedLabel(preview.text.length, preview.head.chars)}
              {preview.head.in_translation ? ' · in the translation text' : ''}
            </p>
            {renaming !== null && (
              <form className="actions" aria-label="Rename chapter" onSubmit={(e) => { e.preventDefault(); void saveRename() }}>
                <input aria-label="Chapter title" value={renaming} maxLength={200} onChange={(e) => setRenaming(e.target.value)} />
                <button type="submit" className={buttonClass('primary')} disabled={!renaming.trim()}>Save name</button>
                <button type="button" className={buttonClass('secondary')} onClick={() => setRenaming(null)}>Cancel</button>
              </form>
            )}
            {movingTo !== null && (
              <form className="actions" aria-label="Confirm move" onSubmit={(e) => { e.preventDefault(); void move() }}>
                <span>
                  Move chapter {preview.number} to place {movingTo}? Its lines and their translations move with it.
                  Lines with their own times can't be moved.
                </span>
                <button type="submit" className={buttonClass('primary')} disabled={moveBusy}>Move chapter</button>
                <button type="button" className={buttonClass('secondary')} disabled={moveBusy} onClick={() => setMovingTo(null)}>Cancel</button>
              </form>
            )}
            {deleting && (
              <form className="actions" role="alertdialog" aria-label="Confirm delete" onSubmit={(e) => { e.preventDefault(); void remove() }}>
                <span>
                  Delete “{preview.head.title}”? Its text and its lines, with their translations and notes, leave this title;
                  the other chapters stay as they are. A saved copy is kept on the PC. Lines with their own times can't be deleted this way.
                </span>
                <button type="submit" className={buttonClass('danger')} disabled={moveBusy}>Delete this chapter</button>
                <button type="button" className={buttonClass('secondary')} disabled={moveBusy} onClick={() => setDeleting(false)}>Keep it</button>
              </form>
            )}
            <div className="chapters-text" tabIndex={0} data-testid="chapters-text">{preview.text}</div>
            <div className="actions">
              <button type="button" onClick={copy}>Copy</button>
              {preview.head.title && !preview.head.unsplit && renaming === null && (
                <button type="button" onClick={() => setRenaming(preview.head.title)}>Rename</button>
              )}
              {list?.split && !preview.head.unsplit && (
                <>
                  <button type="button" disabled={!prev || moveBusy || movingTo !== null || deleting} onClick={() => setMovingTo(prev)}>Move earlier</button>
                  <button type="button" disabled={!following || moveBusy || movingTo !== null || deleting} onClick={() => setMovingTo(following)}>Move later</button>
                </>
              )}
              {pc !== 'remote' && list?.split && !preview.head.unsplit && !!preview.head.title && (
                <button type="button" disabled={moveBusy || movingTo !== null || deleting} onClick={() => setDeleting(true)}>Delete chapter</button>
              )}
              {preview.next !== null && (
                <button type="button" disabled={loading} onClick={showAll}>Show all</button>
              )}
              <button type="button" onClick={() => setPreview(null)}>Close</button>
            </div>
          </div>
        )}
        {loading && !preview && <p className="muted" role="status">Loading…</p>}
        {notice && <p role="status">{notice}</p>}
        <div className="actions">
          <button type="button" className={buttonClass('ghost', 'sm')} onClick={() => setReloads((n) => n + 1)}>Refresh</button>
        </div>
        <ErrorBanner error={error} onDismiss={() => setError(null)} />
      </Section>
    </section>
  )
}
