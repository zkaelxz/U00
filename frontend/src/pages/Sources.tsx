/*
 * Browse (#/sources): the Sources tab (find a series, open it) and the Sites tab (each site's settings).
 *
 * One "Search or paste a link" card with a two-way switch
 * (FindModeSwitch): search the enabled sources by title (a paced
 * background job) or paste a link (UrlBox: preview it, open its series or
 * import a novel page; Discover is linked from there, so the page has no
 * third level of choice above the box); the other mode stays mounted, hidden, so its text
 * and results survive a switch. Open a series to see its chapter list
 * (another job, per source), tick chapters to import them into a drama or
 * track the series for new chapters (SeriesPanel). Cover images are never
 * rendered: loading them would bypass pacing.
 *
 * One level of tabs (#/sources, #/sources?tab=manage): Sources (the above) and Sites (PC only: sites, timing,
 * network, activity; pages/SourcesManage.tsx). The old page link #/sources/manage still works and opens Sites, and
 * #/sources?tab=new opens Updates, where New chapters now lives. Sources stays mounted when hidden so a search and its
 * results survive a switch; Sites mounts on first visit. "#/sources?q=Name" (the Add page hands a typed name over) fills
 * the search box and runs it. Searching works from any device; importing and tracking need the sources.import right
 * away from the PC, and so does the link box (the server limits it to the sites allowed at the PC); Sites stays PC only.
 *
 * Find, desktop (>=1024 px): search and results left, the open series right.
 * Narrower: one column, and an open series replaces the results until "‹ Results".
 */
import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'

import { PAGE_NAMES } from '../nav/navItems'
import { BROWSE_JOB_ID, listSources, listTracked, SEARCH_JOB_ID, seriesJobId, startSeries, untrackSeries } from '../api/sources'
import { routeHref } from '../router'
import { Card } from '../components/Card'
import { ErrorBanner } from '../components/ErrorBanner'
import { RetryBanner } from '../components/RetryBanner'
import { Tabs } from '../components/Tabs'
import { tabButtonId, tabPanelId } from '../components/tabIds'
import { useMediaQuery } from '../hooks/useMediaQuery'
import { usePcOnly } from '../hooks/usePcOnly'
import { canImportSources, useSession } from '../hooks/useSession'
import { usePersistedState } from '../hooks/usePersistedState'
import type {
  OpenSeries,
  BrowseResult,
  SearchResult,
  SeriesResult,
  SourceSummary,
  TrackedSeries,
} from '../types/sources'
import { PageShell } from '../components/PageShell'
import { OnlineSegment } from './libraryNav/OnlineSegment'
import SourcesManagePanel from './SourcesManage'
import { SourcesReadList } from './sources/SourcesReadList'
import { FindModeSwitch, type FindMode } from './sources/FindModeSwitch'
import { SOURCES_TABS, sourcesHref, type ManageTab, type SourcesTab } from './sources/manageTabs'
import { BrowsePanel } from './sources/BrowsePanel'
import { SearchPanel } from './sources/SearchPanel'
import { SeriesPanel } from './sources/SeriesPanel'
import { UrlBox } from './sources/UrlBox'
import { useDeveloperMode } from '../hooks/developerMode'
import { seriesView } from './sources/sourcesSeries'
import { useSourcesJob } from './sources/useSourcesJob'
import './sources/sources.css'

function validSeries(v: unknown): OpenSeries | null {
  const o = v as Partial<OpenSeries> | null
  return o && typeof o.source === 'string' && typeof o.series_id === 'string'
    ? { source: o.source, series_id: o.series_id, title: typeof o.title === 'string' ? o.title : '' }
    : null
}

const PREFIX = 'sources'

// tab comes from the URL; area is the old "#/sources/manage?tab=network" link's target within Manage.
export default function SourcesPage({ tab: urlTab = 'find', area, sharedUrl, openSeries: linkedSeries, query }: { tab?: SourcesTab; area?: ManageTab; sharedUrl?: string; openSeries?: OpenSeries; query?: string }) {
  const pc = usePcOnly()
  const developerMode = useDeveloperMode()
  const remote = pc === 'remote'
  const session = useSession()
  const wide = useMediaQuery('(min-width: 1024px)')
  const phone = useMediaQuery('(max-width: 640px)')

  const [sources, setSources] = useState<SourceSummary[] | null>(null)
  const [tracked, setTracked] = useState<TrackedSeries[]>([])
  const [loadError, setLoadError] = useState<unknown>(null)
  const [untrackBusy, setUntrackBusy] = useState<string | null>(null)
  const [untrackError, setUntrackError] = useState<unknown>(null)

  // Mirrors the URL, but changes in the same render as the click, so a series opened from a link is
  // already on a visible Sources tab when it takes focus.
  const [tab, setTab] = useState(urlTab)
  const [seenUrlTab, setSeenUrlTab] = useState(urlTab)
  if (seenUrlTab !== urlTab) {
    setSeenUrlTab(urlTab)
    setTab(urlTab)
  }
  const [manageVisited, setManageVisited] = useState(urlTab === 'manage')
  if (tab === 'manage' && !manageVisited) setManageVisited(true)
  function selectTab(id: SourcesTab) {
    setTab(id)
    window.location.hash = sourcesHref(id)
  }

  const [storedMode, setStoredMode] = usePersistedState<FindMode>('sources.find', 'search')
  const [storedSeries, setStoredSeries] = usePersistedState<OpenSeries | null>('sources.lastSeries', null)
  const open = validSeries(storedSeries)
  const [cleared, setCleared] = useState(false)
  const [focusKey, setFocusKey] = useState(0)
  // `tab` is where the opener lives, so closing the series can go back to it.
  const opener = useRef<{ key: string; scrollY: number; tab: SourcesTab } | null>(null)
  // A chapter to tick in the series opened from a pasted chapter link.
  const [preselect, setPreselect] = useState<{ source: string; series_id: string; chapter_id: string } | null>(null)
  // A web-search result handed to the Paste a link box (n: a new hand-off each time).
  // A source tapped in the phone Sources list: the Find search covers just that one.
  const [onlyPick, setOnlyPick] = useState<{ name: string; n: number } | null>(null)
  const [linkHandoff, setLinkHandoff] = useState<{ url: string; n: number } | null>(null)

  // The Browse panel is showing the title search it started, so the Search in list keeps its results hidden.
  const [browseSearch, setBrowseSearch] = useState(false)
  const search = useSourcesJob<SearchResult>(SEARCH_JOB_ID)
  const browse = useSourcesJob<BrowseResult>(BROWSE_JOB_ID)
  const seriesId = open ? seriesJobId(open.source) : null
  // No 409 reattach: the id is per source, so the running run may be another series.
  const series = useSourcesJob<SeriesResult>(seriesId, { reattachOn409: false })
  const view = seriesView(open, series, seriesId)
  // Another series was loading; once it ends, keep the panel (with Try
  // again) until the user acts, instead of letting it vanish.
  const [wasBusy, setWasBusy] = useState(false)
  if (view.busyOther && !wasBusy) setWasBusy(true)

  // A failed read leaves the list empty: the series panel then offers Track, and the server refuses a duplicate.
  const loadTracking = useCallback(() => {
    listTracked().then(setTracked, () => undefined)
  }, [])

  const loadSources = useCallback(() => {
    // The error stays up until an answer arrives, so Retry keeps its place instead of the banner flickering.
    listSources().then((list) => { setSources(list); setLoadError(null) }, setLoadError)
  }, [])

  useEffect(() => {
    loadSources()
    loadTracking()
  }, [loadSources, loadTracking])

  const display = useCallback(
    (name: string) => sources?.find((s) => s.name === name)?.display_name ?? name,
    [sources],
  )

  // Opens from a list: no chapter is ticked.
  function openSeries(s: OpenSeries, openerKey?: string) {
    if (tab !== 'find') selectTab('find')
    setPreselect(null)
    showSeries(s, openerKey)
  }

  function showSeries(s: OpenSeries, openerKey?: string) {
    opener.current = openerKey ? { key: openerKey, scrollY: window.scrollY, tab } : null
    // Already open and loading (or its start is in flight): just go to it.
    if (open && open.source === s.source && open.series_id === s.series_id && view.status === 'running') {
      setFocusKey((k) => k + 1)
      return
    }
    setStoredSeries(s)
    setCleared(false)
    setWasBusy(false)
    setFocusKey((k) => k + 1)
    series.start(() => startSeries(s.source, s.series_id), seriesJobId(s.source))
  }

  function openFromUrl(s: OpenSeries, chapterId: string | null) {
    setPreselect(chapterId ? { source: s.source, series_id: s.series_id, chapter_id: chapterId } : null)
    showSeries(s)
  }

  function reloadSeries() {
    if (!open) return
    setCleared(false)
    setWasBusy(false)
    series.start(() => startSeries(open.source, open.series_id), seriesJobId(open.source))
  }

  function closeSeries() {
    setPreselect(null)
    setStoredSeries(null)
    setCleared(false)
    setWasBusy(false)
    const o = opener.current
    opener.current = null
    if (o && o.tab !== 'find') selectTab(o.tab)
    // After the results are shown again: same scroll position, focus on the opener.
    // Narrow layouts only: the results were hidden, so put the scroll back.
    requestAnimationFrame(() => {
      if (o && !wide) window.scrollTo(0, o.scrollY)
      const back =
        (o && document.querySelector<HTMLElement>(`[data-opener="${CSS.escape(o.key)}"]`)) ||
        document.querySelector<HTMLElement>('.sources-search input[type="search"]')
      back?.focus({ preventScroll: !!o && !wide })
    })
  }

  async function untrack(t: TrackedSeries) {
    const key = `${t.source}:${t.series_id}`
    setUntrackError(null)
    setUntrackBusy(key)
    try {
      setTracked(await untrackSeries(t.source, t.series_id))
    } catch (e) {
      setUntrackError(e)
    } finally {
      setUntrackBusy(null)
    }
  }

  function searchOnly(name: string) {
    setOnlyPick((p) => ({ name, n: (p?.n ?? 0) + 1 }))
    setStoredMode('search')
    selectTab('find')
  }

  const seriesShown = !!open && (view.status !== 'idle' || view.busyOther || wasBusy || cleared || !!series.startError)
  const openTracked = open
    ? tracked.find((t) => t.source === open.source && t.series_id === open.series_id) ?? null
    : null
  // Link and chapter import run through routes the server gates by `sources.import`; from another device
  // a link must also be on the sites allowed at the PC, which the server enforces, so the box is shown to any
  // account holding the right.
  const canImport = !remote || canImportSources(session)
  const canLink = canImport
  const canSearch = true
  const mode: FindMode = !canSearch ? 'link' : !canLink ? 'search' : storedMode === 'link' ? 'link' : 'search'
  const useWebLink = canLink
    ? (url: string) => {
        setLinkHandoff((cur) => ({ url, n: (cur?.n ?? 0) + 1 }))
        setStoredMode('link')
      }
    : null
  // A link shared to the installed app fills the box; the user still presses Preview.
  const [seenShared, setSeenShared] = useState<string | undefined>(undefined)
  if (seenShared !== sharedUrl) {
    setSeenShared(sharedUrl)
    if (sharedUrl && canLink) {
      setLinkHandoff((cur) => ({ url: sharedUrl, n: (cur?.n ?? 0) + 1 }))
      setStoredMode('link')
    }
  }

  // A name the Add page handed over: show the search and let the box run it.
  useEffect(() => {
    if (!query) return
    setStoredMode('search')
    // A reload must not repeat a paced search, so the name leaves the address once the box has it.
    window.history.replaceState(null, '', sourcesHref())
    // Only a new name starts a search; the setter changes identity every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query])

  // A link from the Updates page names a series: open it once per link, as if its Open button had been pressed.
  const linkedKey = linkedSeries ? `${linkedSeries.source}:${linkedSeries.series_id}` : null
  useEffect(() => {
    if (linkedSeries) openSeries(linkedSeries)
    // Only a new link opens a series; openSeries changes identity every render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [linkedKey])

  // Editing sites is PC only, so away from the PC the Sites tab is a read-only list of the sources.
  const shownTab = tab
  const panel = (id: SourcesTab, children: ReactNode, className?: string) => (
    <div id={tabPanelId(PREFIX, id)} role="tabpanel" aria-labelledby={tabButtonId(PREFIX, id)} className={`sources-panel${className ? ` ${className}` : ''}`} hidden={shownTab !== id}>
      {children}
    </div>
  )

  return (
    <PageShell width="wide" title={PAGE_NAMES.browse} label={PAGE_NAMES.browse} back={<OnlineSegment current="browse" />} className={`sources-page${wide ? ' wide' : ''}${seriesShown ? ' has-series' : ''}`}>
      <Tabs
        label={PAGE_NAMES.browse}
        idPrefix={PREFIX}
        tabs={SOURCES_TABS}
        active={shownTab}
        onSelect={selectTab}
      />
      <RetryBanner error={loadError} what="the sources" onRetry={loadSources} />
      <ErrorBanner error={untrackError} onDismiss={() => setUntrackError(null)} />

      {panel('find', (
        <>
          <Card className="sources-main" aria-label="Search or paste a link">
            {canLink && canSearch && (
              <FindModeSwitch value={mode} onChange={setStoredMode} />
            )}
            {canLink && (
              <div className="sources-find" hidden={mode !== 'link'}>
                <UrlBox display={display} onOpenSeries={openFromUrl} handoff={linkHandoff} sources={sources ?? undefined} />
                {developerMode && <p className="muted">No link yet? <a href={routeHref({ name: 'discover' })}>Discover</a> finds titles on official platforms and baihehub.</p>}
              </div>
            )}
            {canSearch && !sources && !loadError && (
              <p className="muted" role="status" hidden={mode !== 'search'}>Loading sources…</p>
            )}
            {canSearch && sources && (
              <div className="sources-find" hidden={mode !== 'search'}>
                {/* Above the title search: below it, the long Search in list pushed Popular and Latest out of sight on a phone. */}
                <BrowsePanel sources={sources} job={browse} search={search} onSearchOwner={setBrowseSearch} onOpen={openSeries} />
                <SearchPanel
                  sources={sources}
                  remote={remote}
                  job={search}
                  resultsHidden={(seriesShown && !wide) || browseSearch}
                  onOpen={openSeries}
                  onUseLink={useWebLink}
                  only={onlyPick}
                  handoff={query ?? null}
                />
              </div>
            )}
            {!canLink && <p className="muted">Importing from a link needs the Sources import right. Ask the admin to turn it on for you.</p>}
          </Card>

          {seriesShown && open && (
            <SeriesPanel
              key={`${open.source}:${open.series_id}`}
              open={open}
              display={display(open.source)}
              job={series}
              view={view}
              tracked={openTracked}
              remote={remote}
              cleared={cleared}
              busyEnded={wasBusy && !view.busyOther && view.status === 'idle'}
              focusKey={focusKey}
              showBack={!wide && search.status === 'done' && !!search.result}
              onReload={reloadSeries}
              onClose={closeSeries}
              onUntrack={untrack}
              untrackBusy={!!openTracked && untrackBusy === `${openTracked.source}:${openTracked.series_id}`}
              sourceInfo={sources?.find((x) => x.name === open.source) ?? null}
              preselect={
                preselect && preselect.source === open.source && preselect.series_id === open.series_id
                  ? preselect.chapter_id
                  : null
              }
              phone={phone}
              onTracked={setTracked}
              moveCandidates={tracked
                .filter((t) => t.source !== open.source || t.series_id !== open.series_id)
                .map((t) => ({ tracked: t, label: `${t.title || t.series_id} · ${display(t.source)}` }))}
            />
          )}

          {!remote && (
            <p className="muted sources-manage-link">
              Site settings, timing and network: <a href={sourcesHref('manage')}>Sites</a>
            </p>
          )}
        </>
      ), 'sources-find-panel')}

      {!remote && manageVisited && panel('manage', <SourcesManagePanel area={area} />, 'sources-manage-panel')}
      {remote && panel('manage', sources ? <SourcesReadList sources={sources} onSearchOnly={searchOnly} /> : loadError ? null : <p className="muted" role="status">Loading…</p>, 'sources-list-panel')}
    </PageShell>
  )
}
