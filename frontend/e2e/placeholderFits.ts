/** How much room an input has left beside its placeholder text, for specs that check the placeholder is not cut. */
import type { Locator } from '@playwright/test'

// An input scrolls its placeholder silently, so compare the text's width with the room inside the box.
export async function placeholderSpare(input: Locator): Promise<number> {
  for (let tries = 0; tries < 5; tries++) {
    const spare = await input.evaluate(async (el: HTMLInputElement) => {
      await document.fonts.ready
      // A window size set just before reaches the hint a frame later.
      await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))
      // Crossing the phone width swaps the toolbar, so this can be the box that has just gone.
      if (!el.isConnected) return null
      const cs = getComputedStyle(el)
      const ctx = document.createElement('canvas').getContext('2d')!
      ctx.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`
      const room = el.clientWidth - parseFloat(cs.paddingLeft) - parseFloat(cs.paddingRight)
      return room - ctx.measureText(el.placeholder).width
    })
    if (spare !== null) return spare
  }
  throw new Error('The search box kept being replaced.')
}
