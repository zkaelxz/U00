import { describe, expect, it } from 'vitest'

import type { StorageLike } from '../../components/sectionStorage'
import {
  importFailureText,
  isReadTranslated,
  markReadTranslated,
  readTranslatedJob,
  clampPage,
  clampZoom,
  comicHref,
  hashIsComic,
  defaultPrefs,
  readTypeReading,
  isComicType,
  keyAction,
  loadComicPrefs,
  savedComicPrefs,
  NO_ZOOM,
  orderedLines,
  PAGE_ALT_MAX,
  pageAlt,
  inRenderWindow,
  preloadWindow,
  regionBox,
  sanitizePrefs,
  buildSpreads,
  doubleActive,
  isStripPage,
  isWidePage,
  spreadDisplayOrder,
  spreadIndex,
  spreadLabel,
  spreadStep,
  saveComicPrefs,
  tapAction,
  textPages,
  toggleZoomAt,
  zoomAt,
} from './comicLogic'

function memoryStorage(): StorageLike & { data: Record<string, string> } {
  const data: Record<string, string> = {}
  return {
    data,
    getItem: (k: string) => (k in data ? data[k] : null),
    setItem: (k: string, v: string) => {
      data[k] = v
    },
  }
}

describe('comic types and defaults', () => {
  it('knows which media types are comics', () => {
    for (const t of ['manga', 'manhua', 'manhwa', 'Manhwa']) expect(isComicType(t)).toBe(true)
    for (const t of ['novel', 'audio_drama', '', null, undefined]) expect(isComicType(t)).toBe(false)
  })

  it('defaults manga to paged right-to-left and manhua/manhwa to vertical', () => {
    expect(defaultPrefs('manga')).toEqual({ mode: 'paged', rtl: true, fit: 'height', typeset: true, text: false, spread: 'auto', coverAlone: true })
    expect(defaultPrefs('manhua')).toMatchObject({ mode: 'vertical', rtl: false, fit: 'width' })
    expect(defaultPrefs('manhwa')).toMatchObject({ mode: 'vertical', rtl: false, fit: 'width' })
    expect(defaultPrefs(null)).toMatchObject({ mode: 'vertical', rtl: false })
  })

  it('lets the server default choose the mode', () => {
    expect(defaultPrefs('manhwa', 'paged')).toMatchObject({ mode: 'paged', fit: 'height', rtl: false })
    expect(defaultPrefs('manga', 'vertical')).toMatchObject({ mode: 'vertical', fit: 'width', rtl: true })
    expect(defaultPrefs('manga', 'sideways')).toMatchObject({ mode: 'paged' })
  })

  it('sanitises stored prefs over the defaults', () => {
    const d = defaultPrefs('manga')
    expect(sanitizePrefs(null, d)).toEqual(d)
    expect(sanitizePrefs({ mode: 'vertical', rtl: 'yes', fit: 'huge', text: true }, d)).toEqual({ ...d, mode: 'vertical', text: true })
  })

  it('remembers prefs per title', () => {
    const s = memoryStorage()
    const d = defaultPrefs('manhua')
    expect(saveComicPrefs(s, 7, { ...d, mode: 'paged' })).toBe(true)
    expect(Object.keys(s.data)).toEqual(['baihe.pref.comic.view.7'])
    expect(loadComicPrefs(s, 7, d).mode).toBe('paged')
    expect(loadComicPrefs(s, 8, d).mode).toBe('vertical')
    expect(loadComicPrefs(null, 7, d)).toEqual(d)
  })

  it('tells whether this browser ever saved prefs for a title', () => {
    const s = memoryStorage()
    const d = defaultPrefs('manhua')
    expect(savedComicPrefs(s, 7)).toBeNull()
    saveComicPrefs(s, 7, { ...d, mode: 'paged', rtl: true })
    expect(savedComicPrefs(s, 7)).toEqual({ ...d, mode: 'paged', rtl: true })
    expect(savedComicPrefs(null, 7)).toBeNull()
  })
})

describe('paging', () => {
  it('builds the route and clamps pages', () => {
    expect(comicHref(3, 2)).toBe('#/comic/3?page=2')
    expect(comicHref(3, null)).toBe('#/comic/3')
    expect(hashIsComic('#/comic/3?page=2', 3)).toBe(true)
    expect(hashIsComic('#/comic/3', 3)).toBe(true)
    expect(hashIsComic('#/comic/4', 3)).toBe(false)
    expect(hashIsComic('#/library', 3)).toBe(false)
    expect(clampPage(0, 10)).toBe(1)
    expect(clampPage(11, 10)).toBe(10)
    expect(clampPage(4.4, 10)).toBe(4)
    expect(clampPage(Number.NaN, 10)).toBe(1)
    expect(clampPage(3, 0)).toBe(1)
  })

  it('maps keys, flipping left and right for right-to-left paging', () => {
    expect(keyAction('arrowright', 'paged', false)).toBe('next')
    expect(keyAction('arrowleft', 'paged', false)).toBe('prev')
    expect(keyAction('arrowleft', 'paged', true)).toBe('next')
    expect(keyAction('arrowright', 'paged', true)).toBe('prev')
    for (const k of ['arrowdown', 'pagedown', ' ']) expect(keyAction(k, 'paged', true)).toBe('next')
    for (const k of ['arrowup', 'pageup', 'shift+ ']) expect(keyAction(k, 'paged', true)).toBe('prev')
    expect(keyAction('home', 'paged', true)).toBe('first')
    expect(keyAction('end', 'vertical', false)).toBe('last')
    expect(keyAction('+', 'paged', false)).toBe('zoomIn')
    expect(keyAction('-', 'vertical', false)).toBe('zoomOut')
    expect(keyAction('0', 'vertical', false)).toBe('zoomReset')
    expect(keyAction('j', 'paged', false)).toBeNull()
  })

  it('leaves scrolling keys to the browser in vertical and webtoon modes', () => {
    for (const k of ['arrowdown', 'arrowup', 'pagedown', 'pageup', ' ']) expect(keyAction(k, 'vertical', false)).toBeNull()
    for (const k of ['arrowdown', 'arrowup', 'pagedown', 'pageup', ' ']) expect(keyAction(k, 'webtoon', false)).toBeNull()
    expect(keyAction('arrowleft', 'vertical', true)).toBe('prev')
    expect(keyAction('arrowright', 'vertical', true)).toBe('next')
  })

  it('maps tap thirds, flipped for right-to-left', () => {
    expect(tapAction(0.1, false)).toBe('prev')
    expect(tapAction(0.9, false)).toBe('next')
    expect(tapAction(0.5, false)).toBe('chrome')
    expect(tapAction(0.1, true)).toBe('next')
    expect(tapAction(0.9, true)).toBe('prev')
    expect(tapAction(0.5, true)).toBe('chrome')
  })

  it('preloads the next three when scrolling and next plus previous when paged', () => {
    expect(preloadWindow(1, 10, 'vertical')).toEqual([2, 3, 4])
    expect(preloadWindow(9, 10, 'vertical')).toEqual([10])
    expect(preloadWindow(10, 10, 'vertical')).toEqual([])
    expect(preloadWindow(1, 10, 'webtoon')).toEqual([2, 3, 4])
    expect(preloadWindow(9, 10, 'webtoon')).toEqual([10])
    expect(preloadWindow(5, 10, 'paged')).toEqual([6, 4])
    expect(preloadWindow(1, 10, 'paged')).toEqual([2])
    expect(preloadWindow(1, 1, 'paged')).toEqual([])
  })

  it('fetches text for the page in view (and its neighbours when scrolling)', () => {
    expect(textPages(3, 10, 'paged')).toEqual([3])
    expect(textPages(3, 10, 'vertical')).toEqual([3, 4, 2])
    expect(textPages(1, 1, 'vertical')).toEqual([1])
    expect(textPages(3, 10, 'webtoon')).toEqual([3, 4, 2])
  })
})

describe('text overlay', () => {
  it('positions boxes as percentages of the page', () => {
    expect(regionBox({ x: 100, y: 300, w: 200, h: 150 }, 800, 1200)).toEqual({ left: 12.5, top: 25, width: 25, height: 12.5 })
    expect(regionBox({ x: 0, y: 0, w: 1, h: 3 }, 3, 9)).toEqual({ left: 0, top: 0, width: 33.33, height: 33.33 })
  })

  it('clamps boxes to the page and drops empty ones', () => {
    expect(regionBox({ x: -50, y: 1100, w: 200, h: 300 }, 800, 1200)).toEqual({ left: 0, top: 91.67, width: 18.75, height: 8.33 })
    expect(regionBox({ x: 900, y: 0, w: 10, h: 10 }, 800, 1200)).toBeNull()
    expect(regionBox({ x: 10, y: 10, w: 0, h: 10 }, 800, 1200)).toBeNull()
    expect(regionBox({ x: 10, y: 10, w: 10, h: 10 }, null, 1200)).toBeNull()
    expect(regionBox({ x: 10, y: 10, w: 10, h: 10 }, 0, 0)).toBeNull()
  })

  it('lists lines in reading order, falling back to the source text', () => {
    const r = (idx: number, translated_text: string, source_text: string) => ({ idx, x: 0, y: 0, w: 1, h: 1, translated_text, source_text, kind: 'bubble' })
    expect(orderedLines([r(2, 'Two', '二'), r(0, '', '零'), r(1, '  ', '')]).map((l) => [l.idx, l.text])).toEqual([
      [0, '零'],
      [2, 'Two'],
    ])
  })

  it("describes a page's picture with its lines in the text panel's order", () => {
    const r = (idx: number, translated_text: string, source_text = '') => ({ idx, x: 0, y: 0, w: 1, h: 1, translated_text, source_text, kind: 'bubble' })
    const regions = [r(2, 'Run!'), r(0, 'Where are we?'), r(1, '  ')]
    expect(pageAlt(12, { regions })).toBe('Page 12: Where are we? Run!')
    expect(pageAlt(12, { regions })).toBe(`Page 12: ${orderedLines(regions).map((l) => l.text).join(' ')}`)
    expect(pageAlt(3, { regions: [] })).toBe('Page 3, no text')
    expect(pageAlt(3, null)).toBe('Page 3')
    const long = pageAlt(1, { regions: [r(0, 'word '.repeat(2000))] })
    expect(long.length).toBeLessThanOrEqual(PAGE_ALT_MAX)
    expect(long.endsWith('…')).toBe(true)
  })
})

describe('zoom maths', () => {
  it('zooms around a point and keeps it still', () => {
    const z = zoomAt(NO_ZOOM, 2, 100, 50, 400, 600)
    expect(z).toEqual({ scale: 2, x: -100, y: -50 })
    // The point under (100, 50) is still content point (100, 50).
    expect((100 - z.x) / z.scale).toBe(100)
  })

  it('keeps the zoomed image covering its box', () => {
    expect(zoomAt(NO_ZOOM, 2, 0, 0, 400, 600)).toEqual({ scale: 2, x: 0, y: 0 })
    expect(zoomAt(NO_ZOOM, 2, 400, 600, 400, 600)).toEqual({ scale: 2, x: -400, y: -600 })
    expect(clampZoom({ scale: 2, x: 50, y: -9999 }, 400, 600)).toEqual({ scale: 2, x: 0, y: -600 })
    expect(clampZoom({ scale: 9, x: 0, y: 0 }, 400, 600).scale).toBe(4)
    expect(clampZoom({ scale: 0.5, x: -10, y: -10 }, 400, 600)).toEqual(NO_ZOOM)
  })

  it('double-tap toggles between 2x and fit', () => {
    const z = toggleZoomAt(NO_ZOOM, 200, 300, 400, 600)
    expect(z.scale).toBe(2)
    expect(toggleZoomAt(z, 10, 10, 400, 600)).toEqual(NO_ZOOM)
  })
})

describe('inRenderWindow', () => {
  it('keeps the current page and a few each side decoded, nothing further', () => {
    expect([1, 5, 6, 7, 8].map((n) => inRenderWindow(n, 6, 2))).toEqual([false, true, true, true, true])
    expect(inRenderWindow(12, 6, 2)).toBe(false)
    expect(inRenderWindow(100, 1)).toBe(false)
    expect(inRenderWindow(6, 1)).toBe(true)
  })
})

describe('double page', () => {
  const none = () => false

  it('pairs pages with the first alone, or from the start without a cover', () => {
    expect(buildSpreads([1, 2, 3, 4, 5], none, true)).toEqual([[1], [2, 3], [4, 5]])
    expect(buildSpreads([1, 2, 3, 4, 5], none, false)).toEqual([[1, 2], [3, 4], [5]])
    expect(buildSpreads([], none, true)).toEqual([])
  })

  it('shows a wide page alone and pairs around it', () => {
    expect(buildSpreads([1, 2, 3, 4, 5, 6], (n) => n === 3, true)).toEqual([[1], [2], [3], [4, 5], [6]])
    expect(isWidePage({ width: 2000, height: 1400 })).toBe(true)
    expect(isWidePage({ width: 1000, height: 1400 })).toBe(false)
    expect(isWidePage({ width: null, height: null })).toBe(false)
  })

  it('treats a page at least twice as tall as wide as a strip that is never paired', () => {
    expect(isStripPage({ width: 1100, height: 2535 })).toBe(true)
    expect(isStripPage({ width: 1000, height: 1400 })).toBe(false)
    expect(isStripPage({ width: null, height: null })).toBe(false)
  })

  it('pairs only readable pages: a hidden page never joins a spread', () => {
    expect(buildSpreads([1, 3, 4], none, false)).toEqual([[1, 3], [4]])
  })

  it('steps whole spreads and stays put at either end', () => {
    const s = [[1], [2, 3], [4, 5]]
    expect(spreadStep(s, 1, 1)).toBe(2)
    expect(spreadStep(s, 3, 1)).toBe(4)
    expect(spreadStep(s, 3, -1)).toBe(1)
    expect(spreadStep(s, 1, -1)).toBeNull()
    expect(spreadStep(s, 5, 1)).toBeNull()
    expect(spreadIndex(s, 3)).toBe(1)
    expect(spreadIndex(s, 99)).toBe(2)
  })

  it('puts the first page on the right for right-to-left', () => {
    expect(spreadDisplayOrder([2, 3], true)).toEqual([3, 2])
    expect(spreadDisplayOrder([2, 3], false)).toEqual([2, 3])
  })

  it('switches on by itself only for paged reading in a landscape, wide window', () => {
    expect(doubleActive({ mode: 'paged', spread: 'auto' }, true)).toBe(true)
    expect(doubleActive({ mode: 'paged', spread: 'auto' }, false)).toBe(false)
    expect(doubleActive({ mode: 'paged', spread: 'single' }, true)).toBe(false)
    expect(doubleActive({ mode: 'paged', spread: 'double' }, false)).toBe(true)
    expect(doubleActive({ mode: 'vertical', spread: 'double' }, true)).toBe(false)
    // Panel by panel overrides Automatic, not an explicit two pages.
    expect(doubleActive({ mode: 'paged', spread: 'auto' }, true, true)).toBe(false)
    expect(doubleActive({ mode: 'paged', spread: 'double' }, true, true)).toBe(true)
  })

  it('shows both numbers of a spread', () => {
    expect(spreadLabel([3, 4], 20)).toBe('3–4 / 20')
    expect(spreadLabel([3], 20)).toBe('3 / 20')
  })

  it('keeps the double page choices through sanitizing and falls back on bad ones', () => {
    const d = defaultPrefs('manga')
    expect(d.spread).toBe('auto')
    expect(sanitizePrefs({ spread: 'double', coverAlone: false }, d)).toMatchObject({ spread: 'double', coverAlone: false })
    expect(sanitizePrefs({ spread: 'triple', coverAlone: 'no' }, d)).toMatchObject({ spread: 'auto', coverAlone: true })
  })
})

describe('Read translated marks', () => {
  it('keeps the import job id beside the mark, and none when no job was started', () => {
    const s = memoryStorage()
    expect(readTranslatedJob(s, 7)).toBeNull()
    markReadTranslated(s, 7, 'sourceimport_7')
    expect(isReadTranslated(s, 7)).toBe(true)
    expect(readTranslatedJob(s, 7)).toBe('sourceimport_7')
    markReadTranslated(s, 8)
    expect(isReadTranslated(s, 8)).toBe(true)
    expect(readTranslatedJob(s, 8)).toBeNull()
  })

  it('says why an import failed without the error class name', () => {
    expect(importFailureText({ error: 'JobFailed: The chapter is locked.' })).toBe('The chapter is locked.')
    expect(importFailureText({ error: 'Note: the chapter is locked.' })).toBe('Note: the chapter is locked.')
    expect(importFailureText({ error: null })).toBeNull()
  })
})

describe('per-type reading default', () => {
  it('opens a type the way the reader chose, even over the server hint', () => {
    expect(defaultPrefs('manhua', null, 'rtl')).toMatchObject({ mode: 'paged', rtl: true, fit: 'height' })
    expect(defaultPrefs('manga', null, 'long')).toMatchObject({ mode: 'vertical', rtl: false, fit: 'width' })
    expect(defaultPrefs('manhwa', null, 'ltr')).toMatchObject({ mode: 'paged', rtl: false })
    expect(defaultPrefs('manhwa', 'vertical', 'ltr')).toMatchObject({ mode: 'paged', rtl: false })
    expect(defaultPrefs('manga', null, 'auto')).toMatchObject({ mode: 'paged', rtl: true })
  })
  it('reads the choice per type and ignores a bad value', () => {
    const store = { getItem: (k: string) => ({ 'baihe.pref.comic.typeReading.manhua': '"rtl"', 'baihe.pref.comic.typeReading.manga': '"sideways"' } as Record<string, string>)[k] ?? null, setItem: () => {}, removeItem: () => {} }
    expect(readTypeReading(store, 'Manhua')).toBe('rtl')
    expect(readTypeReading(store, 'manga')).toBe('auto')
    expect(readTypeReading(store, 'manhwa')).toBe('auto')
  })
})
