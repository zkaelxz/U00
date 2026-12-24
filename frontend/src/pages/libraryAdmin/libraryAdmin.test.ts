import { createElement } from 'react'
import { renderToStaticMarkup } from 'react-dom/server'
import { afterEach, describe, expect, it, vi } from 'vitest'

import type { DramaSummary } from '../../api/types'
import { JobsContext } from '../../hooks/useJobs'
import { CleanupBlock } from './AdminBlocks'
import { BackupTab } from '../libraryTools/BackupTab'
import type { AdminJob } from './useAdminJob'
import type { LibraryBulkItem } from '../../types/libraryAdmin'
import { SelectionBar } from './SelectionBar'
import {
  EXPORT_NEEDS, MAX_SELECTION, TRANSLATE_NEEDS, actionsTitle, anyJobActive, changeQuestion, describeBulkResult, describeClean, describeDeleteResult,
  describeNoKeySkips, describeQueueAdd, describeScan, describeTranslateSkips, exportableCount, exportableIds, formatDecimalBytes, adminPercent,
  pruneSelection, selectAllVisible, selectRange, shareQuestion, toggleLibraryId, translatableIds, allSelected, selectIds, visibleTitles,
} from './libraryAdmin'

// Every permission is held unless a test lists it here.
const holds = vi.hoisted(() => ({ missing: new Set<string>() }))
vi.mock('../../hooks/useHolds', () => ({ useHolds: (p: string) => !holds.missing.has(p) }))
afterEach(() => holds.missing.clear())

const d = (id: number, status = 'aligned', title = `T${id}`) =>
  ({ id, status, title_en: title, title_zh: null, custom_tags: [] }) as unknown as DramaSummary
const names = (id: number) => `T${id}`

describe('selection helpers', () => {
  it('toggles ids and never grows past the cap', () => {
    const s = toggleLibraryId(new Set([1]), 2)
    expect([...s]).toEqual([1, 2])
    expect([...toggleLibraryId(s, 1)]).toEqual([2])
    const full = new Set(Array.from({ length: MAX_SELECTION }, (_, i) => i + 1))
    expect(toggleLibraryId(full, 9999).size).toBe(MAX_SELECTION)
  })

  it('selects the range from the last pick, forward and backward', () => {
    const list = [1, 2, 3, 4, 5, 6].map((id) => d(id))
    expect([...selectRange(new Set([2]), list, 2, 5)].sort()).toEqual([2, 3, 4, 5])
    expect([...selectRange(new Set([5, 6]), list, 5, 2)].sort()).toEqual([2, 3, 4, 5, 6])
  })

  it('an unchecked anchor clears the range and leaves the rest picked', () => {
    const list = [1, 2, 3, 4, 5].map((id) => d(id))
    expect([...selectRange(new Set([1, 3, 4, 5]), list, 2, 4)].sort()).toEqual([1, 5])
  })

  it('is an ordinary click without an anchor on screen, or with nothing picked', () => {
    const list = [1, 2, 3].map((id) => d(id))
    expect([...selectRange(new Set([1]), list, null, 3)]).toEqual([1, 3])
    expect([...selectRange(new Set([9]), list, 9, 3)]).toEqual([9, 3])
    expect([...selectRange(new Set(), list, 1, 3)]).toEqual([3])
  })

  it('skips the titles of a folded group between the two', () => {
    const groups = [
      { key: 'series:1', label: 'A', items: [d(1), d(2)] },
      { key: 'series:2', label: 'B', items: [d(3), d(4)] },
      { key: 'series:3', label: 'C', items: [d(5), d(6)] },
    ]
    const visible = visibleTitles(groups, new Set(['series:2']))
    expect([...selectRange(new Set([1]), visible, 1, 5)].sort()).toEqual([1, 2, 5])
  })

  it('stops adding at 500, nearest the anchor first', () => {
    const many = Array.from({ length: 600 }, (_, i) => d(i + 1))
    const forward = selectRange(new Set([1]), many, 1, 600)
    expect(forward.size).toBe(MAX_SELECTION)
    expect(forward.has(500)).toBe(true)
    expect(forward.has(501)).toBe(false)
    const backward = selectRange(new Set([600]), many, 600, 1)
    expect(backward.size).toBe(MAX_SELECTION)
    expect(backward.has(101)).toBe(true)
    expect(backward.has(100)).toBe(false)
  })

  it('selects all visible, capped at 500', () => {
    expect(selectAllVisible([d(1), d(2)])).toEqual({ ids: new Set([1, 2]), capped: false })
    const many = Array.from({ length: 501 }, (_, i) => d(i + 1))
    const r = selectAllVisible(many)
    expect(r.ids.size).toBe(500)
    expect(r.capped).toBe(true)
  })

  it('prunes ids gone from the reloaded list, same set when unchanged', () => {
    const s = new Set([1, 2, 3])
    expect([...pruneSelection(s, [d(1), d(3)])]).toEqual([1, 3])
    expect(pruneSelection(s, [d(1), d(2), d(3), d(4)])).toBe(s)
  })

  it('counts translatable (aligned) and exportable titles', () => {
    const items = [d(1, 'aligned'), d(2, 'translated'), d(3, 'dubbed'), d(4, 'not started')]
    expect(translatableIds(items)).toEqual([1])
    expect(exportableIds(items)).toEqual([2, 3])
    expect(exportableCount({ translated: 2, exported: 1, aligned: 5 })).toBe(3)
    expect(exportableCount(undefined)).toBe(0)
  })
})

const item = (o: { drama_id: number; ok: boolean; error?: string | null; warning?: string | null }): LibraryBulkItem => ({
  freed_bytes: null, message: null, error: null, warning: null, ...o,
})

describe('result lines', () => {
  it('bulk status/tags', () => {
    expect(describeBulkResult({ updated: 3, results: [1, 2, 3].map((id) => item({ drama_id: id, ok: true })) }))
      .toBe('Updated 3.')
    expect(describeBulkResult({
      updated: 2,
      results: [item({ drama_id: 1, ok: true }), item({ drama_id: 2, ok: true }), item({ drama_id: 9, ok: false, error: 'not_found' })],
    })).toBe('2 updated, 1 not found.')
    expect(describeBulkResult({ updated: 0, results: [item({ drama_id: 1, ok: false, error: 'confirm_share' })] }))
      .toBe('0 updated, 1 private and not moved.')
  })

  it('names one private title in the question before it is shared, and counts more', () => {
    expect(shareQuestion([4], names)).toBe('“T4” is private. Adding it to a shared series lets everyone see it.')
    expect(shareQuestion([4, 5], names)).toBe('2 of these titles are private. Adding them to a shared series lets everyone see them.')
  })

  it('bulk delete names skipped titles and keeps left-behind warnings', () => {
    expect(describeDeleteResult({
      deleted: 2,
      results: [
        item({ drama_id: 1, ok: true }), item({ drama_id: 2, ok: true, warning: 'Some files were left behind.' }),
        item({ drama_id: 3, ok: false, error: 'job_running' }),
      ],
    }, names)).toBe('Deleted 2. Skipped: T3 (a job is running). Some files were left behind.')
    expect(describeDeleteResult({ deleted: 1, results: [item({ drama_id: 1, ok: true })] }, names)).toBe('Deleted 1.')
  })

  it('translate skips', () => {
    expect(describeTranslateSkips([], names)).toBeNull()
    expect(describeTranslateSkips([{ drama_id: 4, reason: 'not_aligned' }], names))
      .toBe('1 skipped: not aligned (T4)')
    const unpriced = [{ drama_id: 1, reason: 'price_unknown' }, { drama_id: 2, reason: 'no_server' }]
    expect(describeTranslateSkips(unpriced, names)).toBe(
      "2 skipped: its engine's price isn't known, so it must be started by hand (T1), its engine's server isn't set up (T2)")
  })

  it('no-key skips of a finished bulk translate', () => {
    expect(describeNoKeySkips(null, names)).toBeNull()
    expect(describeNoKeySkips({ bulk: { skipped: {} } }, names)).toBeNull()
    expect(describeNoKeySkips({ bulk: { skipped: { no_key: { count: 1, drama_ids: [4] } } } }, names))
      .toBe('1 title was not translated: no key or server set up for its engine (T4).')
    expect(describeNoKeySkips({ bulk: { skipped: { no_key: { count: 5, drama_ids: [1, 2, 3, 4] } } } }, names))
      .toBe('5 titles were not translated: no key or server set up for their engine (T1, T2, T3 and 2 more).')
  })

  it('sizes, scan and clean', () => {
    expect(formatDecimalBytes(512)).toBe('512 B')
    expect(formatDecimalBytes(48_200_000_000)).toBe('48.2 GB')
    expect(formatDecimalBytes(3_100_000)).toBe('3.1 MB')
    expect(describeScan({
      preset: 'balanced', categories_to_clean: [], total_bytes: 48.2e9, reclaimable_bytes: 3.1e9,
      would_free_bytes: 2.4e9, categories: [], per_drama: [],
    })).toBe('Library 48.2 GB · 3.1 GB reclaimable · this preset frees 2.4 GB')
    expect(describeClean({
      preset: 'balanced', freed_bytes: 2.3e9,
      results: [item({ drama_id: 1, ok: true }), item({ drama_id: 2, ok: false, error: 'job_running' })],
    })).toBe('Freed 2.3 GB. 1 title skipped (job running).')
  })

  it('job activity and percent', () => {
    expect(anyJobActive([{ status: 'done' }, { status: 'queued' }])).toBe(true)
    expect(anyJobActive([{ status: 'done' }, { status: 'error' }])).toBe(false)
    expect(adminPercent(0.4)).toBe('40%')
    expect(adminPercent(null)).toBe('')
  })
})

const idleJob = (over: Partial<AdminJob> = {}): AdminJob => ({
  job: null, pollError: null, startError: null, active: false, done: false, info: null,
  start: () => Promise.resolve(null), cancel: () => {}, clearError: () => {}, ...over,
})

const bar = (pc: 'local' | 'remote', selected: DramaSummary[], phone = false, exporter = idleJob()) =>
  renderToStaticMarkup(createElement(SelectionBar, {
    selected, items: selected, pc, phone, compact: phone, exporter,
    onClear: () => {}, onDone: () => {}, onChanged: () => {}, onDeleted: () => {}, onResult: () => {},
  }))

describe('SelectionBar', () => {
  it('shows the count, Translate N and PC-only actions on the PC', () => {
    const out = bar('local', [d(1, 'aligned'), d(2, 'translated')])
    expect(out).toContain('2 selected')
    expect(out).toContain('Translate 1')
    expect(out).toContain('Export .zip (1)')
    expect(out).toContain('Delete…')
  })

  it('disables Translate with the reason when nothing selected is aligned', () => {
    const out = bar('local', [d(2, 'translated')])
    expect(out).toMatch(/<button[^>]*disabled=""[^>]*>Translate 0<\/button>/)
    expect(out).toContain(`Still needed: ${TRANSLATE_NEEDS}`)
  })

  it('the reasons name each status as the Status menu does', () => {
    expect(TRANSLATE_NEEDS).toBe('a selected title with status Transcribed.')
    expect(EXPORT_NEEDS).toBe('a selected title with status Translated, Dubbed or Exported.')
  })

  it('disabled Export .zip explains itself', () => {
    const out = bar('local', [d(1, 'aligned')])
    expect(out).toMatch(/<button[^>]*disabled=""[^>]*aria-describedby="export-needs"[^>]*>Export .zip \(0\)/)
    expect(out).toContain('id="export-needs"')
  })

  it('list changes are one dropdown that rests on blank', () => {
    const out = bar('local', [d(1)])
    expect(out).toContain('aria-label="Set status"')
    expect(out).toContain('<option value="" selected="">Status…</option>')
    expect(out).toContain('<option value="" selected="">Lists…</option>')
    for (const l of ['>Lists…<', 'label="Add to list"', 'label="Remove from list"', '>Add to Favorite<', '>Remove from Favorite<']) expect(out).toContain(l)
  })

  it('remote: hides the export job line and download link', () => {
    const exporter = idleJob({ done: true, info: { kind: 'export', name: 'x.zip', size: 10 } })
    expect(bar('local', [d(2, 'translated')], false, exporter)).toContain('Download x.zip')
    expect(bar('remote', [d(2, 'translated')], false, exporter)).not.toContain('Download')
  })

  it('remote: bulk Translate, but no Delete or Export and no note', () => {
    const out = bar('remote', [d(1, 'aligned')])
    expect(out).not.toContain('Delete…')
    expect(out).not.toContain('Export .zip')
    expect(out).toContain('Translate 1')
    expect(out).not.toContain('PC only')
  })

  it('without jobs.start: no bulk Translate and no reason for it', () => {
    holds.missing.add('jobs.start')
    for (const pc of ['local', 'remote'] as const) {
      expect(bar(pc, [d(1, 'aligned')])).not.toContain('Translate 1')
      expect(bar(pc, [d(2, 'translated')])).not.toContain(TRANSLATE_NEEDS)
    }
  })

  it('Add to queue… is off with nothing selected', () => {
    expect(bar('local', [d(1)])).toMatch(/<button(?![^>]*disabled)[^>]*>Add to queue…<\/button>/)
    expect(bar('local', [])).toMatch(/<button[^>]*disabled=""[^>]*>Add to queue…<\/button>/)
  })

  it('without jobs.start: no Add to queue', () => {
    holds.missing.add('jobs.start')
    expect(bar('local', [d(1)])).not.toContain('Add to queue')
  })

  it('phone: only the count, Actions, Clear and Done', () => {
    const out = bar('local', [d(1)], true)
    expect(out).toContain('1 selected')
    expect([...out.matchAll(/>([^<>]+)<\/button>/g)].map((m) => m[1])).toEqual(['Actions', 'Clear', 'Done'])
  })

  it('a pick in Status… or Lists… is asked about first, with the number of titles', () => {
    expect(changeQuestion('status', 'aligned', 1)).toBe('Set 1 title to Transcribed?')
    expect(changeQuestion('lists', 'add:Favorite', 3)).toBe('Add 3 titles to Favorite?')
    expect(changeQuestion('lists', 'remove:Favorite', 3)).toBe('Remove 3 titles from Favorite?')
  })

  it('the Actions sheet counts the titles', () => {
    expect([1, 3].map(actionsTitle)).toEqual(['Actions for 1 title', 'Actions for 3 titles'])
  })
})

describe('describeQueueAdd', () => {
  const names = (id: number) => `Title ${id}`
  it('counts what was added and names each skipped title with its reason', () => {
    expect(describeQueueAdd({ added: [1, 2], skipped: [] }, names)).toBe('Added 2.')
    expect(describeQueueAdd({ added: [1], skipped: [{ drama_id: 4, reason: 'Title not found.' }] }, names))
      .toBe('Added 1, skipped 1: Title 4 (Title not found).')
  })
})

describe('BackupTab', () => {
  it('on the PC: Back up, then Restore, then Automatic copies, and no export', () => {
    const out = renderToStaticMarkup(createElement(JobsContext.Provider, { value: { jobs: [], error: null, polling: false, reload: () => {} } }, createElement(BackupTab)))
    const at = ['>Back up</h2>', '>Restore</h2>', '>Saved automatic copies</h2>'].map((t) => out.indexOf(t))
    expect(at.every((i) => i >= 0)).toBe(true)
    expect([...at].sort((a, b) => a - b)).toEqual(at)
    expect(out).not.toContain('Export all translated')
    for (const text of ['Backup and restore', 'Back up library', 'Database only',
      'Whose items', 'Items owned at this PC', 'Back up just these items',
      'enter the keys again after a restore.', 'accept=".zip,.db"', 'Saved automatic copies']) {
      expect(out).toContain(text)
    }
    expect(out).not.toContain('Backup &amp; storage')
  })
})

describe('CleanupBlock', () => {
  it('starts with a dry-run scan', () => {
    const out = renderToStaticMarkup(createElement(CleanupBlock))
    for (const text of ['Cleanup preset', '>Scan</button>', 'Scan first.']) expect(out).toContain(text)
  })
})


describe('selection in a grouped Library', () => {
  const groups = [
    { key: 'series:1', label: 'Alpha', items: [d(1), d(2)] },
    { key: 'series:2', label: 'Saga', items: [d(3), d(4)] },
    { key: 'series:none', label: 'No series', items: [d(5)] },
  ]

  it('lists only the titles of expanded groups, in display order', () => {
    expect(visibleTitles(groups, new Set()).map((x) => x.id)).toEqual([1, 2, 3, 4, 5])
    expect(visibleTitles(groups, new Set(['series:2'])).map((x) => x.id)).toEqual([1, 2, 5])
  })
  it('an ungrouped list is never collapsed', () => {
    expect(visibleTitles([{ key: 'all', label: '', items: [d(1)] }], new Set(['all'])).map((x) => x.id)).toEqual([1])
  })
  it('select all never picks a title hidden in a collapsed group', () => {
    const visible = visibleTitles(groups, new Set(['series:2']))
    expect([...selectAllVisible(visible).ids]).toEqual([1, 2, 5])
  })
  it('a group selects only its own rows, and a second press clears just them', () => {
    const picked = selectIds(new Set([5]), [d(1), d(2)])
    expect([...picked].sort()).toEqual([1, 2, 5])
    expect(allSelected(picked, [d(1), d(2)])).toBe(true)
    expect(allSelected(picked, [d(3), d(4)])).toBe(false)
    expect([...selectIds(picked, [d(1), d(2)])]).toEqual([5])
  })
  it('the cap follows display order', () => {
    const many = Array.from({ length: 501 }, (_, i) => d(i + 1))
    const picked = selectIds(new Set(), many)
    expect(picked.size).toBe(MAX_SELECTION)
    expect(picked.has(500)).toBe(true)
    expect(picked.has(501)).toBe(false)
    expect(allSelected(picked, many)).toBe(true)
  })
  it('collapsing after selecting drops the hidden ids, so the count matches what is shown', () => {
    const picked = new Set([1, 3, 4])
    const visible = visibleTitles(groups, new Set(['series:2']))
    expect([...pruneSelection(picked, visible)]).toEqual([1])
  })
})
