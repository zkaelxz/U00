import { afterAll, describe, expect, it, vi } from 'vitest'

import { installFakeDom, propsOf, type FakeElement } from '../../testDom'

const { doc } = installFakeDom()
vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
Object.assign(window, { setInterval: globalThis.setInterval, clearInterval: globalThis.clearInterval })
const { act, createElement } = await import('react')
const { createRoot } = await import('react-dom/client')
const { SleepTimerCard } = await import('./SleepTimerCard')

afterAll(() => {
  vi.useRealTimers()
  vi.unstubAllGlobals()
})

describe('SleepTimerCard', () => {
  it('pauses a picture playing in YouTube, whose box holds no media element', async () => {
    const pause = vi.fn()
    const container = doc.body.appendChild(doc.createElement('div')) as FakeElement
    const root = createRoot(container as unknown as Element)
    await act(async () => root.render(createElement(SleepTimerCard, {
      boxRef: { current: container as unknown as HTMLElement },
      youtubeClock: { current: { pause } as unknown as HTMLMediaElement },
    })))
    const button = container.find((e) => e.tagName === 'BUTTON' && e.textContent === '15 min')
    await act(async () => propsOf(button).onClick())
    await act(async () => { vi.advanceTimersByTime(15 * 60000 - 500) })
    expect(pause).not.toHaveBeenCalled()
    await act(async () => { vi.advanceTimersByTime(1000) })
    expect(pause).toHaveBeenCalledTimes(1)
    await act(async () => root.unmount())
  })
})
