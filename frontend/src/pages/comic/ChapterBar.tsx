/*
 * The comic viewer's chapter row: a chapter selector with previous / next
 * chapter, "Page 3 of 24" within the chapter beside the overall position, the
 * "Show hidden (n)" toggle, and a Chapters & pages sheet (read only this
 * chapter, hide or restore pages that are not part of the story). Chapter
 * titles are the source's own and rendered as text only.
 */
import { useRef, useState } from 'react'

import { comicApi } from '../../api/comic'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Sheet } from '../../components/Sheet'
import { SourceLink } from '../../components/ExternalLink'
import { featureOn } from '../../api/features'
import { useFeatures } from '../../hooks/useFeatures'
import { SourceChapterList } from './SourceChapterList'
import type { ComicChapter, ComicChapterMarks, ComicPageInfo, ComicResliceResult } from '../../types/comic'
import {
  chapterIndex,
  chapterLabel,
  chapterStart,
  coverPageIds,
  nextUnread,
  optionText,
  positionOf,
  type ChapterPrefs,
} from './chapterLogic'

type Props = {
  dramaId: number
  pages: ComicPageInfo[]
  chapters: ComicChapter[]
  current: number
  visible: number[]
  prefs: ChapterPrefs
  hiddenCount: number
  onPrefs: (next: ChapterPrefs) => void
  onGo: (ordinal: number) => void
  // Pages were hidden or restored: reload the list.
  onChanged: () => void
  // Chapters were marked read, unread or bookmarked.
  onMarks: (marks: ComicChapterMarks) => void
  // Phone: only the chapter picker stays in the bar; the rest moves into the Chapters & pages sheet so the top bar stays slim.
  compact?: boolean
  // Phone: the reader's Chapters button asks for the sheet by changing this number.
  openSignal?: number
}

export function ChapterBar({ dramaId, pages, chapters, current, visible, prefs, hiddenCount, onPrefs, onGo, onChanged, onMarks, compact = false, openSignal = 0 }: Props) {
  const features = useFeatures()
  // The page and chapter the sheet was opened on: opening a modal can shift the
  // layout and move the reading position, and "Hide" must act on what was seen.
  const [target, setTarget] = useState<{ page: ComicPageInfo; ordinal: number; chapter: ComicChapter | null; index: number } | null>(null)
  const open = target !== null
  // Closing the sheet returns focus to the "..." button, which is not sticky and so
  // scrolls the page back to the top; the reading position is put back after it.
  const openY = useRef(0)
  const closeSheet = () => {
    setTarget(null)
    setRecut(null)
    const y = openY.current
    requestAnimationFrame(() => window.scrollTo(0, y))
  }
  const [lastSignal, setLastSignal] = useState(openSignal)
  const [edge, setEdge] = useState('1')
  const [newTitle, setNewTitle] = useState('')
  const [coverRange, setCoverRange] = useState('')
  const [busy, setBusy] = useState(false)
  const [recut, setRecut] = useState<ComicResliceResult | null>(null)
  const [error, setError] = useState<unknown>(null)

  const page = pages[current - 1]
  const at = chapterIndex(chapters, page?.chapter_id)
  const chapter = at >= 0 ? chapters[at] : null
  const pos = positionOf(pages, current, visible)
  const multi = chapters.length > 1
  const n = Math.min(100, Math.max(1, Math.floor(Number(edge)) || 1))

  const jump = (i: number) => {
    const target = chapters[i]
    if (target) onGo(chapterStart(target, visible))
  }

  // Opening from the reader's Chapters button: derived while rendering, so no extra effect pass.
  if (openSignal !== lastSignal) {
    setLastSignal(openSignal)
    if (page) setTarget({ page, ordinal: current, chapter: chapter ?? null, index: at })
  }

  const startChapter = async (pageId: number) => {
    setBusy(true)
    setError(null)
    try {
      await comicApi.startChapter(dramaId, { page_id: pageId, title: newTitle.trim() })
      setNewTitle('')
      closeSheet()
      onChanged()
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }

  const reslice = async (chapterId: string, confirm: boolean) => {
    setBusy(true)
    setError(null)
    try {
      const result = await comicApi.reslice(dramaId, { chapter_id: chapterId, confirm })
      if (confirm) {
        setRecut(null)
        closeSheet()
        onChanged()
      } else {
        setRecut(result)
      }
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }

  const hide = async (hidden: boolean, body: { page_ids?: number[]; chapter_id?: string; edge?: 'first' | 'last' | 'all'; count?: number }) => {
    setBusy(true)
    setError(null)
    try {
      await comicApi.setVisibility(dramaId, { hidden, ...body })
      closeSheet()
      onChanged()
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }

  const setCovers = async (cover: boolean, pageIds: number[]) => {
    setBusy(true)
    setError(null)
    try {
      await comicApi.setCovers(dramaId, { cover, page_ids: pageIds })
      closeSheet()
      onChanged()
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }

  const mark = async (chapterIds: string[], change: { read?: boolean; bookmarked?: boolean }) => {
    setBusy(true)
    setError(null)
    try {
      onMarks(await comicApi.markChapters(dramaId, { chapter_ids: chapterIds, ...change }))
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }
  const unreadAt = nextUnread(chapters, at)
  // The sheet keeps the chapter it was opened on; its marks are read from the live list.
  const marked = target?.chapter ? chapters.find((c) => c.id === target.chapter?.id) ?? null : null

  const sheetPage = target?.page
  const sheetChapter = target?.chapter ?? null
  const chapterHidden = sheetChapter?.hidden_count ?? 0
  const coverIds = sheetChapter ? coverPageIds(pages, sheetChapter.id, coverRange) : []
  const guessed = sheetChapter ? pages.filter((p) => p.chapter_id === sheetChapter.id && p.cover_guess && !p.cover && !p.hidden) : []
  const chapterCovers = sheetChapter ? pages.filter((p) => p.chapter_id === sheetChapter.id && p.cover).map((p) => p.id) : []
  const nextUnreadButton = (
    <button type="button" data-testid="comic-next-unread" onClick={() => jump(unreadAt)}>Next unread</button>
  )
  const showHiddenButton = (
    <button type="button" aria-pressed={prefs.showHidden} onClick={() => onPrefs({ ...prefs, showHidden: !prefs.showHidden })}>
      {prefs.showHidden ? 'Hide' : 'Show'} hidden ({hiddenCount})
    </button>
  )
  return (
    <div className={compact ? 'comic-chapters-sheet-only' : 'comic-chapters'} role="group" aria-label="Chapters" data-testid="comic-chapters">
      {!compact && (
        <>
      {multi && (
        <>
          <button type="button" aria-label="Previous chapter" disabled={at <= 0} onClick={() => jump(at - 1)}>‹</button>
          <select aria-label="Chapter" value={chapter?.id ?? ''} onChange={(e) => jump(chapterIndex(chapters, e.target.value))}>
            {chapters.map((c, i) => (
              <option key={c.id} value={c.id}>{optionText(c, i, prefs.showHidden)}</option>
            ))}
          </select>
          <button type="button" aria-label="Next chapter" disabled={at < 0 || at >= chapters.length - 1} onClick={() => jump(at + 1)}>›</button>
          {!compact && unreadAt >= 0 && nextUnreadButton}
        </>
      )}
      {multi && !compact && (
        <span
          className="comic-chapter-pos"
          data-testid="comic-chapter-pos"
          aria-label={`Page ${pos.inChapter} of ${pos.chapterTotal} in this chapter, ${pos.overall} of ${pos.overallTotal} overall`}
        >
          Page {pos.inChapter} of {pos.chapterTotal} <span className="muted">({pos.overall}/{pos.overallTotal})</span>
        </span>
      )}
      {!compact && <SourceLink href={chapter?.url}>Open chapter page</SourceLink>}
      {!compact && hiddenCount > 0 && showHiddenButton}
      <button
        type="button"
        aria-label="Chapters and pages"
        aria-haspopup="dialog"
        onClick={() => {
          openY.current = window.scrollY
          setTarget({ page, ordinal: current, chapter, index: at })
        }}
      >
        ⋯
      </button>
        </>
      )}

      <Sheet open={open} title="Chapters & pages" onClose={closeSheet}>
        <div className="stack comic-chapter-tools">
          <ErrorBanner error={error} onDismiss={() => setError(null)} />
          {compact && multi && (
            <div className="comic-chapters" role="group" aria-label="Choose chapter">
              <button type="button" aria-label="Previous chapter" disabled={at <= 0} onClick={() => { closeSheet(); jump(at - 1) }}>‹</button>
              <select aria-label="Chapter" value={chapter?.id ?? ''} onChange={(e) => { closeSheet(); jump(chapterIndex(chapters, e.target.value)) }}>
                {chapters.map((c, i) => (
                  <option key={c.id} value={c.id}>{optionText(c, i, prefs.showHidden)}</option>
                ))}
              </select>
              <button type="button" aria-label="Next chapter" disabled={at < 0 || at >= chapters.length - 1} onClick={() => { closeSheet(); jump(at + 1) }}>›</button>
            </div>
          )}
          {compact && (
            <div className="actions">
              <SourceLink href={chapter?.url}>Open chapter page</SourceLink>
              {hiddenCount > 0 && showHiddenButton}
              {multi && unreadAt >= 0 && nextUnreadButton}
            </div>
          )}
          {multi && (
            <Field label="Read only this chapter" help="Stops at the end of the chapter instead of reading on into the next.">
              <input
                type="checkbox"
                checked={prefs.chapterOnly}
                onChange={(e) => onPrefs({ ...prefs, chapterOnly: e.target.checked })}
              />
            </Field>
          )}
          {marked && (
            <div className="actions" data-testid="comic-chapter-marks">
              <button type="button" disabled={busy} onClick={() => void mark([marked.id], { read: !marked.read })}>
                {marked.read ? 'Mark unread' : 'Mark read'}
              </button>
              <button type="button" disabled={busy} onClick={() => void mark([marked.id], { bookmarked: !marked.bookmarked })}>
                {marked.bookmarked ? 'Remove bookmark' : 'Bookmark'}
              </button>
              {(target?.index ?? 0) > 0 && (
                <button type="button" disabled={busy} onClick={() => void mark(chapters.slice(0, (target?.index ?? 0) + 1).map((c) => c.id), { read: true })}>
                  Mark this and earlier read
                </button>
              )}
            </div>
          )}
          {open && featureOn('sources', features) && <SourceChapterList dramaId={dramaId} onImported={onChanged} />}
          <p className="muted">
            Hide credit and promo pages that are not part of the story. They stay saved, are skipped when translating, and can be restored.
          </p>
          <div className="actions">
            {sheetPage?.hidden ? (
              <button type="button" disabled={busy} onClick={() => void hide(false, { page_ids: [sheetPage.id] })}>
                Restore page {target?.ordinal}
              </button>
            ) : (
              <button type="button" disabled={busy || !sheetPage} onClick={() => sheetPage && void hide(true, { page_ids: [sheetPage.id] })}>
                Hide page {target?.ordinal}
              </button>
            )}
          </div>
          {sheetPage && !(sheetChapter?.known && sheetPage.chapter_page === 1) && (
            <>
              <Field label="Name for the new chapter" help="Optional. Left blank, it is numbered.">
                <input type="text" maxLength={200} value={newTitle} onChange={(e) => setNewTitle(e.target.value)} />
              </Field>
              <div className="actions">
                <button type="button" disabled={busy} onClick={() => void startChapter(sheetPage.id)}>
                  Start a new chapter at page {target?.ordinal}
                </button>
              </div>
            </>
          )}
          {sheetChapter && (
            <>
              <Field
                label={`Cover pages in ${chapterLabel(sheetChapter, target?.index ?? 0)}`}
                help="Page numbers in this chapter, such as 1-3 or 1, 4. A cover stays as drawn and is skipped when translating."
              >
                <input type="text" maxLength={60} value={coverRange} onChange={(e) => setCoverRange(e.target.value)} />
              </Field>
              {guessed.length > 0 && (
                <div className="actions">
                  <button type="button" disabled={busy} onClick={() => void setCovers(true, guessed.map((p) => p.id))}>
                    Looks like a cover: mark {guessed.length === 1 ? `page ${guessed[0].chapter_page}` : `pages ${guessed.map((p) => p.chapter_page).join(', ')}`}
                  </button>
                </div>
              )}
              <div className="actions">
                <button type="button" disabled={busy || coverIds.length === 0} onClick={() => void setCovers(true, coverIds)}>
                  Mark as covers ({coverIds.length})
                </button>
                <button type="button" disabled={busy || chapterCovers.length === 0} onClick={() => void setCovers(false, chapterCovers)}>
                  Clear covers in this chapter{chapterCovers.length ? ` (${chapterCovers.length})` : ''}
                </button>
              </div>
              <p className="muted">
                Some sites cut a long strip into pages right through a speech bubble. This joins those pages and cuts again only between panels.
              </p>
              <div className="actions">
                <button type="button" disabled={busy} onClick={() => void reslice(sheetChapter.id, false)}>
                  Check this chapter for cut bubbles
                </button>
              </div>
              {recut && (
                <div className="stack" data-testid="comic-recut">
                  {recut.runs === 0 ? (
                    <p>No page cuts through a drawing in this chapter.</p>
                  ) : (
                    <>
                      <p>
                        {recut.pages_before} pages would become {recut.pages_after}.
                        {recut.pages_with_text > 0 &&
                          ` Text on ${recut.regions_kept} regions is kept, but those pages show the original until typeset again.${
                            recut.regions_trimmed > 0 ? ` ${recut.regions_trimmed} of them lie across a new cut and are trimmed to one page: check the boxes that end at a page's edge.` : ''}`}
                        {' '}The old pictures are kept: in Trash, or in this title&apos;s folder if they can&apos;t be moved there.
                      </p>
                      <div className="actions">
                        <button type="button" disabled={busy} onClick={() => void reslice(sheetChapter.id, true)}>
                          Re-cut these pages
                        </button>
                      </div>
                    </>
                  )}
                </div>
              )}
              <Field label={`Pages at the start or end of ${chapterLabel(sheetChapter, target?.index ?? 0)}`}>
                <input type="number" min={1} max={100} inputMode="numeric" value={edge} onChange={(e) => setEdge(e.target.value)} />
              </Field>
              <div className="actions">
                <button type="button" disabled={busy} onClick={() => void hide(true, { chapter_id: sheetChapter.id, edge: 'first', count: n })}>
                  Hide first {n}
                </button>
                <button type="button" disabled={busy} onClick={() => void hide(true, { chapter_id: sheetChapter.id, edge: 'last', count: n })}>
                  Hide last {n}
                </button>
                <button type="button" disabled={busy || chapterHidden === 0} onClick={() => void hide(false, { chapter_id: sheetChapter.id, edge: 'all' })}>
                  Restore all in this chapter{chapterHidden ? ` (${chapterHidden})` : ''}
                </button>
              </div>
            </>
          )}
        </div>
      </Sheet>
    </div>
  )
}
