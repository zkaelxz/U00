import { describe, expect, it } from 'vitest'

import { createPreloader } from './usePreloadImages'

type Fake = { src: string; asked: string; cancelled: boolean; decoding: string; fetchPriority: string; onload: (() => void) | null; onerror: (() => void) | null }

function setup() {
  const made: Fake[] = []
  const preloader = createPreloader({
    makeImage: () => {
      let src = ''
      const img = {
        asked: '', cancelled: false, decoding: '', fetchPriority: 'auto', onload: null, onerror: null,
        get src() { return src },
        set src(v: string) { src = v; this.asked = v },
        removeAttribute() { src = ''; this.cancelled = true },
      } as Fake & { removeAttribute: (name: string) => void }
      made.push(img)
      return img as unknown as HTMLImageElement
    },
  })
  const asked = () => made.map((m) => m.asked)
  const of = (url: string) => made.find((m) => m.asked === url)!
  return { preloader, made, asked, of }
}

describe('createPreloader', () => {
  it('starts two at a time, in the order given, at low priority', () => {
    const { preloader, made, asked, of } = setup()
    preloader.want(['c', 'a', 'b', 'd'])
    expect(asked()).toEqual(['c', 'a'])
    expect(made.map((m) => [m.decoding, m.fetchPriority])).toEqual([['async', 'low'], ['async', 'low']])
    of('a').onload!()
    expect(asked()).toEqual(['c', 'a', 'b'])
    of('c').onload!()
    expect(asked()).toEqual(['c', 'a', 'b', 'd'])
  })

  it('cancels a dropped download, never starts a dropped queued one, and refetches nothing', () => {
    const { preloader, asked, of } = setup()
    preloader.want(['a', 'b', 'c'])
    of('a').onload!()
    expect(asked()).toEqual(['a', 'b', 'c'])
    preloader.want(['a', 'c', 'e', 'f'])
    expect(of('b').cancelled).toBe(true)
    expect(of('b').onload).toBeNull()
    expect(of('c').cancelled).toBe(false)
    expect(asked()).toEqual(['a', 'b', 'c', 'e'])
    preloader.want(['c', 'e'])
    of('c').onload!()
    of('e').onload!()
    preloader.want(['c', 'e'])
    expect(asked()).toEqual(['a', 'b', 'c', 'e'])
  })

  it('takes no more than six', () => {
    const { preloader, made, asked } = setup()
    preloader.want(['1', '2', '3', '4', '5', '6', '7', '8'])
    for (let i = 0; i < made.length; i += 1) made[i].onload!()
    expect(asked()).toEqual(['1', '2', '3', '4', '5', '6'])
  })

  it('a failure frees its slot and is not asked for again', () => {
    const { preloader, asked, of } = setup()
    preloader.want(['a', 'b', 'c'])
    of('a').onerror!()
    preloader.want(['a', 'b', 'c'])
    expect(asked()).toEqual(['a', 'b', 'c'])
  })

  it('clear cancels everything in flight and starts nothing more', () => {
    const { preloader, made } = setup()
    preloader.want(['a', 'b', 'c'])
    preloader.clear()
    expect(made.map((m) => m.cancelled)).toEqual([true, true])
    expect(made).toHaveLength(2)
  })
})
