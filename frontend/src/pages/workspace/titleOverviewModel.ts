/** The words of an audio or video title page's header and Overview: its heading, meta line, status chip and the Made, Cost, Versions and Episodes rows. */
import { shortDate } from '../../components/appVersionText'
import { engineLabel, sentenceCase } from '../../labels'
import type { TitleOverview } from '../../types/workspace'
import type { VersionItem } from '../../types/review'
import { languagesText } from './titleKind'
import { usdSmall } from './researchForm'

/** "Ep 3 · The Lantern" for a numbered episode, else the title alone. */
export const titleHeading = (title: string, episode: number | null | undefined): string =>
  episode != null ? `Ep ${episode} · ${title}` : title

/** "47 min", "1 h 05 min"; null for a title without timed lines. */
export function lengthText(seconds: number): string | null {
  if (!(seconds > 0)) return null
  const minutes = Math.max(1, Math.round(seconds / 60))
  if (minutes < 60) return `${minutes} min`
  return `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, '0')} min`
}

export interface MetaInput {
  episode: number | null | undefined
  sourceLanguage: string | null | undefined
  /** Null until the Overview facts arrive; the line then shows what the title itself says. */
  facts: Pick<TitleOverview, 'length_seconds' | 'owner_name' | 'private'> | null
}

/**
 * "Episode 3 · 47 min · Chinese to English · Alex's · Shared". The sharing word shows only beside an owner's name or for a
 * private title: a title made at the PC with nobody to share it with would only read "Shared" to its one viewer.
 */
export function metaLine({ episode, sourceLanguage, facts }: MetaInput): string {
  const owner = facts?.owner_name ?? null
  const sharing = facts?.private ? 'Private' : owner ? 'Shared' : null
  return [
    episode != null ? `Episode ${episode}` : null,
    facts ? lengthText(facts.length_seconds) : null,
    languagesText(sourceLanguage),
    owner ? `${owner}'s` : null,
    sharing,
  ].filter(Boolean).join(' · ')
}

/** The one status chip: the lines the check queue lists, once every line has English; null otherwise. */
export function statusChip(riskCount: number | null | undefined, englishDone: boolean): string | null {
  if (!englishDone || !riskCount || riskCount <= 0) return null
  return riskCount === 1 ? '1 line worth a look' : `${riskCount} lines worth a look`
}

/** "$0.28 so far (translation $0.24, checks $0.04)"; the parts that are zero are left out. */
export function costText(cost: TitleOverview['cost']): string {
  if (!(cost.total_usd > 0)) return 'Nothing spent so far'
  const parts = [
    cost.translation_usd > 0 ? `translation ${usdSmall(cost.translation_usd)}` : null,
    cost.checks_usd > 0 ? `checks ${usdSmall(cost.checks_usd)}` : null,
  ].filter(Boolean)
  return `${usdSmall(cost.total_usd)} so far${parts.length ? ` (${parts.join(', ')})` : ''}`
}

const dayOf = (iso: string | null | undefined) => shortDate((iso ?? '').slice(0, 10))

// The transcription backends are all Whisper builds but for the hosted readers, which keep their own names.
const speechName = (engine: string) => (/whisper/i.test(engine) ? 'Whisper' : sentenceCase(engine))

const withModel = (name: string, model: string | null | undefined) =>
  model && model.toLowerCase() !== name.toLowerCase() ? `${name} (${model})` : name

/** "22 Dec 2026 · speech (Whisper large-v3) · Claude (claude-sonnet)"; null when nothing is known about how it was made. */
export function madeText(made: TitleOverview['made']): string | null {
  const speech = made.speech_engine
    ? `speech (${[speechName(made.speech_engine), made.speech_model].filter(Boolean).join(' ')})`
    : null
  const translation = made.translation_engine ? withModel(engineLabel(made.translation_engine), made.translation_model) : null
  if (!speech && !translation) return null
  return [dayOf(made.made_at), speech, translation].filter(Boolean).join(' · ')
}

/** "Claude 22 Dec 2026 (current) · DeepSeek 20 Dec 2026", newest first as the server lists them. */
export function versionsText(versions: readonly VersionItem[]): string {
  return versions
    .map((v) => {
      const name = v.label || engineLabel(v.engine) || `Version ${v.id}`
      const day = dayOf(v.created_at)
      return `${name}${day ? ` ${day}` : ''}${v.is_active ? ' (current)' : ''}`
    })
    .join(' · ')
}

export interface StripInput {
  id: number
  title: string
  episode: number | null
  translated: boolean
  /** A job working on it: its percent, or null when the job gives none. Undefined when nothing runs. */
  making?: number | null
}

export interface StripItem {
  id: number
  name: string
  state: string
}

/** The Episodes row: "Ep 2 ✓", "Ep 4 making 62%"; a title without a number goes by its name. */
export function stripItems(rows: readonly StripInput[]): StripItem[] {
  return rows.map((r) => ({
    id: r.id,
    name: r.episode != null ? `Ep ${r.episode}` : r.title,
    state: r.making !== undefined ? (r.making === null ? 'making' : `making ${r.making}%`) : r.translated ? '✓' : '',
  }))
}

/** A long series opens on a short window around the open title, so the list is not a wall; a short one shows whole. */
export const EPISODE_WINDOW = 6
/** Hiding one or two rows costs a click for nothing, so the window applies only when at least this many would go. */
export const EPISODE_MIN_HIDDEN = 3

export function episodeWindow<T extends { id: number }>(items: readonly T[], openId: number, size = EPISODE_WINDOW): { shown: T[]; hidden: number } {
  if (items.length - size < EPISODE_MIN_HIDDEN) return { shown: [...items], hidden: 0 }
  const at = Math.max(0, items.findIndex((i) => i.id === openId))
  const start = Math.min(Math.max(0, at - 1), items.length - size)
  return { shown: items.slice(start, start + size), hidden: items.length - size }
}
