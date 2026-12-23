import { describe, expect, it } from 'vitest'

import type { AuthMe } from '../api/auth'
import type { SessionState } from '../hooks/useSession'
import type { DramaSummary } from '../api/types'
import type { ReviewLine } from '../types/review'
import { filterEntries, guideEntries, isPaletteShortcut, lineEntries, lineSearchTitle, pageHasOwnSearch, paletteEntries, settingsEntries, titleEntries, guideSearchEntry, type PaletteEntry } from './palette'
import type { NavContext } from './navItems'

const owner = { id: 1, email: 'o@example.com', display_name: 'Owner', is_admin: true, is_local_owner: true }
const sessionOf = (permissions: string[]): SessionState => ({
  status: 'ready',
  me: { auth_enabled: true, signed_in: true, sign_in_configured: true, zone: 'internet', user: owner, permissions } as AuthMe,
})
const member: NavContext = { session: sessionOf(['library.read']), pcMode: 'remote', developerMode: false }
const admin: NavContext = { session: sessionOf(['library.read', 'admin.users.read', 'admin.diagnostics']), pcMode: 'local', developerMode: false }
const labels = (es: PaletteEntry[]) => es.map((e) => e.label)

const entry = (label: string, keywords = ''): PaletteEntry => ({ id: label, label, hint: 'Page', href: '#/x', keywords })

describe('paletteEntries', () => {
  it('lists the menu pages and always Library and Settings', () => {
    const l = labels(paletteEntries(member, { name: 'library' }))
    expect(l).toEqual(expect.arrayContaining(['Library', 'Settings', 'Add']))
  })

  it('leaves out pages the person hid, but never Library or Settings', () => {
    const l = labels(paletteEntries({ ...member, hidden: ['make-subtitles', 'library', 'settings'] }, { name: 'library' }))
    expect(l).not.toContain('Add')
    expect(l).toContain('Library')
    expect(l).toContain('Settings')
  })

  it('leaves out permission-hidden pages and shows them with the permission', () => {
    const without = labels(paletteEntries(member, { name: 'library' }))
    for (const hiddenPage of ['People and access', 'Diagnostics', 'Benchmark Lab']) expect(without).not.toContain(hiddenPage)
    const withIt = labels(paletteEntries(admin, { name: 'library' }))
    for (const page of ['People and access', 'Diagnostics']) expect(withIt).toContain(page)
    expect(withIt).not.toContain('Benchmark Lab')
    expect(labels(paletteEntries({ ...admin, developerMode: true }, { name: 'library' }))).toContain('Benchmark Lab')
  })

  it('adds the open title\'s stages first, only inside a title', () => {
    const inDrama = paletteEntries(member, { name: 'drama', id: 7, stage: null })
    expect(labels(inDrama).slice(0, 4)).toEqual(['Go to Transcribe', 'Go to Translate', 'Go to Review', 'Go to Export'])
    expect(inDrama[2].href).toBe('#/drama/7/review')
    expect(labels(paletteEntries(member, { name: 'jobs' })).some((l) => l.startsWith('Go to'))).toBe(false)
  })
})

describe('filterEntries', () => {
  const all = [entry('Library', 'titles'), entry('Translate text', 'text'), entry('Saved manga'), entry('Settings', 'disk')]

  it('returns everything for an empty or blank query', () => {
    expect(filterEntries(all, '')).toBe(all)
    expect(filterEntries(all, '   ')).toBe(all)
  })

  it('is case-insensitive and matches anywhere in a word', () => {
    expect(labels(filterEntries(all, 'TRANS'))).toEqual(['Translate text'])
    expect(labels(filterEntries(all, 'brar'))).toEqual(['Library'])
  })

  it('needs every word, in any order', () => {
    expect(labels(filterEntries(all, 'text translate'))).toEqual(['Translate text'])
    expect(filterEntries(all, 'text library')).toEqual([])
  })

  it('ranks a label prefix before a word start before a substring before a keyword', () => {
    const es = [entry('Alpha', 'tab'), entry('Cat tab'), entry('Stable'), entry('Tab')]
    expect(labels(filterEntries(es, 'tab'))).toEqual(['Tab', 'Cat tab', 'Stable', 'Alpha'])
  })

  it('matches keywords that are not in the label', () => {
    expect(labels(filterEntries(all, 'disk'))).toEqual(['Settings'])
  })

  it('matches CJK as a substring and folds full-width Latin', () => {
    const es = [entry('設定'), entry('Jobs'), entry('ライブラリ')]
    expect(labels(filterEntries(es, '設'))).toEqual(['設定'])
    expect(labels(filterEntries(es, 'ブラ'))).toEqual(['ライブラリ'])
    expect(labels(filterEntries(es, 'ＪＯＢ'))).toEqual(['Jobs'])
  })

  it('returns nothing when nothing matches', () => {
    expect(filterEntries(all, 'zzz')).toEqual([])
  })
})

describe('isPaletteShortcut', () => {
  const key = (over: object) => ({ key: 'k', ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, ...over })
  it('is Ctrl+K or Cmd+K only', () => {
    expect(isPaletteShortcut(key({ ctrlKey: true }))).toBe(true)
    expect(isPaletteShortcut(key({ metaKey: true, key: 'K' }))).toBe(true)
    expect(isPaletteShortcut(key({}))).toBe(false)
    expect(isPaletteShortcut(key({ ctrlKey: true, shiftKey: true }))).toBe(false)
    expect(isPaletteShortcut(key({ ctrlKey: true, altKey: true }))).toBe(false)
    expect(isPaletteShortcut(key({ ctrlKey: true, key: 's' }))).toBe(false)
  })
  it('ignores an IME composition', () => {
    expect(isPaletteShortcut(key({ ctrlKey: true, isComposing: true }))).toBe(false)
  })
})

const owner_: NavContext = {
  session: sessionOf(['library.read', 'admin.library', 'library.create', 'admin.settings', 'admin.diagnostics']),
  pcMode: 'local',
  developerMode: false,
}

describe('page keywords', () => {
  it('finds Browse by Sources and Add by Discover', () => {
    const entries = paletteEntries(owner_, { name: 'library' })
    expect(labels(filterEntries(entries, 'sources'))).toContain('Online')
    expect(labels(filterEntries(entries, 'discover'))).toContain('Add')
  })

  it('finds Add by what people type, and by its old name', () => {
    const entries = paletteEntries(owner_, { name: 'library' })
    expect(labels(filterEntries(entries, 'srt'))).toContain('Add')
    expect(labels(filterEntries(entries, 'transcribe'))[0]).toBe('Add')
    expect(labels(filterEntries(entries, 'quick translate'))).toContain('Add')
  })

  it('finds Benchmark Lab by its keywords only where the page is listed', () => {
    expect(labels(filterEntries(paletteEntries(owner_, { name: 'library' }), 'arena'))).not.toContain('Benchmark Lab')
    expect(labels(filterEntries(paletteEntries({ ...owner_, developerMode: true }, { name: 'library' }), 'arena'))).toContain('Benchmark Lab')
    expect(labels(filterEntries(paletteEntries(member, { name: 'library' }), 'arena'))).not.toContain('Benchmark Lab')
  })
})

describe('settingsEntries', () => {
  const settingsHits = (ctx: NavContext, q: string) =>
    filterEntries(settingsEntries(ctx), q).map((e) => e.href)

  it('opens the card on the main PC', () => {
    expect(settingsHits(owner_, 'server addresses')).toContain('#/settings?card=server-addresses')
    expect(paletteEntries(owner_, { name: 'library' }).filter((e) => e.hint === 'Settings').length).toBeGreaterThan(10)
  })

  it('leaves out PC-only cards away from the PC and while the mode is unknown', () => {
    expect(settingsHits({ ...owner_, pcMode: 'remote' }, 'backup')).toEqual([])
    expect(settingsHits({ ...owner_, pcMode: 'unknown' }, 'backup')).toEqual([])
    expect(settingsHits({ ...owner_, pcMode: 'remote' }, 'sharing')).toContain('#/settings?card=sharing')
  })

  it('offers someone who cannot read settings only the account tab\'s cards', () => {
    const cards = settingsEntries(member).map((e) => e.href.split('card=')[1])
    expect(new Set(cards)).toEqual(new Set(['sharing', 'display', 'reading', 'customize-menu', 'devices', 'extension-devices']))
  })

  it('offers Your limits only to someone the Settings page shows it to', () => {
    const limits = { daily_job_limit: 5, jobs_today: 1, monthly_paid_cap_usd: null, month_paid_spend_usd: 0, title_limit: 20, titles_owned: 2 }
    const withLimits = member.session.status === 'ready'
      ? { ...member, session: { ...member.session, me: { ...member.session.me, limits } as AuthMe } }
      : member
    const cards = (ctx: NavContext) => settingsEntries(ctx).map((e) => e.href.split('card=')[1])
    expect(cards(withLimits)).toContain('limits')
    expect(cards(member)).not.toContain('limits')
  })

  it('offers the update card away from the PC only to someone holding system.update', () => {
    const away = (permissions: string[]): NavContext => ({ ...member, session: sessionOf(permissions) })
    expect(settingsHits(away(['library.read', 'system.update']), 'update')).toContain('#/settings?card=updates')
    expect(settingsHits(away(['library.read']), 'update')).not.toContain('#/settings?card=updates')
  })
})

describe('titleEntries', () => {
  const drama = (id: number, title_zh: string | null, title_en: string | null): DramaSummary =>
    ({ id, title_zh, title_en } as DramaSummary)
  const items = [drama(1, '月光', 'Moonlight'), drama(2, null, 'Moon Road'), drama(3, '太阳', 'Sun (mentions moon in its summary)')]

  it('keeps title matches in either language, opening the workspace', () => {
    const hits = titleEntries(items, 'moon')
    expect(labels(hits)).toEqual(['Moonlight', 'Moon Road', 'Sun (mentions moon in its summary)'])
    expect(titleEntries(items, 'moonl').map((e) => e.href)).toEqual(['#/drama/1'])
    expect(titleEntries(items, '月光')[0].label).toBe('Moonlight')
    expect(filterEntries(titleEntries(items, '月光'), '月光')).toHaveLength(1)
  })

  it('drops rows that matched only the summary, and caps at eight', () => {
    expect(titleEntries([drama(9, null, 'Other')], 'moon')).toEqual([])
    const many = Array.from({ length: 12 }, (_, i) => drama(i + 1, null, `Moon ${i}`))
    expect(titleEntries(many, 'moon')).toHaveLength(8)
  })
})

describe('line search', () => {
  const line = (id: number, en: string, zh = ''): ReviewLine => ({ id, en, zh }) as ReviewLine

  it('applies to a title, its reader and its comic page, and nowhere else', () => {
    expect(lineSearchTitle({ name: 'drama', id: 4, stage: 'review' })).toBe(4)
    expect(lineSearchTitle({ name: 'read', id: 5, page: null })).toBe(5)
    expect(lineSearchTitle({ name: 'comic', id: 6, page: null })).toBe(6)
    expect(lineSearchTitle({ name: 'library' })).toBeNull()
  })

  it('opens Review searched for the typed words, five rows at most', () => {
    const hits = lineEntries([1, 2, 3, 4, 5, 6, 7].map((i) => line(i, `Moon ${i}`)), 4, ' moon ')
    expect(hits).toHaveLength(5)
    expect(hits[0]).toMatchObject({ label: 'Moon 1', hint: 'Line', href: '#/drama/4/review?find=moon' })
  })

  it('falls back to the source text, shortens a long line, and survives the palette filter', () => {
    const long = 'x'.repeat(120)
    const [a, b] = lineEntries([line(1, '', '月亮'), line(2, long)], 4, 'x')
    expect(a.label).toBe('月亮')
    expect(b.label).toHaveLength(81)
    expect(filterEntries([a, b], 'x')).toContain(a)
  })
})

describe('pageHasOwnSearch', () => {
  it('names the pages with a search box of their own', () => {
    for (const name of ['library', 'make-subtitles', 'discover', 'sources', 'history', 'jobs', 'settings', 'help'] as const) {
      expect(pageHasOwnSearch({ name } as never)).toBe(true)
    }
    expect(pageHasOwnSearch({ name: 'translate' } as never)).toBe(false)
    expect(pageHasOwnSearch({ name: 'drama', id: 1, stage: 'review' } as never)).toBe(false)
  })
})

describe('guideEntries', () => {
  const hits = Array.from({ length: 9 }, (_, i) => ({ id: `guide/part-${i}`, label: `Part ${i}`, within: i ? 'Start here' : null }))

  it('lists a few guide hits as Guide rows that open Help at that part', () => {
    const entries = guideEntries(hits, { name: 'library' })
    expect(entries).toHaveLength(6)
    expect(entries[0]).toEqual({ id: 'guide-guide/part-0', label: 'Part 0', hint: 'Guide', href: '#/help?s=guide/part-0', keywords: '' })
  })

  it('carries the open title along, so a part about a stage can lead back to it', () => {
    expect(guideEntries(hits, { name: 'drama', id: 5, stage: 'review' })[1].href).toBe('#/help?s=guide/part-1&title=5')
    expect(guideEntries(hits, { name: 'read', id: 5, page: null })[1].href).toBe('#/help?s=guide/part-1')
  })
})

describe('Help', () => {
  it('is a page hit for "help" and for what people call a guide', () => {
    for (const word of ['help', 'manual', 'how to']) {
      expect(filterEntries(paletteEntries(member, { name: 'library' }), word).find((e) => e.label === 'Help')).toMatchObject({ hint: 'Page', href: '#/help' })
    }
  })

  it('carries unmatched words to the guide search', () => {
    expect(guideSearchEntry(' 100% & more ')).toMatchObject({ label: 'Search the guide for “100% & more”', href: '#/help?q=100%25%20%26%20more' })
  })
})
