import { beforeEach, describe, expect, it, vi } from 'vitest'

import { MAX_PHONE_COVERS, phoneCoverSrc, refererOf, resetPhoneCovers } from './phoneCovers'

const entry = (n: number, extra = {}) => ({ source: 'mangaball', url: 'https://site.example/title/x', cover_url: `https://img.example/c${n}.jpg`, phone_cover: true, ...extra })
const win = () => ({ BaiheShell: { registerCovers: vi.fn() }, __baiheSaveKey: 'k' }) as never

beforeEach(resetPhoneCovers)

describe('phoneCoverSrc', () => {
  it('numbers covers in the order seen and tells the app the whole list', () => {
    const w = win()
    expect(phoneCoverSrc(entry(1), w)).toBe('/phone-page/cvmangaball/0')
    expect(phoneCoverSrc(entry(2), w)).toBe('/phone-page/cvmangaball/1')
    expect(phoneCoverSrc(entry(1), w)).toBe('/phone-page/cvmangaball/0')
    const calls = (w as { BaiheShell: { registerCovers: ReturnType<typeof vi.fn> } }).BaiheShell.registerCovers.mock.calls
    expect(calls).toHaveLength(2)
    expect(JSON.parse(calls[1][3])).toEqual(['https://img.example/c1.jpg', 'https://img.example/c2.jpg'])
    expect(calls[1][2]).toBe('https://site.example/')
  })

  it('leaves the PC route for a source without the flag, an old app, or a page link that is not https', () => {
    expect(phoneCoverSrc(entry(1, { phone_cover: false }), win())).toBeNull()
    expect(phoneCoverSrc(entry(1), {} as never)).toBeNull()
    expect(phoneCoverSrc(entry(1, { url: 'http://site.example/x' }), win())).toBeNull()
  })

  it('stops numbering past the limit rather than point at the wrong picture', () => {
    const w = win()
    for (let i = 0; i < MAX_PHONE_COVERS; i++) expect(phoneCoverSrc(entry(i), w)).not.toBeNull()
    expect(phoneCoverSrc(entry(MAX_PHONE_COVERS), w)).toBeNull()
    expect(phoneCoverSrc(entry(0), w)).toBe('/phone-page/cvmangaball/0')
  })

  it('keeps two sources that clean to the same id in one numbered list', () => {
    const w = win()
    expect(phoneCoverSrc(entry(1, { source: 'a-b' }), w)).toBe('/phone-page/cvab/0')
    expect(phoneCoverSrc(entry(2, { source: 'ab' }), w)).toBe('/phone-page/cvab/1')
    expect(phoneCoverSrc(entry(1, { source: 'a-b' }), w)).toBe('/phone-page/cvab/0')
  })

  it('reads the referer as the site origin', () => {
    expect(refererOf('https://a.example/x/y?z=1')).toBe('https://a.example/')
    expect(refererOf('')).toBe('')
  })
})
