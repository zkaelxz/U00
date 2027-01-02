import { describe, expect, it } from 'vitest'

import { ApiError } from '../api/client'
import type { AutoBackupSettings, RestoreDramaDone, SnapshotCopy, SnapshotDrama, SnapshotInfo } from '../types/backups'
import type { LibraryRestoreCheck, LibraryRestoreDone } from '../types/libraryAdmin'
import {
  BACKUP_PROBLEM_TEXT, CHOOSE_COPY_TEXT, FOLDER_RULES, changedSettings, chooseCopyCandidates, describeBackupFile, describeCopy,
  describeLibraryBeside, describeLibraryRestore, describeRestore, describeSnapshot, filterSnapshotDramas, folderChange,
  overdueText, folderProblemText, formatWhen, initialRestoreCopy, isManaged, isoDay, libraryRestoreNotes, mediaBackupLines, nextRunText,
  serverSentence,
  snapshotFacts, snapshotKindLabel, splitCopies, restoreNotes,
} from './backupsFormat'

const UTC = { locale: 'en-GB', timeZone: 'UTC' }

const snap = (o: Partial<SnapshotInfo>): SnapshotInfo => ({
  exists: false, readable: null, created_at: null, kind: null, size: null, app_version: null, drama_count: null,
  sources_left_out: null, choose_copy: null, default_copy: null, copies: [], ...o,
})

const SETTINGS: AutoBackupSettings = {
  copies: [], last_note: null, enabled: false, frequency: 'weekly', include_media: false, folder: '', keep_copies: 0, frequencies: ['daily', 'weekly', 'monthly'], same_drive_as_library: true, problem: null,
  last_run_at: null, last_attempt_at: null, last_error: null, next_run_at: null, running: false,
  folder_problem: null, last_media_run_at: null, media_note: null,
}

const SNAP: SnapshotInfo = snap({
  exists: true, readable: true, created_at: '2026-09-28T09:30:00+00:00', kind: 'db-only', size: 12_345_678,
  app_version: '1.0', drama_count: 3,
})

const DRAMA: SnapshotDrama = { id: 4, title: 'Signal', media_type: 'audio_drama', line_count: 120, exists_now: false }

describe('dates and snapshot lines', () => {
  it('formats ISO UTC as a local date and time, null for missing or bad', () => {
    expect(formatWhen('2026-09-28T09:30:00+00:00', UTC)).toBe('28 Sept 2026, 09:30')
    expect(formatWhen('2026-09-28T09:30:00+00:00', { locale: 'en-GB', timeZone: 'Asia/Tokyo' })).toBe('28 Sept 2026, 18:30')
    expect(formatWhen(null)).toBeNull()
    expect(formatWhen('not a date')).toBeNull()
  })

  it('names the kind in plain words', () => {
    expect(snapshotKindLabel('db-only')).toBe('Database only')
    expect(snapshotKindLabel('full')).toBe('Database + media')
  })

  it('describes the snapshot: none, unreadable, and the full line', () => {
    expect(describeSnapshot(null)).toBe('Checking for a snapshot…')
    expect(describeSnapshot(snap({ exists: false }))).toBe('No snapshot yet.')
    expect(describeSnapshot(snap({ exists: true, readable: false }))).toMatch(/can't be read/)
    expect(describeSnapshot(SNAP, UTC)).toBe('28 Sept 2026, 09:30 · Database only · 12.3 MB · 3 titles')
    expect(snapshotFacts(snap({ exists: true, kind: 'full', size: 900, drama_count: 1 }))).toBe('Database + media · 900 B · 1 title')
  })

  it('says when the next backup runs, or that it is due', () => {
    const now = new Date('2026-09-30T12:00:00Z')
    expect(nextRunText(SETTINGS, now)).toBeNull()
    expect(nextRunText({ ...SETTINGS, enabled: true, next_run_at: '2026-10-05T09:30:00+00:00' }, now, UTC))
      .toBe('Next backup: 5 Oct 2026, 09:30.')
    expect(nextRunText({ ...SETTINGS, enabled: true, next_run_at: '2026-09-30T11:00:00+00:00' }, now))
      .toMatch(/due now/)
  })
})

describe('the copies list', () => {
  const COPY: SnapshotCopy = {
    name: 'baihe_snapshot-20260930-080000.zip', created_at: '2026-09-30T08:00:00+00:00', size: 12_345_678,
    kind: 'db-only', drama_count: 3, readable: true, kept_as: 'daily', managed: true, sequence: null,
    sources_left_out: false,
  }

  it('one line per copy: date, kind, size and its rotation slot', () => {
    expect(describeCopy(COPY, UTC)).toBe('30 Sept 2026, 08:00 · Database only · 12.3 MB · daily')
    expect(describeCopy({ ...COPY, kind: 'full', size: 900, kept_as: 'weekly' }, UTC))
      .toBe('30 Sept 2026, 08:00 · Database + media · 900 B · weekly')
    expect(describeCopy({ ...COPY, kept_as: null }, UTC)).toBe('30 Sept 2026, 08:00 · Database only · 12.3 MB')
  })

  it('a copy without sources.db, and the copy kept for its sources.db, say so', () => {
    expect(describeCopy({ ...COPY, sources_left_out: true }, UTC))
      .toBe('30 Sept 2026, 08:00 · Database only · 12.3 MB · no sources.db · daily')
    expect(describeCopy({ ...COPY, kept_as: 'files' }, UTC))
      .toBe('30 Sept 2026, 08:00 · Database only · 12.3 MB · kept for its files')
    expect(describeCopy({ ...COPY, kept_as: 'sources' }, UTC))
      .toBe('30 Sept 2026, 08:00 · Database only · 12.3 MB · kept for its sources.db')
  })

  it('an unreadable copy says so; a bad date falls back to the name', () => {
    expect(describeCopy({ ...COPY, readable: false, kind: null, drama_count: null, kept_as: null }, UTC))
      .toBe("30 Sept 2026, 08:00 · can't be read")
    expect(describeCopy({ ...COPY, created_at: null }, UTC)).toMatch(/^baihe_snapshot-20260930-080000\.zip · /)
  })

  it('a copy this library does not manage says so, and is listed apart', () => {
    const other = { ...COPY, name: 'baihe_snapshot-20260929-080000.zip', managed: false, kept_as: null }
    expect(describeCopy(other, UTC)).toBe('30 Sept 2026, 08:00 · Database only · 12.3 MB · not managed')
    expect(describeCopy({ ...other, readable: false }, UTC)).toBe("30 Sept 2026, 08:00 · can't be read · not managed")
    // no managed field (an older server) counts as managed
    expect(isManaged(COPY)).toBe(true)
    expect(splitCopies([COPY, other, { ...COPY, name: 'x', managed: true }])).toEqual({
      managed: [COPY, { ...COPY, name: 'x', managed: true }], unmanaged: [other],
    })
  })
})

describe('choosing the copy to restore from', () => {
  const readable: SnapshotCopy[] = [
    { name: 'a.zip', created_at: null, size: 1, kind: 'db-only', drama_count: 1, readable: true, kept_as: 'daily', managed: true, sequence: null, sources_left_out: false },
    { name: 'b.zip', created_at: null, size: 1, kind: 'db-only', drama_count: 1, readable: true, kept_as: 'daily', managed: true, sequence: null, sources_left_out: false },
  ]

  it("starts on the server's default copy, never the list's first entry", () => {
    expect(initialRestoreCopy({ ...SNAP, default_copy: 'b.zip', choose_copy: false }, readable)).toBe('b.zip')
    expect(initialRestoreCopy({ ...SNAP, default_copy: null, choose_copy: true }, readable)).toBe('')
    expect(initialRestoreCopy({ ...SNAP, default_copy: 'b.zip', choose_copy: true }, readable)).toBe('')
    expect(initialRestoreCopy({ ...SNAP, default_copy: 'gone.zip' }, readable)).toBe('')
    expect(initialRestoreCopy(SNAP, readable)).toBe('')
    expect(initialRestoreCopy(null, readable)).toBe('')
  })

  it('says a choice is needed instead of naming a newest copy', () => {
    expect(describeSnapshot({ ...SNAP, choose_copy: true, default_copy: null })).toMatch(/choose a copy/)
    expect(CHOOSE_COPY_TEXT).toMatch(/Choose the copy/)
  })

  it('reads the candidates from a 409 choose_copy answer only', () => {
    const cand = { name: 'a.zip', created_at: '2026-09-30T08:00:00+00:00', sequence: 3, size: 10, managed: true }
    const choose = new ApiError(409, {
      code: 'conflict', message: 'Choose which backup copy to use.',
      details: { reason: 'choose_copy', candidates: [cand, null, { size: 1 }] },
    })
    expect(chooseCopyCandidates(choose)).toEqual([cand])
    expect(chooseCopyCandidates(new ApiError(409, { code: 'conflict', message: 'A backup is running.' }))).toBeNull()
    expect(chooseCopyCandidates(new ApiError(409, { code: 'conflict', message: 'x', details: { reason: 'unmanaged' } })))
      .toBeNull()
    expect(chooseCopyCandidates(new ApiError(422, { code: 'validation_error', message: 'x', details: { reason: 'choose_copy', candidates: [] } })))
      .toBeNull()
    expect(chooseCopyCandidates(new Error('x'))).toBeNull()
  })
})

describe('changed fields only', () => {
  it('folder: trimmed, null when unchanged, empty means the default', () => {
    expect(folderChange('  D:\\Backups ', '')).toBe('D:\\Backups')
    expect(folderChange(' D:\\Backups', 'D:\\Backups')).toBeNull()
    expect(folderChange('', 'D:\\Backups')).toBe('')
    expect(folderChange('   ', '')).toBeNull()
  })

  it('settings: keeps only values that differ from the saved ones', () => {
    expect(changedSettings(SETTINGS, { enabled: true, frequency: 'weekly' })).toEqual({ enabled: true })
    expect(changedSettings(SETTINGS, { frequency: 'monthly', include_media: false })).toEqual({ frequency: 'monthly' })
    expect(changedSettings(SETTINGS, { enabled: false })).toEqual({})
  })

  it('shows the server sentence for a refused folder, never a path', () => {
    expect(serverSentence(new ApiError(422, { code: 'invalid_input', message: "That backup folder doesn't exist. Create it first." })))
      .toBe("That backup folder doesn't exist. Create it first.")
    const pathy = new ApiError(422, { code: 'invalid_input', message: 'Bad folder /home/alex/secret' })
    expect(serverSentence(pathy)).toBe('Some of the values entered are not valid. Check them and try again.')
    expect(serverSentence(pathy, FOLDER_RULES)).toBe(FOLDER_RULES)
    expect(FOLDER_RULES).toContain('D:\\Backups')
    expect(serverSentence(new ApiError(403, { code: 'forbidden', message: 'x' }))).toBe('This only works on the main PC.')
  })
})

describe('restore one title', () => {
  const many: SnapshotDrama[] = [
    DRAMA,
    { ...DRAMA, id: 5, title: 'Heaven Official’s Blessing' },
    { ...DRAMA, id: 12, title: 'Mo Dao Zu Shi' },
  ]

  it('filters by title (any case) or exact id', () => {
    expect(filterSnapshotDramas(many, '').map((d) => d.id)).toEqual([4, 5, 12])
    expect(filterSnapshotDramas(many, 'heaven').map((d) => d.id)).toEqual([5])
    expect(filterSnapshotDramas(many, ' 12 ').map((d) => d.id)).toEqual([12])
    expect(filterSnapshotDramas(many, 'zzz')).toEqual([])
  })

  it('isoDay pads month and day', () => {
    expect(isoDay(new Date(2026, 0, 5))).toBe('2026-01-05')
  })

  it('notes: a copy when still in the library; no files from a database-only snapshot', () => {
    const notes = restoreNotes({ ...DRAMA, exists_now: true }, 'db-only', '2026-09-30')
    expect(notes).toEqual([
      "Still in your library — it will be restored as a new copy titled 'Signal (restored 2026-09-30)'.",
      'Files (audio/video/pages) are not in this snapshot; only the text and settings come back.',
    ])
    expect(restoreNotes(DRAMA, 'full')).toEqual(['It comes back as it was when the snapshot was made.'])
  })

  it('describes the result in plain words', () => {
    const r: RestoreDramaDone = {
      drama_id: 9, restored_as_new: true, title: 'Signal (restored 2026-09-30)', media_restored: false,
      snapshot: 'baihe_snapshot-20260929-080000.zip', snapshot_kind: 'db-only', series: 'none', counts: { lines: 120, pages: 0 },
      skipped_tables: ['bulk_jobs', 'usage_log', 'other'],
    }
    expect(describeRestore(r)).toBe(
      "Restored 'Signal (restored 2026-09-30)' as a new title. 120 lines. No audio, video or pages were in the snapshot. " +
        'Not restored: provider batch jobs and spending history.',
    )
    expect(describeRestore({ ...r, restored_as_new: false, title: 'Signal', media_restored: true, counts: { lines: 1 }, skipped_tables: [] }))
      .toBe("Restored 'Signal'. 1 line.")
    expect(describeRestore({ ...r, series: 'dropped_private', media_restored: true, skipped_tables: [] }))
      .toBe("Restored 'Signal (restored 2026-09-30)' as a new title. 120 lines. " +
        "Its series is now someone else's private series, so the title is back without a series.")
    expect(describeRestore({ ...r, series: 'recreated', media_restored: true, skipped_tables: [] }))
      .toContain('Its series was gone, so it was restored from the snapshot too.')
    expect(describeRestore({ ...r, skipped_tables: ['bulk_jobs', 'metadata_research_results', 'usage_log'] }))
      .toContain('Not restored: provider batch jobs, cached online research and spending history.')
    expect(describeRestore({ ...r, owners_reassigned: 2, copy_has_accounts: true, skipped_tables: [] }))
      .toContain('Accounts changed since this copy was made, so 2 owners went to the account with the same email,' +
        ' or to the PC owner where there was none.')
    expect(describeRestore({ ...r, owners_reassigned: 1, copy_has_accounts: false, skipped_tables: [] }))
      .toContain('This copy holds no accounts, so its owner went to the PC owner.')
    expect(describeRestore({ ...r, owners_reassigned: 2, copy_has_accounts: false, skipped_tables: [] }))
      .toContain('This copy holds no accounts, so 2 owners went to the PC owner.')
    expect(describeRestore({ ...r, owners_reassigned: 0, skipped_tables: [] })).not.toContain('owner')
  })
})

describe('restoring the whole library', () => {
  const check: LibraryRestoreCheck = {
    kind: 'db-only', made_at: '2026-09-30T14:05:00+00:00', titles: 12, library_titles: 15, titles_missing: 3,
    titles_missing_names: ['Saga', 'Signal', 'Tide'], people_missing: [], refusal: null,
  }

  it('puts the backup beside this library before the confirm', () => {
    expect(describeBackupFile(check, UTC)).toBe('Database only · 30 Sept 2026, 14:05 · 12 titles')
    expect(describeBackupFile({ ...check, kind: 'one-person', made_at: null, titles: 1 }, UTC))
      .toBe("One person's items · date unknown · 1 title")
    expect(describeLibraryBeside(check)).toBe('15 titles, 3 not in this backup: “Saga”, “Signal”, “Tide”')
    expect(describeLibraryBeside({ ...check, titles_missing: 1200 }))
      .toBe('15 titles, 1,200 not in this backup: “Saga”, “Signal”, “Tide”, 1,197 more')
    expect(describeLibraryBeside({ ...check, titles_missing: 0, titles_missing_names: [] })).toBe('15 titles, all in this backup')
    expect(describeLibraryBeside({ ...check, library_titles: 0, titles_missing: 0, titles_missing_names: [] })).toBe('0 titles')
  })

  it('says what goes back to the backup, before the confirm', () => {
    const notes = libraryRestoreNotes(check).join('\n')
    expect(notes).toContain('Edits made since then are lost')
    expect(notes).toContain("Spending limits and this month's spending go back")
    expect(notes).toContain('Auto-run waits until you press Continue')
    expect(notes).toContain('keep the ones they have now')
    expect(notes).toContain('stay in the previous library')
    expect(notes).not.toContain('Not added on this PC')
    expect(libraryRestoreNotes({ ...check, people_missing: ['ann@example.com', 'ben@example.com'] }).join('\n'))
      .toContain('Not added on this PC: ann@example.com, ben@example.com. Their notes, bookmarks and reading places will not be restored')
    const empty = libraryRestoreNotes({ ...check, kind: 'full', library_titles: 0 }).join('\n')
    expect(empty).not.toContain('previous library')
    expect(empty).not.toContain('no media files')
  })

  it('says what stayed in the previous library', () => {
    const done: LibraryRestoreDone = {
      restored: true, sessions_revoked: 0, media_kept: false, previous_library_kept: false, titles_left_behind: 0,
      files_left_behind: 0, source_settings_reset: false, accounts_restored: 0, titles_reassigned: 0,
      backup_has_accounts: true, folders_left_behind: [],
    }
    expect(describeLibraryRestore(done)).toBe('Restored.')
    const kept = { ...done, previous_library_kept: true }
    expect(describeLibraryRestore({ ...kept, titles_left_behind: 2, files_left_behind: 14 }))
      .toContain('2 titles and 14 files that this backup does not have are in the previous library.')
    expect(describeLibraryRestore({ ...kept, files_left_behind: 1 }))
      .toContain('1 file that this backup does not have is in the previous library.')
    expect(describeLibraryRestore({ ...kept, folders_left_behind: ['notes'] })).toContain('in the previous library: notes.')
    expect(describeLibraryRestore(kept)).toContain('Check the library before you delete that folder')
    expect(describeLibraryRestore({ ...done, media_kept: true, source_settings_reset: true })).toBe(
      "Restored. Your media files were kept: this backup holds only the database. This PC's source settings were damaged," +
        ' so they are back to the defaults.')
    expect(describeLibraryRestore({ ...done, accounts_restored: 2 })).toContain('the 2 accounts in the backup were restored as members')
    expect(describeLibraryRestore({ ...done, titles_reassigned: 1 })).toContain('so 1 title went to the account with the same email')
  })
})

describe('overdue warning', () => {
  const on = { ...SETTINGS, enabled: true, next_run_at: '2026-10-01T09:30:00+00:00' }
  it('says nothing until a backup is a day late', () => {
    expect(overdueText(on, new Date('2026-10-01T20:00:00+00:00'), UTC)).toBeNull()
    expect(overdueText(on, new Date('2026-10-03T09:30:00+00:00'), UTC)).toContain('has not run')
  })
  it('says nothing when backups are off (the page says so itself) or one is running', () => {
    const late = new Date('2026-11-01T00:00:00+00:00')
    expect(overdueText({ ...on, enabled: false }, late, UTC)).toBeNull()
    expect(overdueText({ ...on, running: true }, late, UTC)).toBeNull()
  })
})

describe('backup problem text', () => {
  it('has a sentence for every problem the server can report', () => {
    expect(Object.keys(BACKUP_PROBLEM_TEXT).sort()).toEqual(['failing', 'files_missing', 'folder', 'off', 'same_drive', 'stale'])
  })
})

describe('mediaBackupLines', () => {
  const at = '2026-09-30T08:00:00+00:00'
  const lines = (over: Partial<AutoBackupSettings>) => mediaBackupLines({ ...SETTINGS, include_media: true, ...over }, UTC)

  it('says when media was last backed up, and nothing while it is not wanted', () => {
    expect(lines({ last_media_run_at: at })).toEqual(['Last backup with media: 30 Sept 2026, 08:00.'])
    expect(lines({ last_media_run_at: null })).toEqual(['No backup with media yet.'])
    expect(lines({ include_media: false, last_media_run_at: null })).toEqual([])
    // Turned off later: how old the one media copy is still matters.
    expect(lines({ include_media: false, last_media_run_at: at, media_note: 'Old note.' })).toEqual([
      'Last backup with media: 30 Sept 2026, 08:00.',
    ])
  })

  it('says what the newest copy with media lacks', () => {
    expect(lines({ last_media_run_at: at, media_note: '3 of 5 titles have no audio, video or pages in this backup: A, B, C.' })).toEqual([
      'Last backup with media: 30 Sept 2026, 08:00.',
      'The newest copy with media is not complete: 3 of 5 titles have no audio, video or pages in this backup: A, B, C.',
    ])
  })
})

describe('folderProblemText', () => {
  it('says that no copy is made, and why, until another folder is typed', () => {
    const refused = { ...SETTINGS, folder: 'D:\\Backups', folder_problem: 'There is a library.db in the backup folder.' }
    expect(folderProblemText(refused, 'D:\\Backups')).toBe('No backups are made for now. There is a library.db in the backup folder.')
    expect(folderProblemText(refused, 'E:\\Backups')).toBeNull()
    expect(folderProblemText(SETTINGS, '')).toBeNull()
  })
})
