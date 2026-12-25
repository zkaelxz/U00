// What the Add box says about a pasted link or a chosen file, and the in-memory hand-off that carries
// a choice from the Library's box to the Add page (a run) or from the Add page to the Library (New title).
// Pure of React. Every sentence is built only from facts the app already has before a run.
import type { MediaLinkProbe } from '../../api/linkDetails'
import type { PcMode } from '../../api/pcOnly'
import { engineLabel, languageLabel } from '../../labels'
import { AUDIO_EXTENSIONS, isVideoFile } from '../workspace/sourceForm'
import { formatBytes } from '../workspace/exportForm'

/** What "Make English subtitles" on a file hands to the run: the file and the run's choices. */
export interface FileRunRequest {
  file: File
  engine: string
  language: string
  title: string
  variant: string
}

/** What "Add only" or "Add a title by hand" hands to the New title sheet. */
export type NewTitleStart = { link: string } | { fileName: string } | null

/** A pasted link: anything that parses as an http(s) address with a host. */
export function linkFrom(text: string): string | null {
  const t = text.trim()
  if (!/^https?:\/\//i.test(t)) return null
  try {
    const u = new URL(t)
    return u.hostname ? t : null
  } catch {
    return null
  }
}

/** How long typed text must stay still before it counts as a given link. */
export const SETTLE_MS = 700

/**
 * Takes a link only once the person has finished giving it: at once for a paste or Enter, and for typed
 * text after the field has been still for `delay`. Each take of a link mounts the plan that probes it on
 * the PC's connection, so half-typed addresses ("https://w", "https://ww", ...) must never be taken.
 * `onTake(null)` means nothing is given (while typing, or after a clear).
 */
export function linkTaker(onTake: (link: string | null) => void, delay = SETTLE_MS) {
  let pending: ReturnType<typeof setTimeout> | null = null
  const cancel = () => {
    if (pending !== null) clearTimeout(pending)
    pending = null
  }
  return {
    typed(text: string) {
      cancel()
      onTake(null)
      const link = linkFrom(text)
      if (link) pending = setTimeout(() => { pending = null; onTake(link) }, delay)
    },
    now(text: string) {
      cancel()
      onTake(linkFrom(text))
    },
    clear() {
      cancel()
      onTake(null)
    },
    cancel,
  }
}

const hostOf = (link: string): string => {
  try {
    return new URL(link).hostname.replace(/^www\./, '')
  } catch {
    return ''
  }
}

export function fileKind(name: string): string {
  if (isVideoFile(name)) return 'a video file'
  return AUDIO_EXTENSIONS.some((e) => name.toLowerCase().endsWith(e)) ? 'an audio file' : 'a file'
}

/** "Found:" for a file: its kind from the extension, its name and its size. */
export function foundForFile(file: { name: string; size: number }): string {
  return `${fileKind(file.name)}, “${file.name}”, ${formatBytes(file.size)}.`
}

export type LinkProbeState =
  | { state: 'off' } // not read: the account lacks Import from a link
  | { state: 'reading' }
  | { state: 'failed' }
  | { state: 'read'; probe: MediaLinkProbe }

/** "Found:" for a link: the free link probe's answer, or only the address's host when it can't run. */
export function foundForLink(link: string, p: LinkProbeState): string {
  const host = hostOf(link)
  const where = host ? ` on ${host}` : ''
  const plain = host ? `a link to ${host}` : 'a link'
  if (p.state === 'off') return `${plain}.`
  if (p.state === 'reading') return `${plain}. Reading it…`
  if (p.state === 'failed') return `${plain}. Baihe could not read it.`
  const { probe } = p
  const title = probe.title ? `: “${probe.title}”` : ''
  if (probe.kind === 'source') return `a Sources page${where}${title}.`
  if (probe.kind === 'page') return `a page${where}. ${probe.note}`.trim()
  const parts = [
    `${probe.is_live ? 'a live video' : 'a video'} on ${probe.platform || host || 'the web'}${title}`,
    probe.channel && `from ${probe.channel}`,
    probe.release_date,
  ].filter(Boolean)
  return `${parts.join(', ')}.`
}

/** Subtitles come from video, so a Sources page (a novel or a comic) only adds a title. Without the
 *  rights to start it (`allowed`) the link download can't run. */
export const linkCanRun = (allowed: boolean, p: LinkProbeState): boolean =>
  allowed && !(p.state === 'read' && p.probe.kind === 'source')

/** "1 h 5 min", "42 min" or "under a minute". */
export function lengthText(seconds: number): string {
  const minutes = Math.round(seconds / 60)
  if (minutes < 1) return 'under a minute'
  if (minutes < 60) return `${minutes} min`
  const m = minutes % 60
  return m ? `${Math.floor(minutes / 60)} h ${m} min` : `${Math.floor(minutes / 60)} h`
}

const PREVIEW_LABELS = ['Source language', 'Speech recognizer', 'Engine and model', 'Cost'] as const

/** The Add box's own choices for a link run; the rest of the run's settings come from the profile. */
export type LinkLanguage = 'zh' | 'ja' | 'ko'
export type LinkKind = 'video' | 'drama' | 'quiet'
export interface LinkChoice { language: LinkLanguage; kind: LinkKind }
export const LINK_LANGUAGES: [LinkLanguage, string][] = [['zh', 'Chinese'], ['ja', 'Japanese'], ['ko', 'Korean']]
export const LINK_KINDS: [LinkKind, string][] = [['drama', 'Drama'], ['video', 'Video or stream'], ['quiet', 'Quiet or ASMR']]

/** The language the profile already uses, as the chip's starting choice; Chinese when it leaves one unset. */
export function startingLanguage(summary: ReadonlyArray<{ label: string; value: string }>): LinkLanguage {
  const value = summary.find((r) => r.label === 'Source language')?.value
  return LINK_LANGUAGES.find(([, name]) => name === value)?.[0] ?? 'zh'
}

/** What a run will use before Start: the video's length from the link, then the profile's language,
 *  recognizer, translation engine and cost, as plain label/value rows. A language the profile leaves
 *  unset is worked out from the speech when the run starts, which is not a detection made here. */
export function previewRows(
  probe: LinkProbeState, summary: ReadonlyArray<{ label: string; value: string }>, choice?: LinkChoice,
): Array<{ label: string; value: string }> {
  const rows: Array<{ label: string; value: string }> = []
  if (probe.state === 'read' && probe.probe.kind === 'video') {
    const s = probe.probe.duration_seconds
    rows.push({ label: 'Length', value: probe.probe.is_live ? 'Live stream' : s ? lengthText(s) : 'Not given by the link' })
  }
  for (const label of PREVIEW_LABELS) {
    const row = summary.find((r) => r.label === label)
    if (!row) continue
    const chosen = label === 'Source language' && choice ? languageLabel(choice.language) : null
    rows.push({ label, value: chosen ?? (label === 'Source language' && row.value === 'Not set' ? 'Worked out from the speech' : row.value) })
  }
  // Said here because the app can't hear quiet audio by itself: this is the one setting the type turns on.
  if (choice?.kind === 'quiet') rows.push({ label: 'Difficult audio', value: 'On, for whispered or very quiet speech' })
  return rows
}

/** The line saying what "Make English subtitles" will do with a file, from the choices on screen. */
export function planForFile(o: { pc: PcMode; language: string; engine: string; priceUnknown?: boolean }): string {
  const where = o.pc === 'remote' ? 'on the main PC' : 'on this PC'
  const how = o.engine ? `, then translate it with ${engineLabel(o.engine)}` : ', then translate it'
  const price = o.priceUnknown ? ' The provider bills the translation, and no spending cap in Baihe can stop it.' : ''
  return `Transcribe it as ${languageLabel(o.language)} speech ${where}${how}.${price}`
}

/** Shown only when the profile was set to None in Settings: a fresh install has the Default one. The box links it to that card. */
export const NO_PROFILE_PLAN = 'Choose a One-click translate profile in Settings first.'
// The queue runs paid translation only under a monthly cap, so without one the run would stop at Translate.
export const NO_CAP_PLAN = 'Set a monthly spending cap in Settings > Spending first: this profile translates with a paid engine.'

export const NOT_ALLOWED_PLAN = 'Making subtitles from a link needs the Import from a link right, which an admin can give you in People and access.'

/** The same for a link, from the One-click translate profile chosen in Settings. */
export function planForLink(o: { pc: PcMode; allowed: boolean; source: boolean; loaded: boolean; profile: string | null; engine: string | null; capNeeded?: boolean }): string {
  if (!o.allowed) return NOT_ALLOWED_PLAN
  if (o.source) return 'This is a Sources page, not a video: add it as a title.'
  if (o.loaded && !o.profile) return NO_PROFILE_PLAN
  if (o.capNeeded) return NO_CAP_PLAN
  const engine = o.engine ? ` with ${engineLabel(o.engine)}` : ''
  const profile = o.profile ? ` (profile “${o.profile}”)` : ''
  const where = o.pc === 'remote' ? 'on the main PC' : 'on this PC'
  return `Download it ${where}, transcribe it, then translate it${engine}${profile}, through the Queue.`
}

type Handoff = { kind: 'new-title'; start: NewTitleStart }

// A chosen file's name and type can't go through the URL, so the choice waits here for the Library.
// Reading is separate from clearing so React's doubled first render in development reads the same value.
let pending: { handoff: Handoff; at: number } | null = null

/** Only the page being opened now may take a hand-off: going Back before it loads must not leave a New
 *  title that a much later visit opens with no press. */
export const HANDOFF_LIFE_MS = 30_000

export function handOff(h: Handoff): void {
  pending = { handoff: h, at: Date.now() }
}

export function peekHandoff<K extends Handoff['kind']>(kind: K): Extract<Handoff, { kind: K }> | null {
  if (pending && Date.now() - pending.at > HANDOFF_LIFE_MS) pending = null
  return pending?.handoff.kind === kind ? (pending.handoff as Extract<Handoff, { kind: K }>) : null
}

export function clearHandoff(h: Handoff | null): void {
  if (h && pending?.handoff === h) pending = null
}
