/*
 * What the Ctrl+K palette lists and how typing filters it. Pages come from the
 * same registry as the menu (`visibleNavItemsFor`), so a page the person hid or
 * may not open is never offered; the open title's stages come from the stage
 * list the workspace already has. Pure, so the matching is testable without a DOM.
 */
import { inPhoneShell } from '../phoneShell'
import type { DramaSummary } from '../api/types'
import type { ReviewLine } from '../types/review'
import { dramaName } from '../components/libraryView'
import { canReadSettings, canUpdateApp } from '../hooks/useSession'
import { PC_ONLY_CARDS, SETTINGS_INDEX, SETTINGS_TABS } from '../pages/settings/settingsIndex'
import { showOllamaKey } from '../pages/settings/ollamaKeyModel'
import { myLimits } from '../pages/settings/limitsModel'
import { routeHref, type Route } from '../router'
import { STAGE_IDS, STAGE_LABELS } from '../pages/workspace/stages'
import type { GuideHit } from '../help/guideParse'
import { navId, visibleNavItemsFor, type NavContext } from './navItems'

export interface PaletteEntry {
  id: string
  label: string
  /** Names the group in the row, since the list is one ranked list. */
  hint: string
  href: string
  /** Extra words that find the entry without showing. */
  keywords: string
}

// Words people type for a page whose label does not contain them.
const PAGE_KEYWORDS: Record<string, string> = {
  library: 'titles dramas novels comics',
  settings: 'engines keys notifications sharing devices backup disk save folder cbz',
  'library-tools': 'saved manga cbz comics chapters series presets',
  admin: 'admin users accounts sign in activity audit sharing private shared owner who can see',
  diagnostics: 'health logs disk usage',
  jobs: 'queue progress running',
  translate: 'translate text',
  'make-subtitles': 'find & add search discover transcribe srt whisper audio video file link new title quick translate',
  sources: 'online browse tracked series tracking following recently read history find search sites sources comics novels websites manage sites pace sign in',
  updates: 'new chapters live channels scheduled streams whats new check now followed',
  history: 'reading read opened resume recent',
  discover: 'find titles online discover sources download novel chapters comics sites',
  live: 'stream youtube captions',
  benchmark: 'compare models arena golden',
}

const TITLE_RESULT_LIMIT = 8
const LINE_RESULT_LIMIT = 5
const LINE_LABEL_LENGTH = 80
const GUIDE_RESULT_LIMIT = 6
// Two characters is the shortest word worth a search over every line of a title.
export const MIN_LINE_QUERY = 2

// A member (or anyone whose settings cannot be read) sees only the account tab's cards, plus Update Baihe
// (filtered below to system.update), as on the page.
const MEMBER_CARDS: ReadonlySet<string> = new Set([
  ...SETTINGS_TABS.find((t) => t.id === 'account')!.cards.map((c) => c.id),
  'updates',
])

/** One entry per settings index line, for the cards the Settings page would show this person. */
export function settingsEntries(ctx: NavContext): PaletteEntry[] {
  const reads = canReadSettings(ctx.session)
  const ownKey = showOllamaKey(ctx.session)
  const away = ctx.pcMode !== 'local'
  return SETTINGS_INDEX.filter(
    (s) =>
      (reads || MEMBER_CARDS.has(s.cardId)) &&
      (ownKey || s.cardId !== 'ollama-key') &&
      (s.cardId !== 'limits' || myLimits(ctx.session) !== null) &&
      (inPhoneShell() || s.cardId !== 'phone-app') &&
      (s.cardId !== 'updates' || canUpdateApp(ctx.session)) &&
      !(away && PC_ONLY_CARDS.has(s.cardId)),
  ).map((s, i) => ({
    id: `settings-${s.cardId}-${i}`,
    label: s.label,
    hint: 'Settings',
    href: routeHref({ name: 'settings', card: s.cardId }),
    keywords: s.keywords,
  }))
}

/**
 * Title hits from the library list call, which is already scoped to what this person may see. That
 * call also matches summaries, so entries keep only titles whose name (either language) holds the
 * words typed; the names ride along as keywords because a Chinese query matches a title shown in English.
 */
export function titleEntries(items: readonly DramaSummary[], query: string): PaletteEntry[] {
  const tokens = fold(query).split(/\s+/).filter(Boolean)
  return items
    .filter((d) => {
      const names = fold(`${d.title_zh ?? ''} ${d.title_en ?? ''}`)
      return tokens.every((t) => names.includes(t))
    })
    .slice(0, TITLE_RESULT_LIMIT)
    .map((d) => ({
      id: `title-${d.id}`,
      label: dramaName(d),
      hint: 'Title',
      href: routeHref({ name: 'drama', id: d.id, stage: null }),
      keywords: `${d.title_zh ?? ''} ${d.title_en ?? ''}`,
    }))
}

/** The title a line search applies to: the open title's workspace, reader or comic page. */
export function lineSearchTitle(route: Route): number | null {
  return route.name === 'drama' || route.name === 'read' || route.name === 'comic' ? route.id : null
}

/**
 * Line hits for the open title. Each opens Review searched for the typed words (Review has no
 * line-jump URL), so the row shows the line and Review shows it among the others that match.
 */
export function lineEntries(lines: readonly ReviewLine[], dramaId: number, query: string): PaletteEntry[] {
  const term = query.trim()
  return lines.slice(0, LINE_RESULT_LIMIT).map((l) => {
    const text = (l.en || l.zh).replace(/\s+/g, ' ').trim()
    return {
      id: `line-${l.id}`,
      label: text.length > LINE_LABEL_LENGTH ? `${text.slice(0, LINE_LABEL_LENGTH)}…` : text,
      hint: 'Line',
      href: routeHref({ name: 'drama', id: dramaId, stage: 'review', find: term }),
      // The search already matched this line; the query rides along so the row survives the palette's own filter.
      keywords: `${l.en} ${l.zh} ${term}`,
    }
  })
}

/**
 * Guide hits for the typed words (the guide search already chose and ranked them, and dropped what this
 * person is not shown). They are listed after every page, setting, title and line, so a question still
 * finds the screen itself first. On a title's page the link remembers the title, for sections about its stages.
 */
export function guideEntries(hits: readonly GuideHit[], route: Route): PaletteEntry[] {
  const title = route.name === 'drama' ? route.id : undefined
  return hits.slice(0, GUIDE_RESULT_LIMIT).map((h) => ({
    id: `guide-${h.id}`,
    label: h.label,
    hint: 'Guide',
    href: routeHref({ name: 'help', s: h.id, title }),
    keywords: h.within ?? '',
  }))
}

/** The one row offered when nothing matches, so the words typed are not a dead end. */
export function guideSearchEntry(query: string): PaletteEntry {
  const term = query.trim()
  return { id: 'guide-search', label: `Search the guide for “${term}”`, hint: 'Guide', href: routeHref({ name: 'help', q: term }), keywords: '' }
}

export function paletteEntries(ctx: NavContext, route: Route): PaletteEntry[] {
  const stages: PaletteEntry[] =
    route.name === 'drama'
      ? STAGE_IDS.map((stage) => ({
          id: `stage-${stage}`,
          label: `Go to ${STAGE_LABELS[stage]}`,
          hint: 'This title',
          href: routeHref({ name: 'drama', id: route.id, stage }),
          keywords: STAGE_LABELS[stage],
        }))
      : []
  const pages = visibleNavItemsFor(ctx).map((i) => ({
    id: `page-${navId(i)}`,
    label: i.label,
    hint: 'Page',
    href: routeHref(i.target),
    keywords: PAGE_KEYWORDS[navId(i)] ?? '',
  }))
  // Not in the menu registry (it lives in the You menu and the phone drawer), so it is listed here.
  const help = { id: 'page-help', label: 'Help', hint: 'Page', href: routeHref({ name: 'help' }), keywords: 'guide manual how to' }
  return [...stages, ...pages, help, ...settingsEntries(ctx)]
}

// NFKC folds full-width Latin and compatibility forms so "ＪＯＢＳ" finds Jobs; CJK text is kept as written.
const fold = (s: string): string => s.normalize('NFKC').toLowerCase()

/** Lower is better: label prefix, then a word start in the label, then anywhere in the label, then keywords only. Null when the token is absent. */
function tokenScore(entry: { label: string; keywords: string }, token: string): number | null {
  const label = fold(entry.label)
  if (label.startsWith(token)) return 0
  const at = label.indexOf(token)
  if (at > 0 && /[\s\p{P}]/u.test(label[at - 1])) return 1
  if (at >= 0) return 2
  return fold(entry.keywords).includes(token) ? 3 : null
}

/** Every space-separated token must match; CJK has no word boundary, so a token is a plain substring. Ties keep registry order. */
export function filterEntries(entries: PaletteEntry[], query: string): PaletteEntry[] {
  const tokens = fold(query).split(/\s+/).filter(Boolean)
  if (tokens.length === 0) return entries
  const scored: { entry: PaletteEntry; score: number; at: number }[] = []
  entries.forEach((entry, at) => {
    let score = 0
    for (const t of tokens) {
      const s = tokenScore(entry, t)
      if (s === null) return
      score += s
    }
    scored.push({ entry, score, at })
  })
  return scored.sort((a, b) => a.score - b.score || a.at - b.at).map((s) => s.entry)
}

interface KeyLike {
  key: string
  ctrlKey: boolean
  metaKey: boolean
  altKey: boolean
  shiftKey: boolean
  isComposing?: boolean
}

/** Ctrl+K or Cmd+K. `useShortcut` ignores Ctrl and Meta combos on purpose, so the palette listens for itself; never while an IME composes. */
export function isPaletteShortcut(e: KeyLike): boolean {
  return (e.ctrlKey || e.metaKey) && !e.altKey && !e.shiftKey && !e.isComposing && e.key.toLowerCase() === 'k'
}

/** The palette's name and placeholder. A page's own box keeps wording about that page. */
export const PALETTE_LABEL = 'Search pages, settings, titles and help'
export const PALETTE_OPEN_EVENT = 'baihe:open-palette'

// Library, Add and its tabs, Browse, History, Jobs, Settings and Help have a search box of their own, which "/" goes to.
const OWN_SEARCH_ROUTES: ReadonlySet<Route['name']> = new Set([
  'library', 'make-subtitles', 'discover', 'sources', 'history', 'jobs', 'settings', 'help',
])

export function pageHasOwnSearch(route: Route): boolean {
  return OWN_SEARCH_ROUTES.has(route.name)
}

type GlobalShortcut = 'search' | 'palette' | 'sheet'

/** What a key does on this page, or null. Pure, so the mapping is testable without a DOM. */
export function globalShortcut(combo: string, route: Route): GlobalShortcut | null {
  // Review (or a bare title URL, which opens the current stage and may land there) answers "?" and "/" itself.
  if (route.name === 'drama' && (route.stage === null || route.stage === 'review')) return null
  if (combo === '?') return 'sheet'
  if (combo === '/') return pageHasOwnSearch(route) ? 'search' : 'palette'
  return null
}
