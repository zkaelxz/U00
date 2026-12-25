import { useEffect, useMemo, useState, type ComponentProps, type Dispatch, type ReactNode, type SetStateAction } from 'react'
import { hasStatus } from '../api/client'
import {
  clampGpuMaxParallel,
  fetchSettingsSchema,
  getSettings,
  GPU_MAX_PARALLEL_MAX,
  gpuMaxParallelHelp,
  TOGGLES,
  updateGpuMaxParallel,
  updateSetting,
} from '../api/settings'
import { Card } from '../components/Card'
import { ErrorBanner } from '../components/ErrorBanner'
import { RetryBanner } from '../components/RetryBanner'
import { AppVersionLine } from '../components/AppVersionLine'
import { PageShell } from '../components/PageShell'
import { buttonClass } from '../components/uiClasses'
import { downloadBlob } from '../components/downloadBlob'
import { getSupportBundle } from '../api/diagnostics'
import { Field } from '../components/Field'
import { Toggle } from '../components/Toggle'
import { usePersistedState } from '../hooks/usePersistedState'
import { useHolds } from '../hooks/useHolds'
import { usePcOnly } from '../hooks/usePcOnly'
import { useFeatures } from '../hooks/useFeatures'
import { featureOn } from '../api/features'
import { refreshReadiness, useReadiness } from '../hooks/useReadiness'
import { canReadSettings, useSession } from '../hooks/useSession'
import { routeHref, useRoute } from '../router'
import { NeedsInstall } from './readiness/NeedsInstall'
import { gpuOnText, gpuSettingNote, type Need } from './readiness/needs'
import { UpdatesCard } from './settings/UpdatesCard'
import { DeveloperModeCard } from './settings/DeveloperModeCard'
import { DevicesCard } from './settings/DevicesCard'
import { EngineRoutingCard } from './settings/EngineRoutingCard'
import { OpenAICompatibleCard } from './settings/OpenAICompatibleCard'
import { ExtensionDevicesCard } from './settings/ExtensionDevicesCard'
import { ExtensionSection } from './settings/ExtensionSection'
import { LanguagePacksCard } from './settings/LanguagePacksCard'
import { KeysFileCard } from './settings/KeysFileCard'
import { InboxCard } from './settings/InboxCard'
import { QuickVideoCard } from './settings/QuickVideoCard'
import { JellyfinSection } from './settings/JellyfinSection'
import { NotificationsSection } from './settings/NotificationsSection'
import { NO_DESKTOP_POPUPS } from './settings/notifications'
import { PcAlertsCard } from './settings/PcAlertsCard'
import { OllamaKeyCard } from './settings/OllamaKeyCard'
import { showOllamaKey } from './settings/ollamaKeyModel'
import { PastCostsCard } from './settings/PastCostsCard'
import { SpendHistoryCard } from './settings/SpendHistoryCard'
import { CustomizeMenuCard } from './settings/CustomizeMenuCard'
import { ReadingCard } from './settings/ReadingCard'
import { DisplayCard } from './settings/DisplayCard'
import { PhoneAppCard } from './settings/PhoneAppCard'
import { inPhoneShell } from '../phoneShell'
import { AdvancedCard, DefaultsCard, EndpointsCard, KeepFreeMemory, SpendingCard } from './settings/PreferencesSections'
import { SharingCard } from './settings/SharingCard'
import { YourLimitsCard } from './settings/YourLimitsCard'
import { myLimits } from './settings/limitsModel'
import { BlockedPhrasesCard, SpeakerDetectionCard } from './settings/TranscriptionCards'
import { TimingSettingsCard } from './settings/TimingSettingsCard'
import { useDeveloperMode } from '../hooks/developerMode'
import { TranscriptionExperimentsCard } from './settings/TranscriptionExperimentsCard'
import { WebSearchSection } from './settings/WebSearchSection'
import type { SettingsOverview, SettingsSchemaRow, SettingsToggleKey } from '../types/settings'
import { cardsToShow, FEATURE_CARDS, filterElsewhere, filterSettings, PC_ONLY_CARDS, SETTINGS_INDEX, SETTINGS_TABS, tabFoldKeys, tabOfCard, withParents, type SettingsTab } from './settings/settingsIndex'
import { CardChangesProvider, FoldControls, FoldSignalsProvider, SettingsCard, SettingsSearch, VisibleCardsProvider, type FoldSignals } from './settings/SettingsSearch'
import { CardAttentionProvider, useCardAttention, useSettingsAttention } from './settings/settingsAttention'
import { useSettingsChanges } from './settings/settingsChanges'
import { Tabs } from '../components/Tabs'
import { SidePane } from '../components/SidePane'
import { seedPageTabFolds } from '../components/sectionStorage'
import { tabButtonId, tabPanelId } from '../components/tabIds'
import './settings/settings.css'

// Members who get 403 on the settings call see only these cards: their own account tab, plus Update Baihe
// for an admin on the household address, whose update works from a phone.
const MEMBER_CARDS = new Set([...SETTINGS_TABS.find((t) => t.id === 'account')!.cards.map((c) => c.id), 'updates'])
const ALL_CARDS = new Set(SETTINGS_INDEX.map((entry) => entry.cardId))

// The parts of Transcription tuning, named as their own cards title them, for its closed summary.
const TUNING_PARTS = [
  { id: 'timing-splitting', name: 'Timing and splitting' },
  { id: 'blocked-phrases', name: 'Blocked phrases' },
  { id: 'speaker-detection', name: 'Speaker detection' },
  { id: 'transcription-experiments', name: 'Advanced transcription' },
]

const TOGGLE_HELP: Partial<Record<SettingsToggleKey, string>> = {
  gpu_limit_enabled:
    'Jobs beyond the number set here wait in line, so the GPU does not run out of memory. To keep graphics memory or RAM free for other programs, see Keep free memory below.',
  notify_on_completion: 'Shows a Windows pop-up on this PC when a job finishes.',
  use_gpu:
    'Transcription, speaker detection and comic text removal run on the GPU when there is one (much faster). Off runs them on the processor, and a title with Separate vocals first turned on stops, because that step cannot be kept off the GPU.',
  bulk_auto_resume:
    'On: after a restart, unfinished translation batches wait until you press Resume on the title, and one notification says so, so nothing is spent until then. Off: they still wait for Resume, with no notification.',
}

// A tab left open would otherwise show old text, and typing in it would save over what another tab changed.
function useFreshSettings(settings: SettingsOverview | null, setSettings: Dispatch<SetStateAction<SettingsOverview | null>>) {
  useEffect(() => {
    if (!settings) return
    // Dropped when anything changed while it loaded: a switch flipped meanwhile must not spring back.
    const refresh = () => void getSettings().then((fresh) => setSettings((cur) => (cur === settings ? fresh : cur)), () => {})
    window.addEventListener('focus', refresh)
    return () => window.removeEventListener('focus', refresh)
  }, [settings, setSettings])
}

export default function SettingsPage() {
  useState(() => seedPageTabFolds('settings', Object.fromEntries(SETTINGS_TABS.map((t) => [t.id, tabFoldKeys(t.id)]))))
  const [settings, setSettings] = useState<SettingsOverview | null>(null)
  const { readiness } = useReadiness()
  const gpuNote = gpuSettingNote(readiness)
  const [schema, setSchema] = useState<SettingsSchemaRow[] | null>(null)
  const [error, setError] = useState<unknown>(null)
  // A failed load leaves only the My account and look tab, so it gets a Retry rather than a dismissable banner.
  const [loadError, setLoadError] = useState<unknown>(null)
  const [settingsRefused, setSettingsRefused] = useState(false)
  const [loadTry, setLoadTry] = useState(0)
  // The routing card reloads after any key, endpoint or preference save here
  // (a replaced key keeps configured=true but clears its Test).
  const [routingToken, setRoutingToken] = useState(0)
  const bumpRouting = () => setRoutingToken((t) => t + 1)
  const cardChanges = useSettingsChanges()
  const attention = useSettingsAttention()
  const [storedTab, setStoredTab] = usePersistedState<SettingsTab>('settings.tab', 'translation')
  // A search hit or a link opens its card, and Expand all / Collapse all act on the tab on screen: see FoldSignals.
  const [opens, setOpens] = useState<Record<string, number>>({})
  const [bulk, setBulk] = useState<FoldSignals['bulk']>(() =>
    Object.fromEntries(SETTINGS_TABS.map((t) => [t.id, { expand: 0, collapse: 0 }])) as FoldSignals['bulk'])
  const openCards = (ids: Iterable<string>) =>
    setOpens((cur) => {
      const next = { ...cur }
      for (const id of ids) next[id] = (next[id] ?? 0) + 1
      return next
    })
  const [query, setQuery] = useState('')
  // Bumped to open the Advanced card's Sections: on a search hit, and for the uploads deep link.
  const [advancedSignal, setAdvancedSignal] = useState(0)
  const [uploadsSignal, setUploadsSignal] = useState(0)
  const [jumpTo, setJumpTo] = useState<{ id: string; n: number } | null>(null)
  const route = useRoute()
  const wantsUploads = route.name === 'settings' && route.section === 'uploads'
  // The older section links name a card too: uploads lives inside Advanced.
  const wantedCard = route.name !== 'settings' ? undefined : (route.card ?? (wantsUploads ? 'advanced' : route.section))
  const loaded = settings !== null
  // Every target is a card of a tab that only exists once the settings load.
  useEffect(() => {
    if (loaded && wantedCard) setStoredTab(tabOfCard(wantedCard)!)
  }, [wantedCard, wantsUploads, loaded, setStoredTab])
  // Compared during render (null: nothing seen yet) so each change of target bumps its signals once.
  const [seenTarget, setSeenTarget] = useState<{ card: string | undefined; uploads: boolean; loaded: boolean } | null>(null)
  if (seenTarget === null || seenTarget.card !== wantedCard || seenTarget.uploads !== wantsUploads || seenTarget.loaded !== loaded) {
    setSeenTarget({ card: wantedCard, uploads: wantsUploads, loaded })
    if (loaded && wantedCard) {
      if (wantsUploads) setUploadsSignal((n) => n + 1)
      openCards(withParents([wantedCard]))
      setJumpTo((cur) => ({ id: wantedCard, n: (cur?.n ?? 0) + 1 }))
    }
  }
  useEffect(() => {
    if (!jumpTo) return
    const el = document.getElementById(`settings-card-${jumpTo.id}`)
    if (!el) return
    el.scrollIntoView({ block: 'start' })
    // Arriving from a link or search: keyboard and screen-reader users land on the card, and sighted ones see which it is.
    // The tab holding the card may still be hidden on this pass, where focus is refused; the realign below retries.
    el.focus({ preventScroll: true })
    el.classList.add('settings-card-arrived')
    const unmark = window.setTimeout(() => el.classList.remove('settings-card-arrived'), 1800)
    // Cards above the target finish loading after the jump and push it out of
    // view, so keep it aligned until the page stops growing or the person scrolls.
    const page = el.closest('.settings-page')
    if (!page || typeof ResizeObserver === 'undefined') return
    const realign = () => {
      el.scrollIntoView({ block: 'start' })
      if (document.activeElement !== el) el.focus({ preventScroll: true })
    }
    const observer = new ResizeObserver(realign)
    observer.observe(page)
    const stop = () => observer.disconnect()
    const timer = window.setTimeout(stop, 1500)
    const inputEvents = ['wheel', 'touchstart', 'keydown', 'pointerdown'] as const
    inputEvents.forEach((name) => window.addEventListener(name, stop, { once: true, passive: true }))
    return () => {
      stop()
      window.clearTimeout(timer)
      window.clearTimeout(unmark)
      el.classList.remove('settings-card-arrived')
      inputEvents.forEach((name) => window.removeEventListener(name, stop))
    }
  }, [jumpTo])

  const session = useSession()
  const sessionPending = session.status === 'loading'
  const readsSettings = canReadSettings(session)
  // A new attempt drops the last failure up front; compared during render (null: nothing seen yet).
  const [seenLoad, setSeenLoad] = useState<{ pending: boolean; reads: boolean; attempt: number } | null>(null)
  if (seenLoad === null || seenLoad.pending !== sessionPending || seenLoad.reads !== readsSettings || seenLoad.attempt !== loadTry) {
    setSeenLoad({ pending: sessionPending, reads: readsSettings, attempt: loadTry })
    if (!sessionPending && readsSettings) setLoadError(null)
  }
  useEffect(() => {
    // Not an admin here (a member, or an admin on the household address, which has no admin
    // settings): the admin cards stay hidden and Sharing below still shows, so ask for nothing.
    if (sessionPending || !readsSettings) return
    // A 403 from an older server means the same.
    getSettings().then(setSettings, (e: unknown) => {
      if (hasStatus(e, 403)) setSettingsRefused(true)
      else setLoadError(e)
    })
    // One banner for both loads: a stopped server fails them together, and Retry reloads both.
    fetchSettingsSchema().then(setSchema, (e: unknown) => {
      if (!(hasStatus(e, 403))) setLoadError((cur: unknown) => cur ?? e)
    })
  }, [sessionPending, readsSettings, loadTry])
  useFreshSettings(settings, setSettings)

  async function toggle(key: SettingsToggleKey, value: boolean) {
    if (!settings) return
    const previous = settings
    setError(null)
    setSettings((cur) => (cur ? { ...cur, [key]: value } : cur)) // optimistic
    try {
      const saved = await updateSetting(key, value)
      setSettings((cur) => (cur ? { ...cur, [key]: saved[key] } : saved))
    } catch (e) {
      setSettings((cur) => (cur ? { ...cur, [key]: previous[key] } : cur)) // roll back
      setError(e)
    }
  }

  async function setGpuMaxParallel(raw: number) {
    if (!settings || !Number.isFinite(raw)) return
    const value = clampGpuMaxParallel(raw)
    const previous = settings
    setError(null)
    setSettings((cur) => (cur ? { ...cur, gpu_max_parallel: value } : cur)) // optimistic
    try {
      const saved = await updateGpuMaxParallel(value)
      setSettings((cur) => (cur ? { ...cur, gpu_max_parallel: saved.gpu_max_parallel } : saved))
    } catch (e) {
      setSettings((cur) => (cur ? { ...cur, gpu_max_parallel: previous.gpu_max_parallel } : cur)) // roll back
      setError(e)
    }
  }

  const toggleField = (key: SettingsToggleKey) => {
    const label = TOGGLES.find((t) => t.key === key)!.label
    return (
      <Field label={label} help={TOGGLE_HELP[key]}>
        <Toggle checked={settings![key]} onChange={(next) => toggle(key, next)} />
      </Field>
    )
  }

  const prefProps = settings
    ? {
        settings,
        schema,
        onSettings: (s: SettingsOverview | ((cur: SettingsOverview) => SettingsOverview)) => {
          setSettings(typeof s === 'function' ? (cur) => (cur ? s(cur) : cur) : s)
          bumpRouting()
        },
      }
    : null

  // A card that renders nothing for this person must not draw search hits to its tab.
  const ownKeyShown = showOllamaKey(session)
  const limitsShown = myLimits(session) !== null
  const pcMode = usePcOnly()
  const remote = pcMode === 'remote'
  const features = useFeatures()
  // Advanced transcription holds experiments nobody asked for by default; the saved values keep applying to runs while it is hidden.
  const developerMode = useDeveloperMode()
  const canUpdate = useHolds('system.update')
  const available: ReadonlySet<string> = useMemo(() => {
    const cards = loaded ? ALL_CARDS : MEMBER_CARDS
    return new Set([...cards].filter((id) => (ownKeyShown || id !== 'ollama-key') && (limitsShown || id !== 'limits') && (inPhoneShell() || id !== 'phone-app') && (canUpdate || id !== 'updates')
      && !(remote && PC_ONLY_CARDS.has(id)) && !(id === 'transcription-experiments' && !developerMode) && !(id in FEATURE_CARDS && !featureOn(FEATURE_CARDS[id], features))))
  }, [loaded, ownKeyShown, limitsShown, canUpdate, remote, features, developerMode])
  const shown = (id: string) => available.has(id)
  const searching = query.trim() !== ''
  const match = useMemo(() => filterSettings(query, available), [query, available])
  const canDiagnostics = useHolds('admin.diagnostics')
  const canLibrary = useHolds('library.read')
  const canUsers = useHolds('admin.users.read')
  const elsewhere = useMemo(
    () => filterElsewhere(query, (entry) => ({ 'admin.diagnostics': canDiagnostics, 'admin.users.read': canUsers, 'library.read': canLibrary })[entry.requires] && (!entry.pcOnly || pcMode === 'local')),
    [query, canDiagnostics, canUsers, canLibrary, pcMode],
  )
  const visibleTabs = SETTINGS_TABS.filter((t) => t.cards.some((c) => shown(c.id)))
  // Before the settings load only the member cards exist: land on the account tab, not Updates, whose open
  // card would repeat the Retry banner's complaint when the server is down.
  const fallbackTab = (!loaded && visibleTabs.find((t) => t.id === 'account')) || visibleTabs[0]
  const stored = visibleTabs.some((t) => t.id === storedTab) ? storedTab : fallbackTab.id
  // A search shows its hits even when they are on another tab; the saved tab is left alone.
  const active = searching && match.counts[stored] === 0
    ? (visibleTabs.find((t) => match.counts[t.id] > 0)?.id ?? stored)
    : stored
  const searchHitsAdvanced = searching && match.cardIds.has('advanced')
  const [seenSearch, setSeenSearch] = useState<{ advanced: boolean; query: string } | null>(null)
  if (seenSearch === null || seenSearch.advanced !== searchHitsAdvanced || seenSearch.query !== query) {
    setSeenSearch({ advanced: searchHitsAdvanced, query })
    if (searchHitsAdvanced) setAdvancedSignal((n) => n + 1)
  }
  // A hit opens its card, even one the person closed before.
  const [seenMatch, setSeenMatch] = useState<{ match: typeof match; searching: boolean } | null>(null)
  if (seenMatch === null || seenMatch.match !== match || seenMatch.searching !== searching) {
    setSeenMatch({ match, searching })
    if (searching) openCards(withParents(match.cardIds))
  }
  const foldAll = (what: 'expand' | 'collapse') =>
    setBulk((cur) => ({ ...cur, [active]: { ...cur[active], [what]: cur[active][what] + 1 } }))
  const signals = useMemo(() => ({ opens, bulk }), [opens, bulk])
  const searchShows = useMemo(() => cardsToShow(match.cardIds), [match])

  const panel = (id: SettingsTab, children: ReactNode) => (
    <div key={id} id={tabPanelId('settings', id)} role="tabpanel" aria-labelledby={tabButtonId('settings', id)} className="settings-panel" hidden={active !== id}>
      {children}
    </div>
  )
  const jobsSummary = settings
    ? `${gpuOnText(settings.use_gpu, readiness)} · ${
        settings.gpu_limit_enabled ? `${settings.gpu_max_parallel} GPU job${settings.gpu_max_parallel === 1 ? '' : 's'} at once` : 'no GPU job limit'
      }`
    : undefined
  // While an admin's settings are still loading only two of the sections are known; drawing that short list
  // first would swap it for the full one a moment later.
  const sectionList = visibleTabs.length > 1 && (loaded || !readsSettings || settingsRefused || loadError != null) && (
    <Tabs
      side
      label="Settings"
      idPrefix="settings"
      tabs={visibleTabs.map((t) => ({ id: t.id, label: t.label, ...(searching ? { count: match.counts[t.id] } : { attention: attention.byTab[t.id] }) }))}
      active={active}
      onSelect={setStoredTab}
    />
  )
  // The public address check and the household's accounts live on the People and access page.
  return (
    <PageShell
      width="narrow"
      title="Settings"
      label="Settings"
      className="settings-page"
      meta={<AppVersionLine />}
      actions={(
        <>
          {canDiagnostics && <SendLogsButton onError={setError} />}
          <a className={buttonClass('ghost', 'sm')} href={routeHref({ name: 'help' })} aria-label="Help: user guide" title="Help: user guide">?</a>
        </>
      )}
      tabs={(
        <>
          <div className="settings-tabrow">
            {loaded && <SettingsSearch query={query} onQuery={setQuery} total={searching ? match.total : null} />}
            <FoldControls onExpand={() => foldAll('expand')} onCollapse={() => foldAll('collapse')} />
          </div>
        </>
      )}
    >
      {remote && <p className="muted">Engines, costs, backups and other settings can only be changed on the main PC.</p>}
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
      {(!loaded || !schema) && <RetryBanner error={loadError} onRetry={() => setLoadTry((n) => n + 1)} />}
      {searching && match.total === 0 && <p className="settings-note">No settings match “{query.trim()}”.</p>}
      {elsewhere.length > 0 && (
        <nav className="settings-elsewhere" aria-label="On other pages">
          <p className="settings-note">On other pages:</p>
          <ul>
            {elsewhere.map((entry) => (
              <li key={`${entry.page}-${entry.label}`}><a href={routeHref(entry.to)}>{entry.page}: {entry.label}</a></li>
            ))}
          </ul>
        </nav>
      )}
      <SidePane nav={sectionList} phoneList openKey={wantedCard ?? null}>
      <CardChangesProvider value={cardChanges}>
      <CardAttentionProvider value={attention.report}>
      <FoldSignalsProvider value={signals}>
      <VisibleCardsProvider value={searching ? searchShows : null}>
        {settings && prefProps && panel('translation', (
          <>
            <SettingsCard id="engine-routing">
              <EngineRoutingCard
                refreshToken={routingToken}
                settings={settings}
                onKey={(r) => prefProps.onSettings((cur) => ({ ...cur, engine_keys: { ...cur.engine_keys, [r.engine]: r.configured } }))}
                geminiFreeTier={settings.gemini_free_tier}
                onGeminiFreeTier={(next) => void toggle('gemini_free_tier', next)}
              />
            </SettingsCard>
            {shown('openai-compatible') && <SettingsCard id="openai-compatible"><OpenAICompatibleCard {...prefProps} /></SettingsCard>}
            {shown('server-addresses') && <SettingsCard id="server-addresses"><EndpointsCard {...prefProps} /></SettingsCard>}
            {shown('defaults') && <SettingsCard id="defaults"><DefaultsCard {...prefProps} /></SettingsCard>}
            <SettingsCard id="language-packs"><LanguagePacksCard /></SettingsCard>
            {shown('quick-video') && <SettingsCard id="quick-video"><QuickVideoCard /></SettingsCard>}
          </>
        ))}
        {settings && prefProps && panel('costs', (
          <>
            {shown('spending') && <SettingsCard id="spending"><SpendingCard {...prefProps} /></SettingsCard>}
            {shown('spend-history') && <SettingsCard id="spend-history"><SpendHistoryCard /></SettingsCard>}
            {shown('past-costs') && <SettingsCard id="past-costs"><PastCostsCard /></SettingsCard>}
          </>
        ))}
        {settings && prefProps && panel('transcription', (
          <>
            {shown('performance') && (
              <SettingsCard id="performance" summary={jobsSummary}>
                <Card title="Jobs and GPU" aria-label="Jobs and GPU">
                  <div className="setting-list">
                    {toggleField('use_gpu')}
                    {gpuNote && <GpuNote need={gpuNote} />}
                    <Field label="Limit GPU jobs running at once" help={`${TOGGLE_HELP.gpu_limit_enabled} ${gpuMaxParallelHelp(settings.gpu_max_parallel)}`}>
                      <span className="gpu-limit-row">
                        <Toggle checked={settings.gpu_limit_enabled} aria-label="Limit GPU jobs running at once" onChange={(next) => toggle('gpu_limit_enabled', next)} />
                        {settings.gpu_limit_enabled && (
                          <input
                            type="number"
                            aria-label="GPU jobs at once"
                            min={1}
                            max={GPU_MAX_PARALLEL_MAX}
                            step={1}
                            value={settings.gpu_max_parallel}
                            onChange={(e) => setGpuMaxParallel(e.target.valueAsNumber)}
                          />
                        )}
                      </span>
                    </Field>
                    {toggleField('bulk_auto_resume')}
                  </div>
                  <KeepFreeMemory {...prefProps} />
                </Card>
              </SettingsCard>
            )}
            {shown('transcription-tuning') && <TranscriptionTuning shown={shown} prefProps={prefProps} />}
          </>
        ))}
        {settings && prefProps && panel('connections', (
          <>
            {(shown('notifications') || shown('pc-alerts')) && <h2 className="settings-subhead subhead settings-group-head">Alerts</h2>}
            {shown('notifications') && (
              <SettingsCard id="notifications">
                <NotificationsSection
                  popupOn={settings.notify_on_completion && settings.desktop_popups !== false}
                  notifyToggle={
                    <div className="setting-list">
                      {toggleField('notify_on_completion')}
                      {settings.desktop_popups === false && <p className="muted">{NO_DESKTOP_POPUPS}</p>}
                    </div>
                  }
                />
              </SettingsCard>
            )}
            {shown('pc-alerts') && <SettingsCard id="pc-alerts"><PcAlertsCard /></SettingsCard>}
            {(shown('jellyfin') || shown('extension')) && <h2 className="settings-subhead subhead settings-group-head">Services</h2>}
            {shown('jellyfin') && <SettingsCard id="jellyfin"><JellyfinSection /></SettingsCard>}
            {shown('extension') && <SettingsCard id="extension"><ExtensionSection /></SettingsCard>}
            {shown('inbox') && <h2 className="settings-subhead subhead settings-group-head">Folders on this PC</h2>}
            {shown('inbox') && <SettingsCard id="inbox"><InboxCard /></SettingsCard>}
          </>
        ))}
        {/* Outside the settings gate: every signed-in person has a share-new-items choice and
            manages their own devices and extension tokens, and Update Baihe needs only system.update. */}
        {panel('updates', shown('updates') && <SettingsCard id="updates"><UpdatesCard /></SettingsCard>)}
        {panel('account', (
          <>
            <h2 className="settings-subhead subhead settings-group-head">Look</h2>
            {shown('display') && <SettingsCard id="display"><DisplayCard /></SettingsCard>}
            <SettingsCard id="reading"><ReadingCard /></SettingsCard><SettingsCard id="customize-menu"><CustomizeMenuCard /></SettingsCard>
            <h2 className="settings-subhead subhead settings-group-head">Account</h2>
            <SettingsCard id="sharing"><SharingCard /></SettingsCard>
            {shown('limits') && <SettingsCard id="limits"><YourLimitsCard /></SettingsCard>}
            <SettingsCard id="ollama-key"><OllamaKeyCard /></SettingsCard>
            <h2 className="settings-subhead subhead settings-group-head">Devices</h2>
            <SettingsCard id="devices"><DevicesCard /></SettingsCard>
            <SettingsCard id="extension-devices"><ExtensionDevicesCard /></SettingsCard>
            {shown('phone-app') && <SettingsCard id="phone-app"><PhoneAppCard /></SettingsCard>}
          </>
        ))}
        {settings && prefProps && panel('advanced', (
          <>
            {shown('advanced') && (
              <SettingsCard id="advanced">
                <AdvancedCard {...prefProps} openSignal={advancedSignal} uploadsSignal={uploadsSignal} />
              </SettingsCard>
            )}
            {shown('web-search') && <SettingsCard id="web-search"><WebSearchSection /></SettingsCard>}
            {shown('keys-file') && <SettingsCard id="keys-file"><KeysFileCard /></SettingsCard>}
            <SettingsCard id="developer-mode"><DeveloperModeCard /></SettingsCard>
          </>
        ))}
      </VisibleCardsProvider>
      </FoldSignalsProvider>
      </CardAttentionProvider>
      </CardChangesProvider>
      </SidePane>
    </PageShell>
  )
}

/** One card holding the four ways to tune how speech becomes lines, each still its own fold. */
function TranscriptionTuning({ shown, prefProps }: { shown: (id: string) => boolean; prefProps: ComponentProps<typeof TimingSettingsCard> }) {
  const summary = TUNING_PARTS.filter((p) => shown(p.id)).map((p) => p.name).join(' · ')
  return (
    <SettingsCard id="transcription-tuning" summary={summary}>
      <Card title="Transcription tuning" aria-label="Transcription tuning">
        <p className="muted">How speech becomes lines.</p>
        {shown('timing-splitting') && <SettingsCard id="timing-splitting"><TimingSettingsCard {...prefProps} /></SettingsCard>}
        {shown('blocked-phrases') && <SettingsCard id="blocked-phrases"><BlockedPhrasesCard {...prefProps} /></SettingsCard>}
        {shown('speaker-detection') && <SettingsCard id="speaker-detection"><SpeakerDetectionCard {...prefProps} /></SettingsCard>}
        {shown('transcription-experiments') && <SettingsCard id="transcription-experiments"><TranscriptionExperimentsCard /></SettingsCard>}
      </Card>
    </SettingsCard>
  )
}

function GpuNote({ need }: { need: Need }) {
  useCardAttention('performance', 1)
  return <NeedsInstall need={need} onInstalled={() => void refreshReadiness()} />
}

/** Saves the scrubbed logs zip (app log, recent jobs, system info) for the person to send to the owner. */
function SendLogsButton({ onError }: { onError: (e: unknown) => void }) {
  const [busy, setBusy] = useState(false)
  const save = async () => {
    setBusy(true)
    onError(null)
    try {
      const { blob, filename } = await getSupportBundle()
      downloadBlob(blob, filename)
    } catch (e) {
      onError(e)
    } finally {
      setBusy(false)
    }
  }
  return (
    <button type="button" className={buttonClass('ghost', 'sm')} disabled={busy} aria-busy={busy}
      title="Saves a .zip of recent logs, jobs and system info, with keys, emails and folder names removed"
      onClick={() => void save()}>
      {busy ? 'Saving logs…' : 'Send logs'}
    </button>
  )
}
