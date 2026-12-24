import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import { watchScroll } from './useScrollMemory'

// A small stand-in for the browser: history entries, listeners and frames that run when asked.
function fakeBrowser() {
  const listeners = new Map<string, Set<() => void>>()
  let frames: (() => void)[] = []
  const entries = [{ hash: '#/', state: null as unknown }]
  let at = 0
  const win = {
    scrollY: 0,
    innerHeight: 500,
    height: 2000,
    location: { get hash() { return entries[at].hash } },
    history: {
      scrollRestoration: 'auto',
      get state() { return entries[at].state },
      replaceState(state: unknown) { entries[at].state = state },
    },
    scrollTo: vi.fn((_x: number, y: number) => { win.scrollY = y }),
    addEventListener(type: string, fn: () => void) { (listeners.get(type) ?? listeners.set(type, new Set()).get(type)!).add(fn) },
    removeEventListener(type: string, fn: () => void) { listeners.get(type)?.delete(fn) },
  }
  const fire = (type: string) => [...(listeners.get(type) ?? [])].forEach((fn) => fn())
  vi.stubGlobal('window', win)
  vi.stubGlobal('document', { documentElement: { get scrollHeight() { return win.height } } })
  vi.stubGlobal('requestAnimationFrame', (fn: () => void) => frames.push(fn))
  vi.stubGlobal('cancelAnimationFrame', () => { frames = [] })
  return {
    win,
    fire,
    go(hash: string) { entries.splice(++at, entries.length, { hash, state: null }); fire('popstate') },
    back() { at -= 1; fire('popstate') },
    frame() { const due = frames; frames = []; due.forEach((fn) => fn()) },
  }
}

describe('watchScroll', () => {
  let browser: ReturnType<typeof fakeBrowser>
  let stop: () => void
  beforeEach(() => {
    vi.useFakeTimers()
    browser = fakeBrowser()
    stop = watchScroll()
    browser.win.scrollY = 900
    browser.go('#/drama/1')
  })
  afterEach(() => { stop(); vi.useRealTimers(); vi.unstubAllGlobals() })

  it('leaves a new page alone and restores the old one on Back', () => {
    browser.frame()
    expect(browser.win.scrollTo).not.toHaveBeenCalled()
    browser.win.scrollY = 0
    browser.back()
    browser.frame()
    expect(browser.win.scrollTo).toHaveBeenCalledWith(0, 900)
  })

  it('waits for the page to be tall enough, and gives up after the limit', () => {
    browser.win.height = 600
    browser.back()
    browser.frame()
    expect(browser.win.scrollTo).not.toHaveBeenCalled()
    browser.win.height = 2000
    browser.frame()
    expect(browser.win.scrollTo).toHaveBeenCalledWith(0, 900)

    browser.go('#/drama/1')
    browser.win.scrollTo.mockClear()
    browser.win.height = 600
    browser.back()
    vi.advanceTimersByTime(4000)
    browser.frame()
    browser.win.height = 2000
    browser.frame()
    expect(browser.win.scrollTo).not.toHaveBeenCalled()
  })

  it('stops as soon as the person touches the page', () => {
    browser.win.height = 600
    browser.back()
    browser.fire('wheel')
    browser.win.height = 2000
    browser.frame()
    expect(browser.win.scrollTo).not.toHaveBeenCalled()
  })
})
