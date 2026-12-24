import { describe, expect, it } from 'vitest'

import type { MigrateCandidate, SourceMigration, SourceMovePreview } from '../../types/sources'
import { cameBy, folderLine, leftBy, matchesLine, movedLine, newChapterChoice, refusalReason, reviewLists, siteTrouble, splitMatches, typedName } from './moveModel'

const titles = (n: number) => Array.from({ length: n }, (_, i) => ({ title: `Chapter ${i + 1}` })) as SourceMovePreview['matched']
const preview = (matched: number, only_old: number, fresh: number, over: Partial<SourceMovePreview> = {}) =>
  ({ matched: titles(matched), only_old: titles(only_old), new: titles(fresh), save_folder: 'new', ...over }) as SourceMovePreview

describe('why a series may need another site', () => {
  const day = (seconds: number) => new Date(seconds * 1000).toLocaleDateString(undefined, { dateStyle: 'medium' })

  it('says what is wrong with the site, and nothing when it is fine', () => {
    expect(siteTrouble({ site_trouble: 'removed', silent_since: null }, 'Old Site')).toBe('Baihe no longer supports Old Site.')
    expect(siteTrouble({ site_trouble: 'silent', silent_since: 1_700_000_000 }, 'Old Site')).toBe(`Old Site hasn't answered since ${day(1_700_000_000)}.`)
    expect(siteTrouble({ site_trouble: 'silent', silent_since: null }, 'Old Site')).toBe("Old Site isn't answering.")
    expect(siteTrouble({ site_trouble: 'unreadable', silent_since: null }, 'Old Site')).toContain("couldn't read this series")
    expect(siteTrouble({ site_trouble: null, silent_since: null }, 'Old Site')).toBeNull()
  })
})

describe('finding a match', () => {
  it('folds only the weak matches away and keeps the order the server ranked them in', () => {
    const c = (series_id: string, tier: MigrateCandidate['tier']) => ({ series_id, tier }) as MigrateCandidate
    const { close, weaker } = splitMatches([c('1', 'strong'), c('2', 'weak'), c('3', 'possible'), c('4', 'weak')])
    expect(close.map((x) => x.series_id)).toEqual(['1', '3'])
    expect(weaker.map((x) => x.series_id)).toEqual(['2', '4'])
  })

  it('sends a typed name only when it is not the one already stored', () => {
    expect(typedName(' Owl Tales ', 'Owl Tales')).toBeUndefined()
    expect(typedName('  ', 'Owl Tales')).toBeUndefined()
    expect(typedName('Owl Stories', 'Owl Tales')).toBe('Owl Stories')
    expect(typedName('Owl Tales', '')).toBe('Owl Tales')
  })

  it('never says no site has it when some did not answer or the search was stopped', () => {
    expect(matchesLine(2, 3, false)).toBe('2 close matches')
    expect(matchesLine(1, 0, true)).toBe('1 close match before you cancelled')
    expect(matchesLine(0, 0, false)).toBe('No site has a close match.')
    expect(matchesLine(0, 1, false)).toBe('No close match on the sites that answered.')
    expect(matchesLine(0, 0, true)).toBe('Stopped before a close match came back.')
  })
})

describe('the review', () => {
  const lists = (p: SourceMovePreview, kind: 'tracked' | 'saved' = 'tracked') => reviewLists(p, kind, 'Old Site', 'New Site').map((l) => l.text)

  it('counts what matches, what only the old site has and what is new', () => {
    expect(lists(preview(40, 2, 1))).toEqual([
      '40 chapters match and stay as they are.', '2 are only on Old Site. What you have of them stays.', '1 is new on New Site.',
    ])
    expect(lists(preview(1, 1, 0))).toEqual(['1 chapter matches and stays as it is.', '1 is only on Old Site. What you have of it stays.'])
  })

  it('says so when nothing matches rather than leaving the line out', () => {
    expect(lists(preview(0, 0, 3))).toEqual(['No chapter matches.', '3 are new on New Site.'])
  })

  it('speaks of the folder for saved chapters, and of saving since nothing fetches them', () => {
    expect(lists(preview(3, 1, 2), 'saved')).toEqual([
      '3 chapters match and stay as they are.', '1 is only in your folder and stays there.', '2 are new on New Site. You can save them from its page after this.',
    ])
  })

  it('promises to keep nothing of the chapters for a phone, which holds none', () => {
    expect(reviewLists(preview(3, 1, 2), 'phone', 'Old Site', 'New Site').map((l) => l.text)).toEqual(['3 chapters match.', '1 is only on Old Site.', '2 are new on New Site.'])
    expect(reviewLists(preview(1, 0, 0), 'phone', 'Old Site', 'New Site').map((l) => l.text)).toEqual(['1 chapter matches.'])
  })

  it('says where new chapters go only when they join the ones already saved', () => {
    expect(folderLine(preview(38, 2, 1, { save_folder: 'adopt' }), 'saved')).toBe('New chapters will be saved next to the 40 you already have.')
    // The lists count a title's chapters here, which are not all files.
    expect(folderLine(preview(38, 2, 1, { save_folder: 'adopt' }), 'tracked')).toBe('New chapters will be saved next to the ones you already have.')
    expect(folderLine(preview(38, 2, 1), 'tracked')).toBeNull()
    expect(folderLine(preview(38, 2, 1, { save_folder: 'separate' }), 'saved')).toBeNull()
  })

  it('words the choice about new chapters for one or many', () => {
    expect(newChapterChoice(1)).toEqual({
      legend: 'The new chapter', announce: 'Announce it at the next check, and import or save it if that is on', seen: 'Mark it as already seen',
    })
    expect(newChapterChoice(12).legend).toBe('The 12 new chapters')
    expect(newChapterChoice(12).seen).toBe('Mark them as already seen')
  })

  it('says what a move did, which for a folder is not a move', () => {
    expect(movedLine('tracked', 'New Site')).toBe('Moved to New Site.')
    expect(movedLine('saved', 'New Site')).toBe('New chapters from New Site are now saved here.')
  })
})

describe('undo', () => {
  const move = (over: Partial<SourceMigration> = {}) => ({
    id: 7, kind: 'tracked', title: 'Owl Tales', old_source: 'old', old_series_id: 'o1', new_source: 'new', new_series_id: 'n1', moved_at: 5, can_undo: true, ...over,
  }) as SourceMigration
  const here = { source: 'new', series_id: 'n1' }
  const start = { kind: 'tracked', source: 'old', series_id: 'o1' } as const

  it('is offered on the series that came by a move, and where it left from', () => {
    expect(cameBy([move()], here)?.id).toBe(7)
    expect(leftBy([move()], start)?.id).toBe(7)
  })

  it('is not offered once it has run out, on another series, or for the other kind of move', () => {
    expect(cameBy([move({ can_undo: false })], here)).toBeUndefined()
    expect(leftBy([move({ can_undo: false })], start)).toBeUndefined()
    expect(cameBy([move()], { source: 'new', series_id: 'n2' })).toBeUndefined()
    expect(cameBy([move({ kind: 'saved' })], here)).toBeUndefined()
    expect(leftBy([move({ kind: 'saved' })], start)).toBeUndefined()
    // The start of a move is not where it arrived.
    expect(cameBy([move()], start)).toBeUndefined()
  })
})

describe('refusalReason', () => {
  it("reads the server's reason and copes with an error that has none", () => {
    expect(refusalReason({ details: { reason: 'SERIES_NOT_LOADED' } })).toBe('SERIES_NOT_LOADED')
    for (const e of [null, undefined, new Error('x'), { details: null }, 'text']) expect(refusalReason(e)).toBeUndefined()
  })
})
