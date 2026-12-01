import { describe, expect, it } from 'vitest'

import { tapAction } from './comicLogic'
import { DEFAULT_LOOK, lookFromWire, lookToWire, pageFilter, sanitizeLook } from './readerLook'

describe('tap zones', () => {
  it('thirds turn at the edges and leave the middle for the bars', () => {
    expect(tapAction(0.1, false)).toBe('prev')
    expect(tapAction(0.5, false)).toBe('chrome')
    expect(tapAction(0.9, true)).toBe('prev')
  })

  it('left / right turns everywhere and mirrors for right-to-left', () => {
    expect(tapAction(0.4, false, 'sides')).toBe('prev')
    expect(tapAction(0.6, false, 'sides')).toBe('next')
    expect(tapAction(0.4, true, 'sides')).toBe('next')
  })

  it('off never turns a page', () => {
    expect(tapAction(0.1, false, 'off')).toBe('chrome')
    expect(tapAction(0.9, false, 'off')).toBe('chrome')
  })
})

describe('invert taps and the page filter', () => {
  it('invert swaps the sides and leaves the middle for the bars', () => {
    expect(tapAction(0.1, false, 'thirds', true)).toBe('next')
    expect(tapAction(0.9, false, 'thirds', true)).toBe('prev')
    expect(tapAction(0.5, false, 'thirds', true)).toBe('chrome')
    expect(tapAction(0.4, false, 'sides', true)).toBe('next')
  })

  it('filters only what was changed', () => {
    expect(pageFilter(DEFAULT_LOOK)).toBeUndefined()
    expect(pageFilter({ ...DEFAULT_LOOK, brightness: 60, colour: 'invert' })).toBe('brightness(60%) invert(1)')
    expect(pageFilter({ ...DEFAULT_LOOK, colour: 'grayscale' })).toBe('grayscale(1)')
  })

  it('clamps brightness and refuses unknown colours', () => {
    expect(sanitizeLook({ brightness: 5 }).brightness).toBe(40)
    expect(sanitizeLook({ brightness: 500 }).brightness).toBe(100)
    expect(sanitizeLook({ colour: 'sepia' }).colour).toBe('none')
  })
})

describe('sanitizeLook', () => {
  it('keeps the screen on and trims empty borders unless the reader chose otherwise', () => {
    expect(DEFAULT_LOOK).toMatchObject({ keepAwake: true, cropBorders: true })
    expect(sanitizeLook({ keepAwake: false, cropBorders: false })).toMatchObject({ keepAwake: false, cropBorders: false })
  })
  it('falls back to the defaults for nothing or nonsense', () => {
    expect(sanitizeLook(null)).toEqual(DEFAULT_LOOK)
    expect(sanitizeLook({ tapZones: 'x', background: 'pink', pageNumber: 'no', keepAwake: 1 })).toEqual(DEFAULT_LOOK)
  })

  it('keeps valid choices', () => {
    expect(sanitizeLook({ tapZones: 'sides', background: 'black', pageNumber: false, keepAwake: true }))
      .toEqual({ ...DEFAULT_LOOK, tapZones: 'sides', background: 'black', pageNumber: false, keepAwake: true })
  })
})

describe('the account copy of the look', () => {
  it('round-trips, with "follow the app theme" sent as app and back as null', () => {
    const look = { ...DEFAULT_LOOK, tapZones: 'sides' as const, brightness: 60, trimAds: true }
    expect(lookToWire(look).background).toBe('app')
    expect(lookFromWire(lookToWire(look))).toEqual(look)
    expect(lookFromWire(lookToWire({ ...look, background: 'black' })).background).toBe('black')
  })
  it('fills a field the server does not have yet from the defaults', () => {
    expect(lookFromWire({ brightness: 80 })).toEqual({ ...DEFAULT_LOOK, brightness: 80 })
  })
})
