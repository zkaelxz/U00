import { describe, expect, it, vi } from 'vitest'

import { createLatestWrite } from './useLatestWrite'

type Settings = { enabled: boolean; frequency: string }
const start: Settings = { enabled: true, frequency: 'daily' }

function held<T>() {
  let resolve!: (v: T) => void
  let reject!: (e: unknown) => void
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej })
  return { promise, resolve, reject }
}
const tick = () => new Promise((r) => setTimeout(r, 0))

async function loaded() {
  let shown = start
  const store = createLatestWrite<Settings>((v) => { shown = v })
  await store.read(async () => start)
  return { store, shown: () => shown }
}

describe('createLatestWrite', () => {
  it('keeps the second of two quick changes when the first fails', async () => {
    const { store, shown } = await loaded()
    const a = held<Settings>()
    const b = held<Settings>()
    const first = store.write({ enabled: false }, () => a.promise)
    const second = store.write({ frequency: 'weekly' }, () => b.promise)
    expect(shown()).toEqual({ enabled: false, frequency: 'weekly' })
    a.reject(new Error('no'))
    await expect(first).rejects.toThrow('no')
    expect(shown()).toEqual({ enabled: true, frequency: 'weekly' })
    b.resolve({ enabled: true, frequency: 'weekly' })
    await second
    expect(shown()).toEqual({ enabled: true, frequency: 'weekly' })
  })

  it('does not roll a field back over a later edit of the same field', async () => {
    const { store, shown } = await loaded()
    const a = held<Settings>()
    const first = store.write({ frequency: 'weekly' }, () => a.promise)
    void store.write({ frequency: 'monthly' }, () => new Promise(() => undefined))
    a.reject(new Error('no'))
    await expect(first).rejects.toThrow()
    expect(shown().frequency).toBe('monthly')
  })

  it('sends the next write only after the first answers, so successes cannot cross', async () => {
    const { store, shown } = await loaded()
    const a = held<Settings>()
    const second = vi.fn(async () => ({ enabled: false, frequency: 'weekly' }))
    void store.write({ enabled: false }, () => a.promise)
    const done = store.write({ frequency: 'weekly' }, second)
    await tick()
    expect(second).not.toHaveBeenCalled()
    a.resolve({ enabled: false, frequency: 'daily' })
    await tick()
    expect(second).toHaveBeenCalledTimes(1)
    await done
    expect(shown()).toEqual({ enabled: false, frequency: 'weekly' })
  })

  it('ignores a read that began before a write and answers after it', async () => {
    const { store, shown } = await loaded()
    const slow = held<Settings>()
    const read = store.read(() => slow.promise)
    await store.write({ enabled: false }, async () => ({ enabled: false, frequency: 'daily' }))
    slow.resolve(start)
    await read
    expect(shown().enabled).toBe(false)
  })
})
