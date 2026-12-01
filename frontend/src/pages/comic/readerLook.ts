// How the comic reader looks and answers touches on this device: tap zones, page colour, the page number and keeping the screen on.
// Kept in this browser, never in the title's saved view settings (the server stores only the reading choices), so a phone and a PC can differ.
import { useEffect } from 'react'

import { usePersistedState } from '../../hooks/usePersistedState'

export type TapZones = 'thirds' | 'sides' | 'off'
export type ReaderBackground = 'white' | 'grey' | 'black'
export type PageColour = 'none' | 'grayscale' | 'invert'

export const TAP_ZONE_OPTIONS: [TapZones, string][] = [['thirds', 'Thirds'], ['sides', 'Left / right'], ['off', 'Off']]
export const COLOUR_OPTIONS: [PageColour, string][] = [['none', 'None'], ['grayscale', 'Grayscale'], ['invert', 'Invert']]
export const MIN_BRIGHTNESS = 40
export const BACKGROUND_OPTIONS: [ReaderBackground, string][] = [['white', 'White'], ['grey', 'Grey'], ['black', 'Black']]

export interface ReaderLook {
  tapZones: TapZones
  // null follows the app's theme, as the reader did before this choice existed.
  background: ReaderBackground | null
  pageNumber: boolean
  keepAwake: boolean
  // Percent of the page's own brightness, MIN_BRIGHTNESS to 100.
  brightness: number
  colour: PageColour
  // Swaps the left and right tap zones.
  invertTaps: boolean
  // Trims the flat blank margin around each scanned page.
  cropBorders: boolean
  // Trims strips that repeat on most pages of a Japanese chapter (ads, publisher headers).
  trimAds: boolean
}

export const DEFAULT_LOOK: ReaderLook = { tapZones: 'thirds', background: null, pageNumber: true, keepAwake: false, brightness: 100, colour: 'none', invertTaps: false, cropBorders: false, trimAds: false }

export function sanitizeLook(raw: unknown): ReaderLook {
  const r = raw && typeof raw === 'object' ? (raw as Record<string, unknown>) : {}
  const has = <T extends string>(v: unknown, options: [T, string][]): v is T => options.some(([o]) => o === v)
  return {
    tapZones: has(r.tapZones, TAP_ZONE_OPTIONS) ? r.tapZones : DEFAULT_LOOK.tapZones,
    background: has(r.background, BACKGROUND_OPTIONS) ? r.background : null,
    pageNumber: typeof r.pageNumber === 'boolean' ? r.pageNumber : DEFAULT_LOOK.pageNumber,
    keepAwake: typeof r.keepAwake === 'boolean' ? r.keepAwake : DEFAULT_LOOK.keepAwake,
    brightness: typeof r.brightness === 'number' && Number.isFinite(r.brightness) ? Math.min(100, Math.max(MIN_BRIGHTNESS, Math.round(r.brightness))) : DEFAULT_LOOK.brightness,
    colour: has(r.colour, COLOUR_OPTIONS) ? r.colour : DEFAULT_LOOK.colour,
    invertTaps: typeof r.invertTaps === 'boolean' ? r.invertTaps : DEFAULT_LOOK.invertTaps,
    cropBorders: typeof r.cropBorders === 'boolean' ? r.cropBorders : DEFAULT_LOOK.cropBorders,
    trimAds: typeof r.trimAds === 'boolean' ? r.trimAds : DEFAULT_LOOK.trimAds,
  }
}

/** The CSS filter for the pages alone (never the bars), or undefined when nothing is changed. */
export function pageFilter(look: ReaderLook): string | undefined {
  const parts = [
    look.brightness < 100 ? `brightness(${look.brightness}%)` : '',
    look.colour === 'grayscale' ? 'grayscale(1)' : look.colour === 'invert' ? 'invert(1)' : '',
  ].filter(Boolean)
  return parts.length ? parts.join(' ') : undefined
}

// Keep screen on applies on a phone only; the setting itself is not offered elsewhere.
export function useReaderLook(phone: boolean): { look: ReaderLook; setLook: (next: ReaderLook) => void } {
  const [raw, setRaw] = usePersistedState<unknown>('comic.look', null)
  const look = sanitizeLook(raw)
  useKeepAwake(phone && look.keepAwake)
  return { look, setLook: setRaw }
}

/** Holds the screen awake while `on` (where the browser has the Screen Wake Lock); it is released on leaving or hiding the tab. */
export function useKeepAwake(on: boolean) {
  useEffect(() => {
    if (!on || typeof navigator === 'undefined' || !('wakeLock' in navigator)) return undefined
    let lock: WakeLockSentinel | null = null
    let stopped = false
    const take = () => {
      navigator.wakeLock.request('screen').then((l) => {
        if (stopped) void l.release()
        else lock = l
      }, () => {})
    }
    // The browser drops the lock when the tab is hidden, so it is asked for again on return.
    const onVisible = () => { if (document.visibilityState === 'visible') take() }
    take()
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      stopped = true
      document.removeEventListener('visibilitychange', onVisible)
      void lock?.release()
    }
  }, [on])
}
