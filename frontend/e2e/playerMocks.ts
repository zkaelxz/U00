import { execFileSync } from 'node:child_process'
import path from 'node:path'

import type { Page } from '@playwright/test'
import { e2eLibraryDir } from './e2eLibrary'

// Drama 3 gets a 12 s 16:9 silent webm (written with OpenCV, as review-stage.spec.ts does,
// since CI has no ffmpeg) and three lines: one subtitle line at 0-3 s, four lines at
// 3-6 s, and a gap after. False when OpenCV isn't installed.
const repoRoot = path.resolve(process.cwd(), '..')
const libraryDir = e2eLibraryDir(repoRoot)

export const FOUR_LINES = 'First line of a long subtitle\nSecond line of a long subtitle\nThird line of a long subtitle\nFourth line of a long subtitle'

export function seedVideo(): boolean {
  const code = `import db, os
db.configure_library_dir(${JSON.stringify(libraryDir)})
import cv2, numpy as np
from core import Line
p = os.path.join(db.drama_dir(3), 'e2e.webm')
w = cv2.VideoWriter(p, cv2.VideoWriter_fourcc(*'VP80'), 10, (320, 180))
assert w.isOpened()
for i in range(120):
    w.write(np.full((180, 320, 3), (i * 2) % 255, np.uint8))
w.release()
db.update_drama(3, source_video_filename='e2e.webm')
db.save_lines(3, [
    Line(idx=0, start=0.0, end=3.0, zh='你好', en='Hello there'),
    Line(idx=1, start=3.0, end=6.0, zh='再见', en=${JSON.stringify(FOUR_LINES)}),
    Line(idx=2, start=8.0, end=9.0, zh='', en=''),
])
`
  try {
    execFileSync(process.env.PYTHON ?? 'python', ['-c', code], { cwd: repoRoot })
    return true
  } catch {
    return false
  }
}

export async function currentTime(page: Page): Promise<number> {
  return page.locator('video.review-video').evaluate((v) => (v as HTMLVideoElement).currentTime)
}

export async function seekVideo(page: Page, seconds: number): Promise<void> {
  await page.locator('video.review-video').evaluate((v, t) => {
    ;(v as HTMLVideoElement).currentTime = t
  }, seconds)
}

// Headless Chromium may refuse real full screen, so the API is replaced by a
// stub that records which element was asked and fires fullscreenchange like a browser.
export async function stubFullscreen(page: Page): Promise<void> {
  await page.addInitScript(() => {
    const fs: { current: Element | null } = { current: null }
    const w = window as unknown as { __fsRequests: string[] }
    w.__fsRequests = []
    Object.defineProperty(document, 'fullscreenEnabled', { configurable: true, value: true })
    Object.defineProperty(document, 'fullscreenElement', { configurable: true, get: () => fs.current })
    HTMLElement.prototype.requestFullscreen = function (this: HTMLElement) {
      w.__fsRequests.push(this.dataset.testid ?? this.tagName)
      // What the browser's top layer does to the element's box.
      this.style.cssText = 'position:fixed;inset:0;z-index:9999;width:100vw;height:100vh'
      fs.current = this
      document.dispatchEvent(new Event('fullscreenchange'))
      return Promise.resolve()
    }
    // A browser leaves full screen when the full-screen element is moved or removed; a stub that
    // stayed put would hide a re-parent that ends it on a real phone.
    const append = Node.prototype.appendChild
    Node.prototype.appendChild = function <T extends Node>(this: Node, child: T): T {
      if (fs.current && child.parentNode && child.contains(fs.current)) void document.exitFullscreen()
      return append.call(this, child) as T
    }
    document.exitFullscreen = () => {
      if (fs.current) (fs.current as HTMLElement).style.cssText = ''
      fs.current = null
      document.dispatchEvent(new Event('fullscreenchange'))
      return Promise.resolve()
    }
  })
}

// Silence, so the browser really plays (and, if short, ends) it.
export function silentWav(seconds: number): Buffer {
  const rate = 8000
  const data = Math.round(rate * seconds)
  const b = Buffer.alloc(44 + data)
  b.write('RIFF', 0); b.writeUInt32LE(36 + data, 4); b.write('WAVE', 8)
  b.write('fmt ', 12); b.writeUInt32LE(16, 16); b.writeUInt16LE(1, 20); b.writeUInt16LE(1, 22)
  b.writeUInt32LE(rate, 24); b.writeUInt32LE(rate, 28); b.writeUInt16LE(1, 32); b.writeUInt16LE(8, 34)
  b.write('data', 36); b.writeUInt32LE(data, 40); b.fill(128, 44)
  return b
}
