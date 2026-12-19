/*
 * Which screen a guide section or topic is about, and whether this person may open it on this device.
 * The map is kept by hand and keyed by guide id (a test fails when a heading it names is renamed); the
 * rules are stricter than the menu's, because a Help button must never lead to a screen that refuses.
 */
import { featureOn, type FeatureName } from '../api/features'
import { menuUser } from '../hooks/useSession'
import { NAV_ITEMS, isNavLocked, navId, type NavContext } from '../nav/navItems'
import { holds } from '../pages/diagnostics/adminUsers'
import { myLimits } from '../pages/settings/limitsModel'
import { showOllamaKey } from '../pages/settings/ollamaKeyModel'
import { FEATURE_CARDS, PC_ONLY_CARDS, SETTINGS_INDEX, SETTINGS_TABS } from '../pages/settings/settingsIndex'
import { STAGE_LABELS, type StageId } from '../pages/workspace/stages'
import type { TranslateTab } from '../pages/workspace/translateTabs'
import { inPhoneShell } from '../phoneShell'
import { routeHref, type Route } from '../router'
import { ancestors, type GuideIndex } from './guideParse'
import { GUIDE_TAGS, type GuideTag } from './guideTags'

export type HelpTarget =
  /** A page of the menu, by its `navId`. */
  | { nav: string }
  /** A Settings card, by its id in the settings index. */
  | { settings: string }
  /** A place inside a page; the menu item that owns the route decides who may open it, plus what is given here. */
  | { page: Route; label: string; requires?: string; pcOnly?: boolean }
  /** A stage of a title, which needs a title to be open. */
  | { stage: StageId; tab?: TranslateTab }

export interface HelpMapEntry extends GuideTag {
  open?: HelpTarget
}

// The tags name features by the server's words; this fails to compile if the app's names drift from them.
const TAGGED: Record<string, { pcOnly?: boolean; feature?: FeatureName }> = GUIDE_TAGS

const diag = (card: Extract<Route, { name: 'diagnostics' }>['card'], label: string): HelpTarget =>
  ({ page: { name: 'diagnostics', card }, label, requires: 'admin.diagnostics', pcOnly: true })

const SCREENS: Record<string, HelpTarget> = {
  'guide/start-here/add-a-key-or-choose-a-hosted-engine': { settings: 'engine-routing' },
  'guide/start-here/add-a-title': { nav: 'make-subtitles' },
  'guide/start-here/transcribe': { stage: 'source' },
  'guide/start-here/translate': { stage: 'translate' },
  'guide/start-here/export': { stage: 'export' },
  'guide/a-look-at-the-screens/library': { nav: 'library' },
  'guide/a-look-at-the-screens/find-add': { nav: 'make-subtitles' },
  'guide/a-look-at-the-screens/review': { stage: 'review' },
  'guide/a-look-at-the-screens/jobs': { nav: 'jobs' },
  'guide/what-the-app-is/access': { nav: 'admin' },
  'guide/what-the-app-is/phone-alerts-android-app': { settings: 'phone-app' },

  'library/library': { nav: 'library' },
  'library/library/series': { page: { name: 'series-list' }, label: 'Series' },
  'library/library/library-tools': { nav: 'library-tools' },
  'library/library/backup-and-restore': { page: { name: 'library-tools', tab: 'backup' }, label: 'Backups', pcOnly: true },
  'library/discover-and-titles': { page: { name: 'discover' }, label: 'Discover' },
  'library/browser-extension': { settings: 'extension' },
  'library/the-sources-page': { nav: 'sources' },
  'library/the-sources-page/following': { page: { name: 'following' }, label: 'Following' },
  'library/the-sources-page/updates': { page: { name: 'updates' }, label: 'Updates' },
  'library/the-sources-page/saved-manga': { page: { name: 'manga' }, label: 'Saved manga' },

  'operations/one-click-translate': { nav: 'make-subtitles' },
  'operations/the-job-queue': { nav: 'jobs' },
  'operations/reliability/alerts': { settings: 'notifications' },
  'operations/sharing-the-pc-with-other-programs-keep-free-memory': { settings: 'performance' },
  'operations/the-export-stage': { stage: 'export' },
  'operations/tidy-cue-timing-and-the-reading-speed-check': { stage: 'export' },
  'operations/diagnostics-check-my-setup': { nav: 'diagnostics' },
  'operations/diagnostics-check-my-setup/packages-and-installs': diag('packages', 'Packages'),
  'operations/diagnostics-check-my-setup/cloud-models': diag('model-status', 'Cloud models'),
  'operations/diagnostics-check-my-setup/resources-and-ports': diag('ports', 'Ports'),
  'operations/costs': { settings: 'spending' },
  'operations/benchmark-lab': { nav: 'benchmark' },


  'subtitles/translation-engines': { settings: 'engine-routing' },
  'subtitles/translation-guide-style-terms-and-notes': { stage: 'translate' },
  'subtitles/translation-guide-style-terms-and-notes/the-glossary-panel-has-seven-tabs': { stage: 'translate', tab: 'glossary' },
  'subtitles/translation-guide-style-terms-and-notes/language-packs': { settings: 'language-packs' },
  'subtitles/review-queue': { stage: 'review' },
  'subtitles/transcription-accuracy': { stage: 'source' },
  'subtitles/transcription-accuracy/timing-and-splitting': { settings: 'timing-splitting' },
  'subtitles/transcription-accuracy/blocked-phrases': { settings: 'blocked-phrases' },
  'subtitles/speaker-diarization/speaker-detection-model': { settings: 'speaker-detection' },
  'subtitles/live-experimental': { nav: 'live' },
  'subtitles/narration-voices-voice-cloning': { page: { name: 'library-tools', tab: 'voices' }, label: 'Voices' },
}

/** Every guide id that has a screen, a tag or both. */
export const HELP_MAP: Record<string, HelpMapEntry> = Object.fromEntries(
  [...new Set([...Object.keys(TAGGED), ...Object.keys(SCREENS)])].map((id) => [id, { ...TAGGED[id], ...(SCREENS[id] ? { open: SCREENS[id] } : {}) }]),
)

/** The route a target leads to; a stage is given a placeholder title, for checks that need no real one. */
export function targetRoute(target: HelpTarget, titleId = 1): Route {
  if ('nav' in target) return NAV_ITEMS.find((i) => navId(i) === target.nav)!.target
  if ('settings' in target) return { name: 'settings', card: target.settings }
  if ('page' in target) return target.page
  return { name: 'drama', id: titleId, stage: target.stage, ...(target.tab ? { tab: target.tab } : {}) }
}

export type HelpAction =
  | { kind: 'open'; href: string; label: string; hiddenFromMenu: boolean }
  /** Why there is no button: said in place of one. */
  | { kind: 'note'; text: string }

export const ONLY_AT_PC = 'Only at the PC'
export const ASK_OWNER = 'Ask the owner'
export const OPEN_TITLE_FIRST = 'Open a title first'
export const ADVANCED_VIEW_ONLY = 'Shown in the Advanced view'
export const NEEDS_DEVELOPER_MODE = 'Needs Developer Mode'

const ACCOUNT_CARDS: ReadonlySet<string> = new Set(SETTINGS_TABS.find((t) => t.id === 'account')!.cards.map((c) => c.id))

/** The menu item whose page holds this route: itself, or the item whose rail row lights up for it. */
function owningNavItem(route: Route) {
  return NAV_ITEMS.find((i) => navId(i) === route.name) ?? NAV_ITEMS.find((i) => i.rail?.active.includes(route.name))
}

// An admin who is away loses rights the PC would give them, so "ask the owner" would be the wrong advice.
function refusal(ctx: NavContext): HelpAction {
  return { kind: 'note', text: ctx.pcMode !== 'local' && menuUser(ctx.session)?.is_admin ? ONLY_AT_PC : ASK_OWNER }
}

// Mirrors what the Settings page shows, but with `holds` (false until /me answers) where the page is optimistic.
function settingsCardBlock(card: string, ctx: NavContext): HelpAction | 'gone' | null {
  const feature = FEATURE_CARDS[card]
  if (feature && !featureOn(feature, ctx.features)) return 'gone'
  if (card === 'phone-app' && !inPhoneShell()) return 'gone'
  if (card === 'ollama-key' && !showOllamaKey(ctx.session)) return 'gone'
  if (card === 'limits' && myLimits(ctx.session) === null) return 'gone'
  if (PC_ONLY_CARDS.has(card) && ctx.pcMode !== 'local') return { kind: 'note', text: ONLY_AT_PC }
  if (card === 'updates' ? !holds(ctx.session, 'system.update') : !ACCOUNT_CARDS.has(card) && !holds(ctx.session, 'admin.settings')) return refusal(ctx)
  if (card === 'transcription-experiments' && !ctx.developerMode) return { kind: 'note', text: NEEDS_DEVELOPER_MODE }
  return null
}

/**
 * The button for a guide id, a line to show in its place, or null when there is nothing to offer (no
 * screen mapped, the feature is off, or the session is not known yet). `titleId` is the title that was
 * open when Help was asked, for the sections about a title's stages.
 */
export function helpAction(id: string, ctx: NavContext, titleId: number | null): HelpAction | null {
  const target = HELP_MAP[id]?.open
  if (!target || ctx.session.status === 'loading') return null
  if ('stage' in target) {
    if (!holds(ctx.session, 'library.read')) return refusal(ctx)
    if (titleId === null) return { kind: 'note', text: OPEN_TITLE_FIRST }
    return { kind: 'open', href: routeHref(targetRoute(target, titleId)), label: `${STAGE_LABELS[target.stage]} in your title`, hiddenFromMenu: false }
  }
  const route = targetRoute(target)
  const owner = owningNavItem(route)
  if (!owner) return null
  if (owner.feature && !featureOn(owner.feature, ctx.features)) return null
  if (owner.requires && !holds(ctx.session, owner.requires)) return refusal(ctx)
  if (owner.pcOnly && ctx.pcMode !== 'local') return { kind: 'note', text: ONLY_AT_PC }
  if (owner.developerMode && !ctx.developerMode) return { kind: 'note', text: NEEDS_DEVELOPER_MODE }
  if (owner.advanced && ctx.simple) return { kind: 'note', text: ADVANCED_VIEW_ONLY }
  let label = owner.label
  if ('settings' in target) {
    const block = settingsCardBlock(target.settings, ctx)
    if (block === 'gone') return null
    if (block) return block
    label = `Settings: ${SETTINGS_INDEX.find((s) => s.cardId === target.settings)!.label}`
  } else if ('page' in target) {
    if (target.requires && !holds(ctx.session, target.requires)) return refusal(ctx)
    if (target.pcOnly && ctx.pcMode !== 'local') return { kind: 'note', text: ONLY_AT_PC }
    label = target.label
  }
  const hiddenFromMenu = !isNavLocked(owner) && (ctx.hidden ?? []).includes(navId(owner))
  return { kind: 'open', href: routeHref(route), label, hiddenFromMenu }
}

/** Is this guide id (a section or a topic) left out for this person: about the PC while away, or about a switched-off feature. */
export function helpHidden(index: GuideIndex, id: string, ctx: NavContext): boolean {
  const found = index.byId.get(id)
  if (!found) return true
  const ids = [id, found.section.id, ...ancestors(index, found.section).map((s) => s.id)]
  return ids.some((each) => {
    const entry = HELP_MAP[each]
    return !!entry && ((entry.pcOnly && ctx.pcMode !== 'local') || (!!entry.feature && !featureOn(entry.feature, ctx.features)))
  })
}
