import { useEffect, useRef, useState, type ReactNode } from 'react'

import { listTracked } from '../../api/sources'
import { Badge } from '../../components/Badge'
import { ButtonLink } from '../../components/Button'
import { ErrorBanner } from '../../components/ErrorBanner'
import { ConfirmButton } from '../../components/ConfirmButton'
import { Section } from '../../components/Section'
import { buttonClass } from '../../components/uiClasses'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { useReadiness } from '../../hooks/useReadiness'
import { ExternalLink } from '../../components/ExternalLink'
import { browserTierNeed } from '../readiness/needs'
import { NeedsInstall } from '../readiness/NeedsInstall'
import { routeHref } from '../../router'
import type { OpenSeries, SeriesResult, SourceSummary, TrackedSeries } from '../../types/sources'
import { ImportBar, ImportSetup, TrackRow } from './ChapterImport'
import { MoveHere } from './MoveHere'
import { ReadFab, SeriesHero } from './SeriesHero'
import { isEnglishSource } from '../following/followingModel'
import { ChapterSave, FailingSaves } from './ChapterSave'
import { useChapterImport } from './useChapterImport'
import { useSaveRun } from './useSaveRun'
import { SourceErrorLine } from './SearchPanel'
import { browserStorage } from '../../hooks/usePersistedState'
import { canReadInApp, saveReadInfo, saveReadList, sourceReadHref } from './sourceReadLogic'
import { CHAPTERS_PAGE, describeSourceError, failingNote, siteStatus, sourceProgressPercent } from './sourcesFormat'
import { groupChapters, limitGroups, seriesSafeHref, seriesExtra, seriesLinks, seriesMeta, type SeriesView } from './sourcesSeries'
import type { SourcesJob } from './useSourcesJob'
import { canImportSources, useSession } from '../../hooks/useSession'
import {
  allSelected, chapterMarks, selectAllLabel, selectableChapters, toggleUrlId, type ChapterMark,
} from './urlImportFormat'

type Props = {
  open: OpenSeries
  display: string
  job: SourcesJob<SeriesResult>
  // What may be shown for `open` (the job can hold another series).
  view: SeriesView
  tracked: TrackedSeries | null
  remote: boolean
  // Chapter list dropped after the source's Adult works switch changed.
  cleared: boolean
  // Another series was loading and has now stopped: offer Try again.
  busyEnded: boolean
  // Changes each time a series is opened: focus moves to the heading.
  focusKey: number
  // Phone/tablet: the panel replaces the results and starts with "‹ Results".
  showBack: boolean
  onReload: () => void
  onClose: () => void
  onUntrack: (t: TrackedSeries) => void
  untrackBusy: boolean
  // Chapter import and Track (S-4). Without sourceInfo there is no import.
  sourceInfo?: SourceSummary | null
  // A chapter to tick when the series opens (from a pasted chapter link).
  preselect?: string | null
  phone?: boolean
  onTracked?: (list: TrackedSeries[]) => void
  // Tracked series that could move to this series, each with its site's name (empty: no Move section).
  moveCandidates?: { tracked: TrackedSeries; site: string }[]
}

// A long description is clamped to 3 lines with More/Less.
const LONG_DESCRIPTION = 180
// A press held this long selects a chapter.
const HOLD_MS = 450

export function SeriesPanel({
  open, display, job, view, tracked, remote, cleared, busyEnded, focusKey, showBack, onReload, onClose, onUntrack, untrackBusy,
  sourceInfo, preselect, phone = false, onTracked, moveCandidates = [],
}: Props) {
  const session = useSession()
  const mayImport = !remote || canImportSources(session)
  const headRef = useRef<HTMLHeadingElement>(null)
  // Same breakpoint as the page's two columns: there reading starts from the series top, and the floating button
  // only comes back once that top has scrolled away (the series panel flows with the page, it is not sticky).
  const wide = useMediaQuery('(min-width: 1024px)')
  const [heroReadInView, setHeroReadInView] = useState(true)
  const [more, setMore] = useState(false)
  const [shown, setShown] = useState(CHAPTERS_PAGE)
  // "Cancel it" was accepted for the other series; reset whenever busyOther changes.
  const [stopAsked, setStopAsked] = useState(false)
  const [busySeen, setBusySeen] = useState(view.busyOther)
  if (busySeen !== view.busyOther) {
    setBusySeen(view.busyOther)
    setStopAsked(false)
  }
  const askStop = () => {
    void job.cancel().then((ok) => ok && setStopAsked(true))
  }

  useEffect(() => {
    if (focusKey) headRef.current?.focus({ preventScroll: false })
  }, [focusKey])

  const result = !cleared && view.status === 'done' ? view.result : null
  const info = result?.info ?? null
  const chapters = result?.chapters ?? []
  const groups = groupChapters(chapters)
  const title = info?.title || open.title || open.series_id
  const running = view.status === 'running'
  // The site refused the series, or Baihe refused to ask (it no longer supports the site).
  const failed = !cleared && !view.busyOther && (!!job.startError || view.status === 'error')
  const loaded = !!result && canReadInApp(open.source)
  useEffect(() => {
    if (loaded) saveReadInfo(browserStorage(), open.source, open.series_id, { title, site: display })
  }, [loaded, open.source, open.series_id, title, display])
  const siteUrl = seriesSafeHref(info?.url)
  const description = info?.description?.trim() ?? ''
  const extra = seriesExtra(info)
  const links = seriesLinks(info)
  // Import (S-4): ticked chapter ids, the drama and the import job.
  const [selected, setSelected] = useState<string[]>([])
  // A pasted chapter link ticks its chapter, also when the series is already open.
  const [preselectSeen, setPreselectSeen] = useState<string | null>(null)
  const pre = preselect ?? null
  if (pre !== preselectSeen) {
    setPreselectSeen(pre)
    if (pre) setSelected((cur) => toggleUrlId(cur, pre, true))
  }
  const { readiness } = useReadiness()
  const browserNeed = sourceInfo?.needs_browser ? browserTierNeed(readiness) : null
  const canImport = !!sourceInfo?.import_supported && mayImport && !browserNeed
  const imp = useChapterImport(open.source, open.series_id, !!sourceInfo?.supports.get_pages, canImport, !!result)
  const importing = !!result && chapters.length > 0 && canImport
  const importBarShown = importing && (selected.length > 0 || imp.running)
  // Tracking (R4) works for any source, not only those with import; same remote rule.
  const canTrack = !!result && !tracked && mayImport
  // An English site's Track sits in the hero at the top (SeriesHero), never again further down.
  const english = isEnglishSource(sourceInfo ?? undefined)
  // Chapters already in the chosen drama are marked and left out of Select all.
  const selectable = selectableChapters(chapters, imp.importState.state)
  const status = siteStatus(sourceInfo ?? undefined)
  const savesCbz = importing && !!sourceInfo?.supports.get_pages
  // A save can settle a chapter the series' own saving kept failing to get, and only the server knows.
  const save = useSaveRun(open.source, open.series_id, savesCbz, () => {
    if (tracked?.save_cbz) void listTracked().then((list) => onTracked?.(list), () => undefined)
  })

  return (
    <section className="card sources-series" aria-label="Series">
      {showBack && (
        <button type="button" className={buttonClass('ghost', 'md', 'sources-back')} onClick={onClose}>
          ‹ Results
        </button>
      )}
      <div className="sources-series-head">
        <h2 ref={headRef} tabIndex={-1}>
          {title}
        </h2>
        {tracked && <Badge tone="accent">Tracked</Badge>}
      </div>

      {view.busyOther ? (
        <div className="sources-busy">
          <p className="warn" role="alert">
            Another series from {display} is still loading.
          </p>
          <p aria-live="polite" className="muted">
            {stopAsked ? 'Asked the other series to stop. Try again in a moment.' : ''}
          </p>
          <div className="actions">
            {!stopAsked && (
              <button type="button" className={buttonClass('secondary')} onClick={askStop}>
                Cancel it
              </button>
            )}
            <button type="button" className={buttonClass('secondary')} onClick={onReload}>
              Try again
            </button>
          </div>
        </div>
      ) : (
        <ErrorBanner error={job.startError} onDismiss={job.clearStartError} describe={{ serverText: true }} />
      )}

      <div aria-live="polite">
        {running && (
          <p>
            {job.message || 'Loading the series…'}
            {sourceProgressPercent(job.progress)} ·{' '}
            <button type="button" className={buttonClass('ghost', 'sm')} onClick={job.cancel}>
              Cancel
            </button>
          </p>
        )}
      </div>

      {busyEnded && (
        <p className="muted">
          The other series stopped loading.{' '}
          <button type="button" className={buttonClass('ghost', 'sm')} onClick={onReload}>
            Try again
          </button>
        </p>
      )}

      {cleared && <p className="muted">Chapter list cleared; reload it to use the new setting.</p>}

      {!cleared && view.status === 'error' && !!view.error && (
        <SourceErrorLine copy={{ ...describeSourceError(view.error, display, remote), retry: true }} onRetry={onReload} />
      )}

      {open.source === 'fanjiao' && <FanjiaoSubtitleHint />}
      {open.source === 'missevan' && <MissevanTrackingHint />}

      {result && (
        <>
          <SeriesHero open={open} title={title} siteUrl={siteUrl} sourceInfo={sourceInfo} about={info ? { description: info.description, genres: info.genres } : undefined} chapters={chapters} readHere={wide} onReadInView={setHeroReadInView}
            tracked={!!tracked} canTrack={canTrack} onTracked={(list) => onTracked?.(list)}
          />
          <div className="sources-meta-row">
            <p className="sources-meta">{seriesMeta(display, info, chapters.length)}</p>
            {status && <Badge tone={status.tone}>{status.text}</Badge>}
          </div>
          {extra && <p className="muted">{extra}</p>}
          {description && (
            <div className="sources-description">
              <p className={more ? '' : 'clamp'}>{description}</p>
              {description.length > LONG_DESCRIPTION && (
                <button type="button" className={buttonClass('ghost', 'sm', 'sources-more')} aria-expanded={more} onClick={() => setMore((m) => !m)}>
                  {more ? 'Less' : 'More'}
                </button>
              )}
            </div>
          )}
          {links.length > 0 && (
            <div className="sources-links" role="group" aria-label="Download links">
              <p className="muted">
                Posted with this work. Open them yourself: the app never downloads from them. Then add the EPUB
                in the title’s Media stage → Novel text → Attach EPUB.
              </p>
              <ul>
                {links.map((l) => (
                  <li key={l.url}>
                    <a href={l.url} target="_blank" rel="noopener noreferrer" title={l.url}>
                      {l.label} ↗
                    </a>
                    {l.password && (
                      <span>
                        Code <code>{l.password}</code>
                      </span>
                    )}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </>
      )}

      <div className="actions">
        {siteUrl && (
          <ButtonLink href={siteUrl} target="_blank" rel="noopener noreferrer">
            Open on site ↗
          </ButtonLink>
        )}
        {!running && (result || cleared) && (
          <button type="button" className={buttonClass('secondary')} onClick={onReload}>
            Reload
          </button>
        )}
        {failed && tracked && mayImport && (
          <ButtonLink href={routeHref({ name: 'move-series', kind: 'tracked', source: open.source, series_id: open.series_id })}>Move to another site…</ButtonLink>
        )}
        {tracked && (
          <ConfirmButton
            label="Untrack…"
            verb="untrack"
            name={tracked.title || title}
            busy={untrackBusy}
            onConfirm={() => onUntrack(tracked)}
          />
        )}
        <button type="button" className={buttonClass('ghost')} onClick={onClose}>
          Close
        </button>
      </div>

      {importing && (
        <Section title="Import into a title" defaultOpen storageKey="sources.importInto">
          <ImportSetup
            imp={imp}
            source={open.source}
            seriesId={open.series_id}
            display={display}
            comic={!!sourceInfo?.supports.get_pages}
            title={title}
            language={info?.language ?? null}
            tracked={tracked}
            trackHere={!english}
            onTracked={(list) => onTracked?.(list)}
          />
        </Section>
      )}
      {!importing && canTrack && !english && (
        <TrackRow
          source={open.source} seriesId={open.series_id} dramaId={null} title={title} saveable={!!sourceInfo?.supports.get_pages}
          onTracked={(list) => onTracked?.(list)}
        />
      )}
      {result && mayImport && chapters.length > 0 && (
        <MoveHere to={open} site={display} candidates={tracked ? [] : moveCandidates} onTracked={(list) => onTracked?.(list)} />
      )}
      {result && chapters.length > 0 && browserNeed && sourceInfo?.import_supported && <NeedsInstall need={browserNeed} />}
      {result && chapters.length > 0 && !canImport && sourceInfo?.import_supported && remote && (
        <p className="muted">Importing chapters needs the Sources import right. Ask the admin to turn it on for you.</p>
      )}

      {savesCbz && <FailingSaves run={save} display={display} failing={tracked?.failing_saves ?? []} busy={imp.running} />}
      {result?.notice && <p className="warn" role="status">{result.notice}</p>}
      {result && chapters.length > 0 && (
        <Section title="Chapters" count={chapters.length} defaultOpen storageKey="sources.chapters">
          {importing && (
            <div className={selected.length > 0 ? 'sources-select-bar' : undefined} data-testid={selected.length > 0 ? 'select-bar' : undefined}>
              {selected.length > 0 && (
                <>
                  <button type="button" className={buttonClass('ghost', 'sm')} aria-label="Clear selection" disabled={imp.running} onClick={() => setSelected([])}>✕</button>
                  <strong role="status">{selected.length} selected</strong>
                </>
              )}
              <label className="sources-select-all">
                <input
                  type="checkbox"
                  checked={allSelected(selected, selectable)}
                  disabled={imp.running}
                  onChange={(e) => setSelected(e.target.checked ? selectable.map((c) => c.chapter_id) : [])}
                />
                {selectAllLabel(selectable.length, chapters.length)}
              </label>
            </div>
          )}
          <ChapterList
            groups={groups}
            shown={shown}
            selected={importing ? selected : undefined}
            marks={importing ? chapterMarks(imp.importState.state) : undefined}
            onRetry={(id) => imp.startRetry([id])}
            disabled={imp.running}
            onToggle={(id, on) => setSelected((cur) => toggleUrlId(cur, id, on))}
            read={canReadInApp(open.source) ? {
              href: (id) => sourceReadHref(open.source, open.series_id, id),
              remember: () => saveReadList(browserStorage(), open.source, open.series_id, chapters.map((c) => ({ id: c.chapter_id, title: c.title }))),
            } : undefined}
          />
          {chapters.length > shown && (
            <button type="button" className={buttonClass('secondary')} onClick={() => setShown(chapters.length)}>
              Show all {chapters.length}
            </button>
          )}
        </Section>
      )}
      <ReadFab open={open} chapters={chapters} hidden={(wide && heroReadInView) || importBarShown} />
      {importBarShown && <ImportBar imp={imp} chapters={chapters} selected={selected} phone={phone} />}
      {savesCbz && <ChapterSave run={save} display={display} chapters={chapters} selected={selected} busy={imp.running} />}
      {showBack && result && (
        <button type="button" className={buttonClass('ghost', 'md', 'sources-back')} onClick={onClose}>
          ‹ Results
        </button>
      )}
    </section>
  )
}

function ChapterList({ groups, shown, selected, marks, onRetry, disabled, onToggle, read }: {
  groups: ReturnType<typeof groupChapters>
  shown: number
  // Import: tick boxes when given.
  selected?: string[]
  // Import: Imported / Failed / Not attempted in the chosen drama.
  marks?: Map<string, ChapterMark>
  onRetry: (id: string) => void
  disabled?: boolean
  onToggle?: (id: string, on: boolean) => void
  // A site the app can read in place: a Read link on each chapter.
  read?: { href: (id: string) => string; remember: () => void }
}) {
  const many = groups.length > 1
  const timer = useRef<number | null>(null)
  // The click that ends a long press must not also flip the row back.
  const held = useRef(false)
  const stop = () => { if (timer.current != null) { window.clearTimeout(timer.current); timer.current = null } }
  return (
    <div className="sources-chapters">
      {limitGroups(groups, shown).map((g) => (
        <div key={g.group || '-'}>
          {many && <h3>{g.group || 'Other'}</h3>}
          <ul className={selected ? 'sources-pick' : undefined}>
            {g.chapters.map((c) => {
              const picked = !!selected?.includes(c.chapter_id)
              const mark = marks?.get(c.chapter_id)
              return (
                <li
                  key={c.chapter_id}
                  className={picked ? 'is-picked' : undefined}
                  onPointerDown={selected && !disabled ? () => {
                    held.current = false
                    stop()
                    timer.current = window.setTimeout(() => { held.current = true; onToggle?.(c.chapter_id, !picked) }, HOLD_MS)
                  } : undefined}
                  onPointerUp={stop}
                  onPointerLeave={stop}
                  onPointerCancel={stop}
                >
                  {selected ? (
                    <label
                      onClick={(e) => {
                        // Text taps do nothing until something is selected; the box itself stays usable from the keyboard.
                        if ((e.target as HTMLElement).tagName === 'INPUT') return
                        if (held.current) { held.current = false; e.preventDefault(); return }
                        if (selected.length === 0) e.preventDefault()
                      }}
                    >
                      <input
                        type="checkbox"
                        checked={picked}
                        disabled={disabled}
                        onChange={(e) => onToggle?.(c.chapter_id, e.target.checked)}
                      />
                      {c.title || c.chapter_id}
                    </label>
                  ) : (
                    c.title || c.chapter_id
                  )}
                  {read && <a className="sources-read-link" href={read.href(c.chapter_id)} onClick={read.remember}>Read</a>}
                  {mark && (
                    <MarkTag mark={mark}>
                      {mark.failing && (
                        <button type="button" className={buttonClass('secondary', 'sm')} aria-label={`Retry ${c.title || c.chapter_id}`} disabled={disabled} onClick={() => onRetry(c.chapter_id)}>
                          Retry
                        </button>
                      )}
                    </MarkTag>
                  )}
                </li>
              )
            })}
          </ul>
        </div>
      ))}
    </div>
  )
}

function MarkTag({ mark, children }: { mark: ChapterMark; children?: ReactNode }) {
  const note = mark.failing ? failingNote(mark.failing) : mark.note
  return (
    <>
      <Badge tone={mark.tone}>{mark.label}</Badge>
      {children}
      {note && <span className="sources-mark-note">{note}</span>}
    </>
  )
}

/** Fanjiao's public page has no episode list, so subtitles come from a site the person opens themselves. */
export function FanjiaoSubtitleHint() {
  return (
    <p className="muted">
      Fanjiao subtitles: get the SRT yourself at{' '}
      <ExternalLink href="https://fun.zhufree.fun/sub-download">fun.zhufree.fun/sub-download</ExternalLink>, then add it in
      Workspace → Source → Import subtitle file. Baihe sends nothing to that site.
    </p>
  )
}

/** MissEvan audio is a protected stream Baihe doesn't download, so the series can be tracked but not imported. */
export function MissevanTrackingHint() {
  return (
    <p className="muted">
      MissEvan is tracking only: Baihe lists the series and new chapters but can't import its audio. To translate one,
      add your own audio file or a subtitle file in Workspace → Source.
    </p>
  )
}
