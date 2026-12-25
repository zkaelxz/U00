import { describe, expect, it, vi } from 'vitest'

import { englishFor, leftTextAt } from './leftText'

const box = (key: string, left: number, top: number, width: number, height: number) => ({
  dataset: { leftText: key },
  getBoundingClientRect: () => ({ left, top, width, height, right: left + width, bottom: top + height }),
})
const page = (...boxes: ReturnType<typeof box>[]) => ({ querySelectorAll: () => boxes }) as unknown as HTMLElement

describe('leftTextAt', () => {
  it('finds the box under the tap, the smaller one where two overlap', () => {
    const root = page(box('7:1', 0, 0, 200, 200), box('7:4', 50, 50, 20, 20), box('8:2', 0, 300, 100, 100))
    expect(leftTextAt(root, { x: 60, y: 60 })).toEqual({ pageId: 7, idx: 4 })
    expect(leftTextAt(root, { x: 10, y: 10 })).toEqual({ pageId: 7, idx: 1 })
    expect(leftTextAt(root, { x: 10, y: 350 })).toEqual({ pageId: 8, idx: 2 })
  })
  it('leaves any other tap to the page', () => {
    expect(leftTextAt(page(box('7:1', 0, 0, 50, 50)), { x: 60, y: 60 })).toBeNull()
    expect(leftTextAt(null, { x: 0, y: 0 })).toBeNull()
  })
})

describe('englishFor', () => {
  it('pays for the same words once', async () => {
    const translate = vi.fn(async () => 'Star Hotel')
    await expect(englishFor('星星酒店', 'zh', translate)).resolves.toBe('Star Hotel')
    await expect(englishFor('星星酒店', 'zh', translate)).resolves.toBe('Star Hotel')
    expect(translate).toHaveBeenCalledTimes(1)
  })
  it('asks again after a failure', async () => {
    const translate = vi.fn().mockRejectedValueOnce(new Error('busy')).mockResolvedValueOnce('Boom')
    await expect(englishFor('轰隆', 'zh', translate)).rejects.toThrow('busy')
    await expect(englishFor('轰隆', 'zh', translate)).resolves.toBe('Boom')
  })
})
