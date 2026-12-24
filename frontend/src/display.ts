/*
 * Display preferences kept per browser: how wide the page column is, how large the text is and how tight the spacing is.
 * Stored in localStorage and applied as <html data-width data-text data-density data-style>; the default of each removes the
 * attribute so index.css's own values apply. Storage may throw (private window); the page then keeps the defaults.
 * public/boot.js repeats the read before first paint, so keep its keys and values in step with this file.
 */
import { useSyncExternalStore } from 'react'
import { browserStorage } from './hooks/usePersistedState'
import { syncThemeColor } from './theme'

type PageWidth = 'standard' | 'wide' | 'full'
type TextSize = 'small' | 'default' | 'large' | 'larger'
type Density = 'comfortable' | 'compact'
export type Style = 'frost' | 'soft'

export const WIDTH_KEY = 'baihe.width'
export const TEXT_KEY = 'baihe.textSize'
export const DENSITY_KEY = 'baihe.density'
export const STYLE_KEY = 'baihe.style'

export const WIDTH_OPTIONS: { value: PageWidth; label: string }[] = [
  { value: 'standard', label: 'Standard (1440 px)' },
  { value: 'wide', label: 'Wide (1800 px)' },
  { value: 'full', label: 'Full window' },
]
export const TEXT_OPTIONS: { value: TextSize; label: string }[] = [
  { value: 'small', label: 'Small' },
  { value: 'default', label: 'Default' },
  { value: 'large', label: 'Large' },
  { value: 'larger', label: 'Larger' },
]

export const DENSITY_OPTIONS: { value: Density; label: string }[] = [
  { value: 'comfortable', label: 'Comfortable' },
  { value: 'compact', label: 'Compact' },
]

export const STYLE_OPTIONS: { value: Style; label: string }[] = [
  { value: 'frost', label: 'Frost' },
  { value: 'soft', label: 'Soft' },
]

export type Display = { width: PageWidth; text: TextSize; density: Density; style: Style }
type Store = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>

export function parseWidth(raw: unknown): PageWidth {
  return raw === 'wide' || raw === 'full' ? raw : 'standard'
}

export function parseTextSize(raw: unknown): TextSize {
  return raw === 'small' || raw === 'large' || raw === 'larger' ? raw : 'default'
}

export function parseDensity(raw: unknown): Density {
  return raw === 'compact' ? raw : 'comfortable'
}

export function parseStyle(raw: unknown): Style {
  return raw === 'soft' ? raw : 'frost'
}

export function loadDisplay(storage: Store | null = browserStorage()): Display {
  try {
    return { width: parseWidth(storage?.getItem(WIDTH_KEY)), text: parseTextSize(storage?.getItem(TEXT_KEY)), density: parseDensity(storage?.getItem(DENSITY_KEY)), style: parseStyle(storage?.getItem(STYLE_KEY)) }
  } catch {
    return { width: 'standard', text: 'default', density: 'comfortable', style: 'frost' }
  }
}

export function applyDisplay(display: Display, root: HTMLElement | null = globalThis.document?.documentElement ?? null): void {
  if (!root) return
  if (display.width === 'standard') root.removeAttribute('data-width')
  else root.setAttribute('data-width', display.width)
  if (display.text === 'default') root.removeAttribute('data-text')
  else root.setAttribute('data-text', display.text)
  if (display.density === 'comfortable') root.removeAttribute('data-density')
  else root.setAttribute('data-density', display.density)
  if (display.style === 'frost') root.removeAttribute('data-style')
  else root.setAttribute('data-style', display.style)
  syncThemeColor()
}

let current: Display | null = null
const listeners = new Set<() => void>()

function getDisplay(): Display {
  current ??= loadDisplay()
  return current
}

function emit(next: Display): void {
  if (next.width === current?.width && next.text === current?.text && next.density === current?.density && next.style === current?.style) return
  current = next
  listeners.forEach((l) => l())
}

/** Save, apply and announce a change to one or both preferences. */
export function setDisplay(change: Partial<Display>): void {
  const next = { ...getDisplay(), ...change }
  const storage = browserStorage()
  try {
    if (next.width === 'standard') storage?.removeItem(WIDTH_KEY)
    else storage?.setItem(WIDTH_KEY, next.width)
    if (next.text === 'default') storage?.removeItem(TEXT_KEY)
    else storage?.setItem(TEXT_KEY, next.text)
    if (next.density === 'comfortable') storage?.removeItem(DENSITY_KEY)
    else storage?.setItem(DENSITY_KEY, next.density)
    if (next.style === 'frost') storage?.removeItem(STYLE_KEY)
    else storage?.setItem(STYLE_KEY, next.style)
  } catch {
    // Not remembered; it still applies to this page.
  }
  applyDisplay(next)
  emit(next)
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener)
  // Another tab changed a saved choice.
  const onStorage = (e: StorageEvent) => {
    if (e.key !== null && e.key !== WIDTH_KEY && e.key !== TEXT_KEY && e.key !== DENSITY_KEY && e.key !== STYLE_KEY) return
    const next = loadDisplay()
    applyDisplay(next)
    emit(next)
  }
  window.addEventListener('storage', onStorage)
  return () => {
    listeners.delete(listener)
    window.removeEventListener('storage', onStorage)
  }
}

const SERVER_DISPLAY: Display = { width: 'standard', text: 'default', density: 'comfortable', style: 'frost' }

export function useDisplay(): Display {
  return useSyncExternalStore(subscribe, getDisplay, () => SERVER_DISPLAY)
}
