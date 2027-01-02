import { describe, expect, it, vi } from 'vitest'

import { YouTubeClock, isUnplayableCode, parseYouTubeError } from './youtubeClock'

const info = (i: object) => JSON.stringify({ event: 'infoDelivery', info: i })

describe('YouTubeClock', () => {
  it('carries the time forward between reports while playing, and holds it while paused', () => {
    let t = 0
    const clock = new YouTubeClock(() => undefined, () => t)
    clock.take(info({ currentTime: 10, playerState: 1 }))
    t = 2000
    expect(clock.currentTime).toBeCloseTo(12)
    clock.take(info({ currentTime: 12.5, playerState: 2 }))
    t = 9000
    expect(clock.currentTime).toBe(12.5)
    expect(clock.paused).toBe(true)
  })

  it('says play and pause once per change, loadedmetadata once, and ended', () => {
    const clock = new YouTubeClock(() => undefined, () => 0)
    const seen: string[] = []
    for (const name of ['play', 'pause', 'ended', 'loadedmetadata']) clock.addEventListener(name, () => seen.push(name))
    clock.take(info({ duration: 100, playerState: 3 }))
    clock.take(info({ duration: 100, playerState: 1 }))
    clock.take(info({ playerState: 1 }))
    clock.take(info({ playerState: 2 }))
    clock.take(info({ playerState: 0 }))
    expect(seen).toEqual(['loadedmetadata', 'play', 'pause', 'ended'])
    expect(clock.readyState).toBe(1)
    expect(clock.duration).toBe(100)
  })

  it('sends the player commands for a seek, play, pause and speed once it has played', () => {
    const sent: string[] = []
    const clock = new YouTubeClock((m) => sent.push(m), () => 0)
    clock.take(info({ playerState: 2 }))
    clock.take(info({ playerState: 1 }))
    clock.take(info({ playerState: 2 }))
    clock.currentTime = 42
    void clock.play()
    clock.pause()
    clock.playbackRate = 1.5
    expect(sent.map((m) => JSON.parse(m).func)).toEqual(['seekTo', 'playVideo', 'pauseVideo', 'setPlaybackRate'])
    expect(JSON.parse(sent[0]).args).toEqual([42, true])
    expect(clock.currentTime).toBe(42)
  })

  it('holds a seek before the first play, which the embedded player would take as a play, and sends it with the play', () => {
    const sent: string[] = []
    const clock = new YouTubeClock((m) => sent.push(m), () => 0)
    clock.currentTime = 95
    expect(sent).toEqual([])
    expect(clock.currentTime).toBe(95)
    clock.take(info({ currentTime: 0, playerState: 5 }))
    expect(clock.currentTime).toBe(95)
    void clock.play()
    expect(sent.map((m) => JSON.parse(m).func)).toEqual(['seekTo', 'playVideo'])
    expect(JSON.parse(sent[0]).args).toEqual([95, true])
  })

  it("sends the held seek when the picture is started from the player's own button", () => {
    const sent: string[] = []
    const clock = new YouTubeClock((m) => sent.push(m), () => 0)
    clock.currentTime = 95
    clock.take(info({ currentTime: 0, playerState: 1 }))
    expect(sent.map((m) => JSON.parse(m))).toEqual([expect.objectContaining({ func: 'seekTo', args: [95, true] })])
    clock.take(info({ currentTime: 0.4 }))
    expect(clock.currentTime).toBeCloseTo(95)
  })

  it('ignores a report from before a seek that arrives just after it, then follows the player again', () => {
    let t = 0
    const clock = new YouTubeClock(() => undefined, () => t)
    clock.take(info({ currentTime: 10, playerState: 1 }))
    clock.currentTime = 200
    t = 300
    clock.take(info({ currentTime: 10.5 }))
    expect(clock.currentTime).toBeCloseTo(200.3)
    t = 2000
    clock.take(info({ currentTime: 203 }))
    expect(clock.currentTime).toBeCloseTo(203)
  })

  it('tells a seek to the page once the seek is set', async () => {
    const clock = new YouTubeClock(() => undefined, () => 0)
    const seeked = vi.fn()
    clock.addEventListener('seeked', seeked)
    clock.currentTime = 5
    await Promise.resolve()
    expect(seeked).toHaveBeenCalledTimes(1)
  })
})

describe('player errors', () => {
  it('reads an error code and ignores other messages', () => {
    expect(parseYouTubeError(JSON.stringify({ event: 'onError', info: 150 }))).toBe(150)
    expect(parseYouTubeError(info({ currentTime: 1 }))).toBeNull()
    expect(parseYouTubeError('not json')).toBeNull()
  })

  it('counts removed, private and embedding-off videos as unplayable', () => {
    for (const code of [100, 101, 150, 153]) expect(isUnplayableCode(code)).toBe(true)
    expect(isUnplayableCode(7)).toBe(false)
  })
})
