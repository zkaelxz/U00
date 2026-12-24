/** How much room an input has left beside its placeholder text, for specs that check the placeholder is not cut. */
import type { Locator } from '@playwright/test'

// An input scrolls its placeholder silently, so compare the text's width with the room inside the box.
export function placeholderSpare(input: Locator): Promise<number> {
  return input.evaluate(async (el: HTMLInputElement) => {
    await document.fonts.ready
    // A window size set just before reaches the hint a frame later.
    await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))
    const cs = getComputedStyle(el)
    const ctx = document.createElement('canvas').getContext('2d')!
    ctx.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`
    const room = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight)
    return room - ctx.measureText(el.placeholder).width
  })
}
