import { useCallback, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'

import { nameLang } from '../../hanScript'
import { OpenFolderButton } from '../../components/OpenFolderButton'
import { openDramaFolder } from '../../api/library'
import { getSeriesPage, type SeriesPageData } from '../../api/series'
import type { DramaDetail } from '../../api/types'
import { ButtonLink } from '../../components/Button'
import { buttonClass } from '../../components/uiClasses'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Tabs, type TabInfo } from '../../components/Tabs'
import { tabButtonId, tabPanelId } from '../../components/tabIds'
import { useMediaQuery } from '../../hooks/useMediaQuery'
import { noteSeriesTitles } from '../../nav/navHistory'
import { useWantsPhoneBar } from '../../nav/phoneBarRequest'
import { routeHref, useRoute, type Route } from '../../router'
import { safeHref } from '../discover/discoverFormat'
import { SourceLink } from '../discover/ExternalLink'
import { JobPill } from './JobPill'
import { STAGE_COMPONENTS } from './stageRegistry'
import { STAGE_IDS, type StageId } from './stages'
import { titleKind } from './titleKind'
import { StageContext, type QueueViewAsk, type StageContextValue } from './StageContext'
import { SimpleStepNav } from './SimpleStepNav'
import { EpisodesList } from './EpisodesList'
import { linesOpenOnAll, type StepKey } from './stepModel'
import { AddSourceLink } from './AddSourceLink'
import { TITLE_TOP_PHONE, TitleMainAction, TitleTop } from './TitleTop'
import { TitleHead } from './TitleHead'
import { ActivityPanel, FilesPanel, OverviewPanel } from './TitleOverview'
import { GlossaryPanel } from './stages/GlossaryPanel'
import { getTitleOverview } from '../../api/workspace'
import type { TitleOverview } from '../../types/workspace'
import { useTitleProgress } from './useTitleProgress'
import { TitleViewSwitch } from './TitleViewSwitch'
import { placeText, queueViewText, type QueuePlace, type QueueView } from './stages/review/checkQueueModel'
import type { TitleView } from './titleView'
import './titleHome.css'

const OPEN_STEP: Partial<Record<StageId, StepKey>> = { translate: 'english', review: 'checked', export: 'jellyfin' }
const openStep = (stage: StageId | null): StepKey | null => (stage ? OPEN_STEP[stage] ?? null : null)
// The source stage's Add and Transcribe tabs are both the Words step.
const sourceStep = (tab: string | undefined): StepKey | null => (tab === 'add' || tab === 'transcribe' ? 'words' : null)

type HomeTab = 'overview' | 'lines' | 'names' | 'activity' | 'files'
const HOME_TABS: TabInfo<HomeTab>[] = [
  { id: 'overview', label: 'Overview' },
  { id: 'lines', label: 'Lines' },
  { id: 'names', label: 'Names' },
  { id: 'activity', label: 'Activity' },
  { id: 'files', label: 'Files' },
]
const HOME_PREFIX = 'title-home'

// A link that names lines or Review's tools (a search, a review filter or panel, a tools group) opens the Lines tab, which
// reads them from the link as Review does; the rest open on Overview.
const LINES_FOCUS = new Set<string | undefined>(['all', 'flagged', 'compare', 'voices', 'source'])
const linksToLines = (r: Route, id: number): boolean =>
  r.name === 'drama' && r.id === id && r.stage === null && (!!r.find || !!r.tools || LINES_FOCUS.has(r.focus))

// The Overview facts, read again after each finished job; null until answered or when they can't be read.
function useTitleFacts(id: number, on: boolean, tick: number): TitleOverview | null {
  const [facts, setFacts] = useState<TitleOverview | null>(null)
  useEffect(() => {
    if (!on) return
    let cancelled = false
    getTitleOverview(id).then((f) => !cancelled && setFacts(f), () => undefined)
    return () => {
      cancelled = true
    }
  }, [id, on, tick])
  return facts
}

// The title's series, for the Episodes row; null outside a series or when it can't be read.
function useSeries(seriesId: number | null, on: boolean): SeriesPageData | null {
  const [series, setSeries] = useState<SeriesPageData | null>(null)
  useEffect(() => {
    if (!on || seriesId == null) return
    let cancelled = false
    getSeriesPage(seriesId).then((s) => {
      noteSeriesTitles(s.titles.map((t) => t.id))
      if (!cancelled) setSeries(s)
    }, () => undefined)
    return () => {
      cancelled = true
    }
  }, [seriesId, on])
  return series
}

// A stage opened from a Simple title page: the stage under a slim header, without the stage tab strip. With no stage it is
// an audio or video title's own page: its head, then the tabs Overview, Lines (Review's check queue and tools), Names
// (the glossary), Activity and Files. One component for both, so the lines' wiring is the same on the page and on Review.
export function SimpleStagePage({ id, title, error, refetch, drama, simple, stage, onView }: {
  id: number
  title: string
  error: unknown
  refetch: () => void
  drama: DramaDetail
  simple: boolean
  stage: StageId | null
  onView: (v: TitleView) => void
}) {
  const home = stage === null
  const steps = useTitleProgress(id, false)
  const { refresh } = steps
  const { lineCount, countFailed, translatedCount, exported, audioReady, riskCount, riskAsked, flowOn, onFlowProgress } = steps
  const route = useRoute()
  const [tab, setTab] = useState<HomeTab>(() => (linksToLines(route, id) ? 'lines' : 'overview'))
  // A link followed while the page is open (a search from the app header, say) moves to the Lines tab as well.
  const [seenRoute, setSeenRoute] = useState(route)
  if (seenRoute !== route) {
    setSeenRoute(route)
    if (linksToLines(route, id)) setTab('lines')
  }
  // The Lines tab waits for the line count before it picks the lines or its empty note, so neither flashes; a count
  // that cannot be read shows the lines, which say for themselves whether there are any.
  const waiting = home && lineCount === null && !countFailed
  const shown: StageId | null = home ? (tab === 'lines' && !waiting && (countFailed || (lineCount ?? 0) > 0) ? 'review' : null) : stage
  const review = shown === 'review'
  const [factsTick, setFactsTick] = useState(0)
  const facts = useTitleFacts(id, home, factsTick)
  const series = useSeries(drama.series_id, home)
  // A finished job changes the counts the steps show and what the title has cost, so they refresh with the stage.
  const onJobDone = useCallback(() => { refetch(); refresh(); setFactsTick((n) => n + 1) }, [refetch, refresh])
  // Review's writes change the check queue the step's note and button count, so they refresh it as well as the drama. A line
  // edit changes neither the cost nor what made the lines, so the Overview facts (a heavier read) wait for a finished job.
  const onLineWrite = useCallback(() => { refetch(); refresh() }, [refetch, refresh])
  const refetchDrama = review ? onLineWrite : refetch
  // Pressed where the lines are, the Check button opens the queue there and moves to its first line.
  const [checkSignal, setCheckSignal] = useState(0)
  const openQueue = useCallback(() => setCheckSignal((n) => n + 1), [])
  // The header's Search: where the lines are it asks them to show their search box. Elsewhere it goes to Review and leaves
  // a one-shot request there, because a counter would reach the lines already counted as seen when they mount.
  const [searchSignal, setSearchSignal] = useState(0)
  const searchPending = useRef(false)
  const takeSearch = useCallback(() => {
    const asked = searchPending.current
    searchPending.current = false
    return asked
  }, [])
  const onSearch = useCallback(() => {
    if (review) {
      setSearchSignal((n) => n + 1)
      return
    }
    searchPending.current = true
    if (home) setTab('lines')
    else window.location.hash = routeHref({ name: 'drama', id, stage: 'review' })
  }, [review, home, id])
  // The head's Check button opens the queue at its first card. From another tab it opens the Lines tab first and asks once the
  // lines have mounted: they count a signal raised before they mount as already seen.
  const checkPending = useRef(false)
  const onHomeCheck = useCallback(() => {
    if (review) {
      openQueue()
      return
    }
    checkPending.current = true
    setTab('lines')
  }, [review, openQueue])
  useEffect(() => {
    if (!review || !checkPending.current) return
    checkPending.current = false
    openQueue()
  }, [review, openQueue])
  // The Player button is drawn by the lines and shown in the header on Review's page, and above the lines on the title page.
  const [playerDock, setPlayerDock] = useState<HTMLElement | null>(null)
  const phone = useMediaQuery(TITLE_TOP_PHONE)
  useWantsPhoneBar(simple && review && phone)
  // The open card's place in the check queue, for the steps button's "1 of 3 to look at" and its progress bar.
  const [position, setPosition] = useState<QueuePlace | null>(null)
  // A phone's steps panel switches the lines between the queue and All, as a wider screen's switch row does.
  const [queueView, setQueueView] = useState<QueueView | null>(null)
  const [queueViewAsk, setQueueViewAsk] = useState<QueueViewAsk | undefined>(undefined)
  const askQueueView = useCallback((to: QueueViewAsk['to']) => setQueueViewAsk({ to }), [])
  // Where the lines are, a desktop shows the main button first in the Need a look row, which says when it has drawn it, so the button
  // is never missing and never drawn twice. Without lines it stays here: the one-button flow it may be would restart if moved mid-run.
  const [mainInLead, setMainInLead] = useState(false)
  // The title page's head holds its buttons, so only Review's page leads the Need a look row with one.
  const leads = !home && simple && review && !phone && !flowOn
  const leadsMain = leads && (lineCount ?? 0) > 0
  // The row's controls are drawn only once the button is final: its place, its words (the Check button counts the lines that
  // need a look, which the queue's size answers on its own) and the pills' position all follow from what is known by then.
  const answered = lineCount !== null || countFailed
  const leadReady = answered && (!leadsMain || riskAsked)
  const open = stage === 'source' ? sourceStep(route.name === 'drama' ? route.tab : undefined) : openStep(stage)
  const onCheck = review ? openQueue : undefined
  // Built from the counts, not the hook's object, so the stage's context changes only when the button does.
  const checkLead = useMemo(() => {
    if (!leads) return undefined
    const progress = { lineCount, translatedCount, exported, audioReady, riskCount, flowOn, onFlowProgress }
    const action = leadsMain ? <TitleMainAction id={id} progress={progress} onCheck={onCheck} /> : null
    return { action, ready: leadReady, onShown: setMainInLead }
  }, [leads, leadsMain, leadReady, id, lineCount, translatedCount, exported, audioReady, riskCount, flowOn, onFlowProgress, onCheck])
  const linesOnAll = linesOpenOnAll(home, { lineCount, translatedCount, exported, audioReady, riskCount })
  const seriesId = drama.series_id
  const episodes = useMemo(
    () => (!home && simple && review && seriesId != null ? <EpisodesList id={id} drama={drama} lineCount={lineCount} translatedCount={translatedCount} /> : null),
    [home, simple, review, seriesId, id, drama, lineCount, translatedCount],
  )
  const ctx = useMemo<StageContextValue>(
    () => ({ dramaId: id, drama, refetchDrama, onJobDone, simple, checkSignal, searchSignal, takeSearch, playerDock, checkLead, onPosition: setPosition, onQueueView: setQueueView, queueViewAsk, linesOnAll, episodes }),
    [id, drama, refetchDrama, onJobDone, simple, checkSignal, searchSignal, takeSearch, playerDock, checkLead, queueViewAsk, linesOnAll, episodes],
  )
  // `simple` is true only for audio and video, the only kinds whose Simple pages link to Review.
  const Stage = shown ? STAGE_COMPONENTS[shown] : null
  // Review leads back to the Library, as a title page opened directly does; the other steps lead back to the title page.
  const back = stage === 'review'
    ? { href: routeHref({ name: 'library' }), label: 'Back to Library', text: 'Library' }
    : { href: routeHref({ name: 'drama', id, stage: null }), label: 'Back to title page', text: 'Title page' }
  if (home) {
    const panel = (t: HomeTab, children: ReactNode) => (
      <div id={tabPanelId(HOME_PREFIX, t)} role="tabpanel" aria-labelledby={tabButtonId(HOME_PREFIX, t)} hidden={tab !== t} className="title-home-panel">
        {tab === t && children}
      </div>
    )
    return (
      <section className="workspace novel-title title-home" aria-label={`Title ${id} workspace`} aria-busy={waiting || undefined}>
        <TitleHead
          id={id}
          drama={drama}
          title={title}
          progress={steps}
          facts={facts}
          phone={phone}
          onJobFinished={onJobDone}
          onView={onView}
          onCheck={onHomeCheck}
          onSearch={onSearch}
        />
        <Tabs label="Title sections" idPrefix={HOME_PREFIX} tabs={HOME_TABS} active={tab} onSelect={setTab} />
        <ErrorBanner error={error} />
        {panel('overview', <OverviewPanel id={id} progress={steps} facts={facts} series={series} refreshKey={factsTick} onActivity={() => setTab('activity')} />)}
        {panel('lines', waiting ? (
          <div className="skeleton-block" role="status" aria-busy="true"><span className="visually-hidden">Loading…</span></div>
        ) : Stage ? (
          <>
            <div className="title-lines-row">
              {/* A phone shows one card at a time, so its way between the queue and every line sits here, with the card's place. */}
              {phone && queueView && (
                <button type="button" className={buttonClass('secondary', 'sm')} onClick={() => askQueueView(queueView.on ? 'all' : 'queue')}>{queueViewText(queueView)}</button>
              )}
              {phone && position && <span className="muted" data-testid="queue-position">{placeText(position)}</span>}
              {/* The lines draw an audio title's Player button here (a portal); display: contents keeps an empty slot from taking a gap. */}
              <span className="title-top-player" ref={setPlayerDock} />
            </div>
            <StageContext.Provider value={ctx}>
              <Stage />
            </StageContext.Provider>
          </>
        ) : (
          <p className="muted" data-testid="no-lines">
            {steps.audioReady ? "No lines yet. The button at the top makes them from the title's media." : 'No lines yet. Add audio, video or a transcript with the button at the top.'}
          </p>
        ))}
        {panel('names', (
          <StageContext.Provider value={ctx}>
            <GlossaryPanel defaultOpen retranslate={null} />
          </StageContext.Provider>
        ))}
        {panel('activity', <ActivityPanel id={id} facts={facts} />)}
        {panel('files', <FilesPanel id={id} />)}
      </section>
    )
  }
  return (
    <section className="workspace novel-title" aria-label={`Title ${id} workspace`}>
      {simple ? (
        <TitleTop
          id={id}
          drama={drama}
          title={title}
          back={back}
          badge={stage === 'review'}
          onJobFinished={onJobDone}
          onView={onView}
          progress={steps}
          openStep={open}
          onCheck={onCheck}
          onSearch={onSearch}
          playerSlot={setPlayerDock}
          position={position}
          queueView={queueView}
          onQueueView={askQueueView}
          mainElsewhere={leadsMain && mainInLead}
        />
      ) : (
        <>
          <header className="workspace-header">
            <ButtonLink href={routeHref({ name: 'drama', id, stage: null })} variant="ghost" size="sm" className="ws-back" aria-label="Back to title page">
              <span aria-hidden="true">‹</span>
              <span className="ws-back-text">Title page</span>
            </ButtonLink>
            <h1 data-testid="drama-title" title={title} lang={nameLang(title, drama)}>{title}</h1>
            <JobPill dramaId={id} onFinished={refetch} />
            <TitleViewSwitch view="simple" onChange={onView} />
            <OpenFolderButton open={() => openDramaFolder(id)} size="sm" className="ws-folder" title="Show this title's files on the PC" />
            <SourceLink href={drama.source_url} dramaId={id} className={buttonClass('secondary', 'sm', 'ws-source')} />
            {!safeHref(drama.source_url) && (
              <AddSourceLink id={id} />
            )}
          </header>
          <SimpleStepNav id={id} stages={STAGE_IDS.filter((s) => s !== 'review')} active={stage} kind={titleKind(drama.media_type, drama.content_mode)} />
        </>
      )}
      <ErrorBanner error={error} />
      <StageContext.Provider value={ctx}>
        {Stage && <Stage />}
      </StageContext.Provider>
    </section>
  )
}
