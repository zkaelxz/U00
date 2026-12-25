import { useCallback, useEffect, useState, type ReactNode } from 'react'

import { getDiagnostics, getModelCache, getSetupChecks } from '../api/diagnostics'
import { withTimeout } from '../api/client'
import { AppVersionLine } from '../components/AppVersionLine'
import { PageShell } from '../components/PageShell'
import { RetryBanner } from '../components/RetryBanner'
import { RemoteHealthLine } from '../components/RemoteHealthLine'
import { FlatPaneContext } from '../components/flatPane'
import { SidePane } from '../components/SidePane'
import { Tabs } from '../components/Tabs'
import { tabButtonId, tabPanelId } from '../components/tabIds'
import { useHolds } from '../hooks/useHolds'
import { useJobs } from '../hooks/useJobs'
import { usePcOnly } from '../hooks/usePcOnly'
import { menuUser, useSession } from '../hooks/useSession'
import { usePersistedState } from '../hooks/usePersistedState'
import { routeHref, useRoute, type Route } from '../router'
import type { DiagnosticsModelCache, DiagnosticsOverview, DiagnosticsSetupChecks } from '../types/diagnostics'
import { BrowserInstall } from './diagnostics/BrowserInstall'
import { FfmpegInstall } from './diagnostics/FfmpegInstall'
import { VoiceEngineInstall } from './diagnostics/VoiceEngineInstall'
import { DangerZone } from './diagnostics/DangerZone'
import { CudaRuntimeInstall } from './diagnostics/CudaRuntimeInstall'
import { DenoInstall } from './diagnostics/DenoInstall'
import { LogCopyCard } from './diagnostics/LogCopyCard'
import { LogSection } from './diagnostics/LogSection'
import { buttonClass } from '../components/uiClasses'
import { refreshedLine } from './settings/loadedModelsModel'
import { ModelHealthCard } from './diagnostics/ModelHealthCard'
import { ModelsList } from './diagnostics/ModelsList'
import { LoadedModelsCard } from './settings/LoadedModelsCard'
import { ProcessMemoryCard } from './settings/ProcessMemoryCard'
import { PackagesSection } from './diagnostics/PackagesSection'
import { PortsSection } from './diagnostics/PortsSection'
import { ResourcesSection } from './diagnostics/ResourcesSection'
import { UsageSection } from './diagnostics/UsageSection'
import { PyannoteSection } from './diagnostics/PyannoteSection'
import { RecommendedInstalls } from './diagnostics/RecommendedInstalls'
import { RealModelCheck } from './diagnostics/RealModelCheck'
import { SetupReadFailed } from './diagnostics/SetupReadFailed'
import { SetupSection } from './diagnostics/SetupSection'
import { headerBadges, headerLoading, setupRows, type AdminBusy } from './diagnostics/diagnosticsAdmin'
import {
  CARD_TAB, DIAGNOSTICS_TABS, cardAnchorId, isDiagnosticsTab, type DiagnosticsCard, type DiagnosticsTab,
} from './diagnostics/diagnosticsTabs'
import './diagnostics/diagnostics.css'
import { isActive, pollWhenSettled, shouldRefreshGpu, splitDependencies } from './diagnosticsFormat'
import { useInterval } from '../hooks/useInterval'

const POLL_MS = 3000
// Longer than a normal read, shorter than the client's own limit, so a stuck check ends in a message with a Retry.
const SETUP_READ_TIMEOUT_MS = 30_000
const SHOWING = { showing: true }
const HIDDEN = { showing: false }

// The gate sits outside the page so a member's browser never fires the
// diagnostics calls the server would refuse.
export default function DiagnosticsPage() {
  const holds = useHolds('admin.diagnostics')
  // An admin away from the PC lacks the right only because the server strips it off the PC.
  const awayAdmin = !!menuUser(useSession())?.is_admin
  if (!holds) {
    return (
      <PageShell width="standard" title="Diagnostics" label="Diagnostics" className="diag-page">
        <p className="muted" data-testid="diagnostics-not-allowed">
          {awayAdmin ? 'Diagnostics opens only at the main PC.' : 'Only an admin can see this page. Ask the PC owner to make you an admin.'}{' '}
          <a href={routeHref({ name: 'library' })}>Back to Library</a>
        </p>
      </PageShell>
    )
  }
  return <DiagnosticsContent />
}

const tabOfRoute = (r: Route): DiagnosticsTab | null =>
  r.name !== 'diagnostics' ? null : r.card ? CARD_TAB[r.card] : (r.tab ?? null)

function DiagnosticsContent() {
  const pc = usePcOnly()
  const route = useRoute()
  const { jobs, error: jobsError, polling, reload: refreshJobs } = useJobs()
  const [overview, setOverview] = useState<DiagnosticsOverview | null>(null)
  const [setup, setSetup] = useState<DiagnosticsSetupChecks | null>(null)
  const [checking, setChecking] = useState(false)
  const [cache, setCache] = useState<DiagnosticsModelCache | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [setupError, setSetupError] = useState<unknown>(null)
  const [cacheError, setCacheError] = useState<unknown>(null)
  // One install, upgrade or reset at a time; every admin button waits for it.
  const [adminBusy, setAdminBusy] = useState<AdminBusy>(null)
  // Set by Packages and Reset library while their pane is on screen (useDetailsOpen reads the pane).
  const [packagesOpen, setPackagesOpen] = useState(false)
  const [dangerOpen, setDangerOpen] = useState(false)
  const [memoryRefresh, setMemoryRefresh] = useState(0)
  const [memoryChecked, setMemoryChecked] = useState('')
  // Two cards report their own reading time; the pane shows the newer one beside its one Refresh.
  const noteMemoryChecked = useCallback((at: string) => {
    setMemoryChecked((prev) => (prev && new Date(prev).getTime() >= new Date(at).getTime() ? prev : at))
  }, [])
  const [queuedInstalls, setQueuedInstalls] = useState(0)
  const [modelProblems, setModelProblems] = useState(0)

  const [storedTab, setStoredTab] = usePersistedState<DiagnosticsTab>('diagnostics.tab', 'setup')
  // A link's tab wins over the remembered one from the first render, so the card it names is on screen
  // when the page mounts (Packages scrolls to the missing-transcription box as soon as it loads).
  const [tab, setTabState] = useState<DiagnosticsTab>(() =>
    tabOfRoute(route) ?? (isDiagnosticsTab(storedTab) ? storedTab : 'setup'))
  const selectTab = useCallback((t: DiagnosticsTab) => {
    setTabState(t)
    setStoredTab(t)
  }, [setStoredTab])
  // Each jump to a card bumps the signal, which opens that card's fold and scrolls to it.
  const [target, setTarget] = useState<{ card: DiagnosticsCard; n: number } | null>(null)
  const goTo = useCallback((card: DiagnosticsCard) => {
    selectTab(CARD_TAB[card])
    setTarget((t) => ({ card, n: (t?.n ?? 0) + 1 }))
  }, [selectTab])
  // A link's card or tab is followed each time the route changes (null: nothing seen yet, so the first render follows it too).
  const [seenRoute, setSeenRoute] = useState<typeof route | null>(null)
  if (route !== seenRoute) {
    setSeenRoute(route)
    if (route.name === 'diagnostics') {
      if (route.card) {
        setTabState(CARD_TAB[route.card])
        setTarget((t) => ({ card: route.card!, n: (t?.n ?? 0) + 1 }))
      } else if (route.tab) setTabState(route.tab)
    }
  }
  useEffect(() => {
    if (route.name !== 'diagnostics') return
    if (route.card) setStoredTab(CARD_TAB[route.card])
    else if (route.tab) setStoredTab(route.tab)
  }, [route, setStoredTab])
  useEffect(() => {
    if (!target) return
    const scroll = () => document.getElementById(cardAnchorId(target.card))?.scrollIntoView({ block: 'start' })
    // After the tab's panel is no longer hidden.
    const frame = requestAnimationFrame(() => {
      scroll()
      const heading = document.getElementById(cardAnchorId(target.card))?.querySelector<HTMLElement>('.section-title, .install-bar-title')
      // A fold's title is not focusable by default, so give it a roving tabindex first.
      heading?.setAttribute('tabindex', '-1')
      heading?.focus({ preventScroll: true })
    })
    // Cards above the target (Ports, Log) finish loading after the jump and push it down the page, so keep
    // it in place until the person scrolls or a couple of seconds pass.
    const panel = document.getElementById(tabPanelId('diagnostics', CARD_TAB[target.card]))
    const watcher = panel ? new ResizeObserver(scroll) : null
    if (panel) watcher?.observe(panel)
    const settle = () => watcher?.disconnect()
    const timer = setTimeout(settle, 2000)
    const byPerson = ['wheel', 'touchstart', 'keydown', 'pointerdown'] as const
    for (const ev of byPerson) window.addEventListener(ev, settle, { once: true, passive: true })
    return () => {
      cancelAnimationFrame(frame)
      clearTimeout(timer)
      settle()
      for (const ev of byPerson) window.removeEventListener(ev, settle)
    }
  }, [target])
  const signal = (card: DiagnosticsCard) => (target?.card === card ? target.n : 0)

  // Read apart, so a slow or failed Setup check shows its own message and Retry instead of holding the overview.
  const refreshSetup = useCallback(() => {
    getDiagnostics().then((o) => { setOverview(o); setError(null) }, setError)
    getSetupChecks(withTimeout(SETUP_READ_TIMEOUT_MS)).then(
      (c) => { setSetup(c); setSetupError(null); setChecking(false) },
      (e: unknown) => { setSetupError(e); setChecking(false) },
    )
  }, [])

  const refreshCache = useCallback(() => {
    getModelCache().then((c) => { setCache(c); setCacheError(null) }, setCacheError)
  }, [])

  useEffect(() => {
    refreshSetup()
    refreshCache()
  }, [refreshSetup, refreshCache])

  const loadError = error || jobsError || cacheError
  const active = jobs !== null && jobs.some((j) => isActive(j.status))
  const running = jobs?.filter((j) => isActive(j.status)).length ?? 0
  // While the stream is down: poll while a job runs, and while Packages or
  // Reset library is on screen (their buttons wait for running jobs).
  const watch = polling && (active || packagesOpen || dangerOpen)
  useInterval(() => void refreshJobs(), watch ? POLL_MS : null)
  // Memory in use changes while a GPU job runs; the overview is re-read only then, and not in a hidden tab.
  const [tabHidden, setTabHidden] = useState(() => document.visibilityState === 'hidden')
  useEffect(() => {
    const onChange = () => setTabHidden(document.visibilityState === 'hidden')
    document.addEventListener('visibilitychange', onChange)
    return () => document.removeEventListener('visibilitychange', onChange)
  }, [])
  const refreshGpu = shouldRefreshGpu(jobs, tabHidden)
  useEffect(() => {
    if (!refreshGpu) return
    return pollWhenSettled(() => getDiagnostics().then(setOverview), POLL_MS)
  }, [refreshGpu])
  const afterReset = useCallback(() => void refreshJobs(), [refreshJobs])

  const setupProblems = setup ? setupRows(setup, overview?.gpu ?? null).filter((r) => r.problem).length : null
  const deps = overview ? splitDependencies(overview.dependencies) : null
  const badges = headerBadges(setupProblems, deps?.installed.length ?? null,
    overview ? Object.keys(overview.dependencies).length : null, jobs ? running : null, adminBusy)

  const attention: Partial<Record<DiagnosticsTab, number>> = { setup: setupProblems ?? 0, packages: queuedInstalls, 'model-status': modelProblems }
  // Away from the main PC the PC-only panes would be empty; a link to one lands on Setup.
  const shownTabs = DIAGNOSTICS_TABS.filter((t) => !(t.pcOnly && pc === 'remote'))
  const shownTab = shownTabs.some((t) => t.id === tab) ? tab : 'setup'
  // Panes stay mounted (hidden) so a running install or a half-typed confirm survives switching.
  const panel = (id: DiagnosticsTab, children: ReactNode) => (
    <div key={id} id={tabPanelId('diagnostics', id)} role="tabpanel" aria-labelledby={tabButtonId('diagnostics', id)} className="diag-panel" hidden={shownTab !== id}>
      <FlatPaneContext.Provider value={shownTab === id ? SHOWING : HIDDEN}>{children}</FlatPaneContext.Provider>
    </div>
  )
  // An anchor for deep links; a card that renders nothing (no browser problem to fix) leaves no gap.
  const card = (id: DiagnosticsCard, children: ReactNode) => <div id={cardAnchorId(id)} className="diag-card">{children}</div>

  return (
    <PageShell
      width="standard"
      title="Diagnostics"
      label="Diagnostics"
      className="diag-page"
      meta={(
        <p className="page-meta muted">
          <span data-testid="diagnostics-summary">
            {badges.length ? badges.map((b, i) => (
              <span key={b.key}>{i > 0 && ' · '}<span className={b.tone === 'warn' ? 'diag-meta-warn' : undefined}>{b.text}</span></span>
            )) : headerLoading(badges, !!(error || jobsError)) && 'Loading…'}
          </span>
          <AppVersionLine inline />
          <RemoteHealthLine inline />
        </p>
      )}
    >
      {/* One banner for the page's reads: with the PC not answering they all fail with the same words. */}
      <RetryBanner error={loadError} onRetry={() => { setSetupError(null); refreshSetup(); refreshCache(); void refreshJobs() }} />
      <SidePane phoneList openKey={route.name === 'diagnostics' ? (route.card ?? route.tab ?? null) : null} nav={(
        <Tabs
          side
          label="Diagnostics"
          idPrefix="diagnostics"
          tabs={shownTabs.map((t) => ({ ...t, attention: attention[t.id] }))}
          active={shownTab}
          onSelect={selectTab}
        />
      )}>
      {panel('setup', (
        <>
        {/* Each install shows only while its tool is missing, so what needs fixing comes first. */}
        {card('browser', (
          <BrowserInstall pc={pc} jobsActive={active} busy={adminBusy}
            onStarted={() => void refreshJobs()} onFinished={refreshSetup} />
        ))}
        {card('ffmpeg', (
          <FfmpegInstall pc={pc} jobsActive={active} busy={adminBusy}
            onStarted={() => void refreshJobs()} onFinished={refreshSetup} />
        ))}
        {card('cuda-runtime', (
          <CudaRuntimeInstall pc={pc} jobsActive={active} busy={adminBusy}
            onStarted={() => void refreshJobs()} onFinished={refreshSetup} />
        ))}
        {card('deno', (
          <DenoInstall pc={pc} jobsActive={active} busy={adminBusy}
            onStarted={() => void refreshJobs()} onFinished={refreshSetup} />
        ))}
        {card('recommended', <RecommendedInstalls openSignal={signal('recommended')} />)}
        {card('setup', setup ? (
          <SetupSection
            checks={setup}
            gpu={overview?.gpu ?? null}
            openSignal={signal('setup')}
            checking={checking}
            onRecheck={() => {
              setChecking(true)
              refreshSetup()
            }}
          />
        ) : setupError && !loadError ? (
          <SetupReadFailed error={setupError} onRetry={() => { setSetupError(null); refreshSetup() }} />
        ) : !setupError && (
          <p className="muted">Loading…</p>
        ))}
        </>
      ))}

      {panel('packages', (
        <>
          {card('packages', overview && (
            <PackagesSection
              overview={overview}
              pc={pc}
              jobsActive={active}
              busy={adminBusy}
              onBusy={setAdminBusy}
              onChanged={refreshSetup}
              onOpenChange={setPackagesOpen}
              onJobStarted={() => void refreshJobs()}
              onQueuedChange={setQueuedInstalls}
              openSignal={signal('packages')}
              pickPackage={route.name === 'diagnostics' ? route.pkg : undefined}
            />
          ))}
          <h2 className="subhead" id="voice-engines-heading">Voice cloning engines</h2>
          <div className="diag-voice-grid">
          {card('omnivoice', (
            <VoiceEngineInstall engine="omnivoice" pc={pc} jobsActive={active} busy={adminBusy}
              onStarted={() => void refreshJobs()} onFinished={refreshSetup} />
          ))}
          {card('qwen3-tts', (
            <VoiceEngineInstall engine="qwen3_tts" pc={pc} jobsActive={active} busy={adminBusy}
              onStarted={() => void refreshJobs()} onFinished={refreshSetup} />
          ))}
          {card('chatterbox', (
            <VoiceEngineInstall engine="chatterbox" pc={pc} jobsActive={active} busy={adminBusy}
              onStarted={() => void refreshJobs()} onFinished={refreshSetup} />
          ))}
          </div>
        </>
      ))}

      {panel('speaker', card('speaker', <PyannoteSection openSignal={signal('speaker')} />))}
      {panel('model-status', card('model-status', <ModelHealthCard pc={pc} onProblems={setModelProblems} openSignal={signal('model-status')} />))}
      {panel('models', (
        card('models', (
          <ModelsList engines={overview?.model_engine_versions ?? []} cache={cache} pc={pc}
            onChanged={refreshCache} onGoTo={goTo} openSignal={signal('models')} />
        ))
      ))}
      {panel('loaded', (
        <>
          <div className="diag-refresh-row">
            <button type="button" className={buttonClass('secondary', 'sm')} aria-label="Refresh" title="Refresh both lists"
              onClick={() => setMemoryRefresh((n) => n + 1)}>
              ↻
            </button>
            {memoryChecked && <span className="muted" data-testid="memory-refreshed">{refreshedLine(memoryChecked)}</span>}
          </div>
          {card('loaded-models', <LoadedModelsCard key={memoryRefresh} openSignal={signal('loaded-models')} onChecked={noteMemoryChecked} />)}
          {card('process-memory', <ProcessMemoryCard key={memoryRefresh} openSignal={signal('process-memory')} onChecked={noteMemoryChecked} />)}
        </>
      ))}
      {panel('test-models', card('test-models', <RealModelCheck pc={pc} jobsActive={active} openSignal={signal('test-models')} />))}
      {panel('system', (
        <>
          {card('resources', <ResourcesSection openSignal={signal('resources')} />)}
          {card('ports', <PortsSection pc={pc} openSignal={signal('ports')} />)}
        </>
      ))}
      {panel('usage', card('usage', <UsageSection openSignal={signal('usage')} />))}
      {panel('log', (
        <>
          {card('log', <LogSection openSignal={signal('log')} />)}
          {pc !== 'remote' && card('log-copy', <LogCopyCard />)}
        </>
      ))}
      {panel('reset', card('reset', (
        <DangerZone pc={pc} jobsActive={active} busy={adminBusy} onBusy={setAdminBusy} onReset={afterReset}
          onOpenChange={setDangerOpen} openSignal={signal('reset')} />
      )))}
      </SidePane>
    </PageShell>
  )
}
