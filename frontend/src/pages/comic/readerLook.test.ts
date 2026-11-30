import { describe, expect, it } from 'vitest'

import { tapAction } from './comicLogic'
import { DEFAULT_LOOK, sanitizeLook } from './readerLook'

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

describe('sanitizeLook', () => {
  it('falls back to the defaults for nothing or nonsense', () => {
    expect(sanitizeLook(null)).toEqual(DEFAULT_LOOK)
    expect(sanitizeLook({ tapZones: 'x', background: 'pink', pageNumber: 'no', keepAwake: 1 })).toEqual(DEFAULT_LOOK)
  })

  it('keeps valid choices', () => {
    expect(sanitizeLook({ tapZones: 'sides', background: 'black', pageNumber: false, keepAwake: true }))
      .toEqual({ tapZones: 'sides', background: 'black', pageNumber: false, keepAwake: true })
  })
})
