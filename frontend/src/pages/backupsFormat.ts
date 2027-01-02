// Pure helpers for the automatic backup UI on Library tools > Backup
// (libraryTools/AutoBackupBlock.tsx, libraryAdmin/SnapshotBlock.tsx).
import { ApiError } from '../api/client'
import { describeError, safeDetail } from '../components/errorMessages'
import type {
  AutoBackupSettings,
  AutoBackupSettingsUpdate,
  BackupFrequency,
  CopyCandidate,
  RestoreDramaDone,
  SnapshotCopy,
  SnapshotDrama,
  SnapshotInfo,
  SnapshotKind,
} from '../types/backups'
import type { LibraryRestoreCheck, LibraryRestoreDone } from '../types/libraryAdmin'
import { formatDecimalBytes } from './libraryAdmin/libraryAdmin'
import { pluralLocale } from '../labels'

export const FREQUENCY_OPTIONS: readonly [BackupFrequency, string][] = [
  ['daily', 'Daily'],
  ['weekly', 'Weekly'],
  ['monthly', 'Monthly'],
]

export const ROTATION_NOTE =
  'Standard rule: keeps up to 11 copies: the newest from each of the 7 most recent days with a backup, plus the first copy of each of 4 more weeks. Older copies this library made are deleted after each backup, except the newest with media and any that hold files the newer ones lack.'
export const SAME_DRIVE_NOTE =
  'These copies are on the same drive as your library, so one failing drive loses both. Pick a backup folder on another drive.'

export const BACKUP_PROBLEM_TEXT: Record<NonNullable<AutoBackupSettings['problem']>, string> = {
  folder: "No automatic backups are made: the backup folder can't be used. Backups says why.",
  failing: 'The last automatic backup failed, so the newest copy is older than it should be.',
  stale: 'No automatic backup of the kind you chose has succeeded for a while.',
  files_missing: "The last automatic backup lacks many of your library's files. Backups says what is missing.",
  off: 'Automatic backup is off and the newest copy is over a week old. Turn it on in Backups.',
  same_drive: 'Your automatic backups are on the same drive as your library, so if that drive fails you lose both. Choose a folder on another drive in Backups.',
}
export const DEFAULT_FOLDER_TEXT = 'Default: backups\\auto in your library'

type DateOpts = { locale?: string; timeZone?: string }

/** An ISO timestamp as local date and time ("30 Sep 2026, 14:05"), or null. */
export function formatWhen(iso: string | null | undefined, opts: DateOpts = {}): string | null {
  if (!iso) return null
  const d = new Date(iso)
  if (Number.isNaN(d.getTime())) return null
  return d.toLocaleString(opts.locale, { dateStyle: 'medium', timeStyle: 'short', timeZone: opts.timeZone })
}

export function snapshotKindLabel(kind: SnapshotKind | null | undefined): string {
  return kind === 'full' ? 'Database + media' : 'Database only'
}

/** Kind, size and drama count ("Database only · 12.3 MB · 3 dramas"). */
export function snapshotFacts(s: SnapshotInfo): string {
  const parts = [snapshotKindLabel(s.kind)]
  if (typeof s.size === 'number') parts.push(formatDecimalBytes(s.size))
  if (typeof s.drama_count === 'number') parts.push(pluralLocale(s.drama_count, 'title'))
  return parts.join(' · ')
}

export const CHOOSE_COPY_TEXT =
  "The newest copy can't be told for sure (copies from another library or from before this update, or dates that disagree), so none is picked for you. Choose the copy to restore from."

/** One line for the current snapshot, for both places that show it. */
export function describeSnapshot(s: SnapshotInfo | null, opts: DateOpts = {}): string {
  if (!s) return 'Checking for a snapshot…'
  if (!s.exists) return 'No snapshot yet.'
  if (s.readable === false) return "A snapshot file is there, but it can't be read. Back up again to replace it."
  if (s.choose_copy) return "Can't be told for sure — choose a copy when restoring."
  const when = formatWhen(s.created_at, opts)
  return `${when ? `${when} · ` : ''}${snapshotFacts(s)}`
}

const KEPT_FOR: Partial<Record<string, string>> = {
  sources: 'kept for its sources.db',
  files: 'kept for its files',
  newest: 'kept (newest)',
  update: 'made before an update, kept until the next one',
}

/**
 * One copy in the copies list: "30 Sept 2026, 08:00 · Database only · 12.3 MB · daily".
 * A copy that can't be read says so instead of its kind and size; one this
 * library doesn't manage says "not managed".
 */
export function describeCopy(c: SnapshotCopy, opts: DateOpts = {}): string {
  const when = formatWhen(c.created_at, opts) ?? c.name
  const tail = isManaged(c) ? [] : ['not managed']
  if (!c.readable) return [when, "can't be read", ...tail].join(' · ')
  const parts = [when, snapshotKindLabel(c.kind), formatDecimalBytes(c.size)]
  if (c.sources_left_out) parts.push('no sources.db')
  if (c.kept_as) parts.push(KEPT_FOR[c.kept_as] ?? c.kept_as)
  return [...parts, ...tail].join(' · ')
}

// Copies this library doesn't manage: listed, never rotated or removed by
// "delete all", restorable or deletable only when chosen by name.
export const UNMANAGED_LABEL = 'Other or older copies (not managed)'
export const UNMANAGED_NOTE =
  "Made by another library sharing this folder, before this update, or unreadable. Automatic rotation and \"delete all\" never remove them."
export const UNMANAGED_RESTORE_WARNING =
  "This copy wasn't made by this library (it may be another PC's library, or from before this update). Check its date and titles before restoring."
export const UNMANAGED_DELETE_WARNING =
  "Not managed by this library: it may be another PC's backup, and that PC won't know it is gone."

/** A copy with no `managed` field (an older server) counts as managed. */
export const isManaged = (c: Pick<SnapshotCopy, 'managed'>) => c.managed !== false

/** The copies (order kept) split into this library's and the unmanaged ones. */
export function splitCopies(copies: readonly SnapshotCopy[]): { managed: SnapshotCopy[]; unmanaged: SnapshotCopy[] } {
  return { managed: copies.filter(isManaged), unmanaged: copies.filter((c) => !isManaged(c)) }
}

/**
 * The copy the restore picker starts on: the server's default copy, or ""
 * when there is none (choose_copy), so the owner must pick one. Never a guess
 * from the list's order.
 */
export function initialRestoreCopy(s: SnapshotInfo | null, readable: readonly SnapshotCopy[]): string {
  if (!s || s.choose_copy || !s.default_copy) return ''
  return readable.some((c) => c.name === s.default_copy) ? s.default_copy : ''
}

/** The candidates of a 409 "choose_copy" answer, or null for any other error. */
export function chooseCopyCandidates(e: unknown): CopyCandidate[] | null {
  if (!(e instanceof ApiError) || e.status !== 409) return null
  const d = e.details as { reason?: unknown; candidates?: unknown } | null | undefined
  if (!d || typeof d !== 'object' || d.reason !== 'choose_copy' || !Array.isArray(d.candidates)) return null
  return d.candidates.filter(
    (c): c is CopyCandidate => !!c && typeof c === 'object' && typeof (c as CopyCandidate).name === 'string',
  )
}

/**
 * When the next automatic backup runs. The server checks once an hour while
 * Baihe is running, so a time already past reads "due now". Null when off.
 */
export function nextRunText(s: AutoBackupSettings, now: Date = new Date(), opts: DateOpts = {}): string | null {
  if (!s.enabled || !s.next_run_at) return null
  const at = new Date(s.next_run_at)
  if (Number.isNaN(at.getTime())) return null
  if (at.getTime() <= now.getTime()) return 'Next backup: due now (within the hour while Baihe is running).'
  return `Next backup: ${formatWhen(s.next_run_at, opts)}.`
}

/** Options for the "Copies to keep" setting: value 0 is the standard rule. */
export const KEEP_OPTIONS: readonly [number, string][] = [[0, 'Standard (up to 11)'], [3, 'Newest 3'], [2, 'Newest 2']]

export const OFF_TEXT = 'Automatic backup is OFF. No copy is made until you turn it on.'

/** A warning when a backup that should have run a day or more ago has not. */
export function overdueText(s: AutoBackupSettings, now: Date = new Date(), opts: DateOpts = {}): string | null {
  if (!s.enabled || !s.next_run_at || s.running) return null
  const at = new Date(s.next_run_at)
  if (Number.isNaN(at.getTime()) || now.getTime() - at.getTime() < 24 * 3600_000) return null
  return `A backup was due ${formatWhen(s.next_run_at, opts)} and has not run. Baihe must be running for it to start; "Back up now" works at any time.`
}

/** When media was last backed up, and what the newest copy with media lacks. */
export function mediaBackupLines(s: AutoBackupSettings, opts: DateOpts = {}): string[] {
  const when = formatWhen(s.last_media_run_at, opts)
  const out: string[] = []
  if (when) out.push(`Last backup with media: ${when}.`)
  else if (s.include_media) out.push('No backup with media yet.')
  if (s.include_media && s.media_note) out.push(`The newest copy with media is not complete: ${s.media_note}`)
  return out
}

/** Why the saved folder can't be used, until another one is typed; null when it is fine. */
export function folderProblemText(s: AutoBackupSettings, draft: string): string | null {
  if (!s.folder_problem || folderChange(draft, s.folder) !== null) return null
  return `No backups are made for now. ${s.folder_problem}`
}

/**
 * The folder field: the value to send when it changed, or null when it did
 * not. Surrounding spaces are dropped; empty means the default folder.
 */
export function folderChange(draft: string, saved: string): string | null {
  const next = draft.trim()
  return next === saved.trim() ? null : next
}

/** Only the fields whose value differs from the saved settings. */
export function changedSettings(saved: AutoBackupSettings, next: AutoBackupSettingsUpdate): AutoBackupSettingsUpdate {
  const out: AutoBackupSettingsUpdate = {}
  if (next.enabled !== undefined && next.enabled !== saved.enabled) out.enabled = next.enabled
  if (next.frequency !== undefined && next.frequency !== saved.frequency) out.frequency = next.frequency
  if (next.include_media !== undefined && next.include_media !== saved.include_media) out.include_media = next.include_media
  if (next.folder !== undefined && next.folder !== saved.folder) out.folder = next.folder
  if (next.keep_copies !== undefined && next.keep_copies !== saved.keep_copies) out.keep_copies = next.keep_copies
  return out
}

// Said instead of a refused-folder message that names a path (safeDetail drops those).
export const FOLDER_RULES =
  'Use the full path of an existing folder outside the library (for example D:\\Backups), or leave it empty.'

/**
 * The server's own sentence for a refused setting, unless it names a path or
 * key (then `fallback`, if given), else the plain text for the error code.
 */
export function serverSentence(e: unknown, fallback?: string): string {
  if (e instanceof ApiError && e.status !== 403 && (e.code === 'invalid_input' || e.code === 'validation_error')) {
    const detail = safeDetail(e.message)
    if (detail) return detail
    if (fallback) return fallback
  }
  return describeError(e, { pcOnly: true, serverText: true }).title
}

/** Case-insensitive title filter for the restore picker. */
export function filterSnapshotDramas(dramas: readonly SnapshotDrama[], query: string): SnapshotDrama[] {
  const q = query.trim().toLocaleLowerCase()
  if (!q) return [...dramas]
  return dramas.filter((d) => d.title.toLocaleLowerCase().includes(q) || String(d.id) === q)
}

/** Today as YYYY-MM-DD, the date the server adds to a copy's title. */
export function isoDay(now: Date = new Date()): string {
  const p = (n: number) => String(n).padStart(2, '0')
  return `${now.getFullYear()}-${p(now.getMonth() + 1)}-${p(now.getDate())}`
}

/** A chosen backup file, before it replaces the library ("Database only · 30 Sep 2026, 14:05 · 12 titles"). */
export function describeBackupFile(c: LibraryRestoreCheck, opts: DateOpts = {}): string {
  const kind = c.kind === 'one-person' ? "One person's items" : snapshotKindLabel(c.kind)
  return [kind, formatWhen(c.made_at, opts) ?? 'date unknown', pluralLocale(c.titles, 'title')].join(' · ')
}

/** This library beside that file: how many titles, and which the file lacks. */
export function describeLibraryBeside(c: LibraryRestoreCheck): string {
  const all = pluralLocale(c.library_titles, 'title')
  if (!c.titles_missing) return c.library_titles ? `${all}, all in this backup` : all
  const names = c.titles_missing_names.map((n) => `“${n}”`)
  const more = c.titles_missing - names.length
  if (more > 0) names.push(`${more.toLocaleString('en-US')} more`)
  return `${all}, ${c.titles_missing.toLocaleString('en-US')} not in this backup: ${names.join(', ')}`
}

/** What restoring the whole library changes, shown before the RESTORE confirm. */
export function libraryRestoreNotes(c: LibraryRestoreCheck): string[] {
  return [
    'Replaces the whole library with this backup. Edits made since then are lost, also in titles it holds. Back up first if unsure.',
    ...(c.kind === 'db-only' ? ['This backup has no media files: the titles it holds keep the ones they have now.',
      "The novel text it has comes back; a different current text is kept in the title's kept_media folder."] : []),
    ...(c.library_titles
      ? ['Titles and files it does not have stay in the previous library beside this one (Storage > Previous library) until you delete that.']
      : []),
    ...(c.people_missing.length
      ? [`Not added on this PC: ${c.people_missing.join(', ')}. Their notes, bookmarks and reading places will not be restored, and their titles go to the PC owner. To keep them, cancel and add each person in People and access with the same email first.`]
      : []),
    "Spending limits and this month's spending go back to what they were in the backup. Auto-run waits until you press Continue.",
    'Everyone needs to sign in again. Accounts come from the backup only when this library has none; otherwise the current accounts stay.',
  ]
}

/** The result line after a whole-library restore. */
export function describeLibraryRestore(r: LibraryRestoreDone): string {
  const parts = ['Restored.']
  if (r.media_kept) parts.push('Your media files were kept: this backup holds only the database.')
  if (r.previous_library_kept) {
    const left = [
      ...(r.titles_left_behind ? [pluralLocale(r.titles_left_behind, 'title')] : []),
      ...(r.files_left_behind ? [pluralLocale(r.files_left_behind, 'file')] : []),
    ]
    if (left.length) {
      const one = (r.titles_left_behind ?? 0) + (r.files_left_behind ?? 0) === 1
      parts.push(`${left.join(' and ')} that this backup does not have ${one ? 'is' : 'are'} in the previous library.`)
    }
    if (r.folders_left_behind?.length) {
      parts.push(`Folders this backup does not have stayed in the previous library: ${r.folders_left_behind.join(', ')}.`)
    }
    parts.push(
      'The previous library was kept in the folder ending in .pre_restore_ beside this one.' +
        ' Check the library before you delete that folder (Storage > Previous library).',
    )
  }
  if (r.source_settings_reset) {
    parts.push("This PC's source settings were damaged, so they are back to the defaults.")
  }
  const accounts = r.accounts_restored ?? 0
  if (accounts > 0) {
    parts.push(
      `This library had no accounts, so the ${pluralLocale(accounts, 'account')} in the backup` +
        ` ${accounts === 1 ? 'was' : 'were'} restored as members. Make yourself an admin again with` +
        ' python -m api grant-admin <email> at the PC, and give extra rights back on the People page.' +
        ' A followed live channel set to "Captions start automatically" for one of these accounts turns to' +
        ' "Notify me" at its next check; set it back on the Live page once you are an admin again.',
    )
  }
  const moved = r.titles_reassigned ?? 0
  if (moved > 0) {
    parts.push(
      `This library kept its own accounts, so ${pluralLocale(moved, 'title')} went to the account with the same` +
        ' email, or to the PC owner where there was none.',
    )
  }
  return parts.join(' ')
}

/** The notes shown before the RESTORE confirm of a single title. */
export function restoreNotes(drama: SnapshotDrama, kind: SnapshotKind, today: string = isoDay()): string[] {
  const notes: string[] = []
  if (drama.exists_now) {
    notes.push(`Still in your library — it will be restored as a new copy titled '${drama.title} (restored ${today})'.`)
  } else {
    notes.push('It comes back as it was when the snapshot was made.')
  }
  if (kind === 'db-only') {
    notes.push('Files (audio/video/pages) are not in this snapshot; only the text and settings come back.')
  }
  return notes
}

// Known skipped tables, in plain words (anything else is left out).
const SKIPPED_WORDS: Record<string, string> = {
  usage_log: 'spending history',
  bulk_jobs: 'provider batch jobs',
  metadata_research_results: 'cached online research',
}

/** The result line after a restore. */
export function describeRestore(r: RestoreDramaDone): string {
  const lines = r.counts?.lines
  const parts = [
    r.restored_as_new ? `Restored '${r.title}' as a new title.` : `Restored '${r.title}'.`,
  ]
  if (typeof lines === 'number') parts.push(`${pluralLocale(lines, 'line')}.`)
  if (!r.media_restored) {
    parts.push(r.snapshot_kind === 'db-only' ? 'No audio, video or pages were in the snapshot.' : 'No files were restored.')
  }
  if (r.series === 'recreated') parts.push('Its series was gone, so it was restored from the snapshot too.')
  if (r.series === 'dropped_private') {
    parts.push("Its series is now someone else's private series, so the title is back without a series.")
  }
  const moved = r.owners_reassigned ?? 0
  if (moved > 0) {
    parts.push(r.copy_has_accounts === false
      ? `This copy holds no accounts, so ${moved === 1 ? 'its owner' : pluralLocale(moved, 'owner')} went to the PC owner.`
      : `Accounts changed since this copy was made, so ${pluralLocale(moved, 'owner')} went to the account` +
        ' with the same email, or to the PC owner where there was none.')
  }
  const skipped = r.skipped_tables.map((t) => SKIPPED_WORDS[t]).filter(Boolean)
  if (skipped.length) {
    const list = skipped.length > 1 ? `${skipped.slice(0, -1).join(', ')} and ${skipped[skipped.length - 1]}` : skipped[0]
    parts.push(`Not restored: ${list}.`)
  }
  return parts.join(' ')
}
