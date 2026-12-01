// How the comic reader looks and answers touches on this device: tap zones, page colour, the page number and keeping the screen on.
// Kept in this browser; a signed-in account also keeps it on the server so a phone and a PC can share it (the server stores the title's reading choices separately).
import { useEffect, useRef } from 'react'

import { putPreferences, type ReaderLookWire } from '../../api/auth'
import { menuUser, useSession } from '../../hooks/useSession'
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

export const DEFAULT_LOOK: ReaderLook = { tapZones: 'thirds', background: null, pageNumber: true, keepAwake: true, brightness: 100, colour: 'none', invertTaps: false, cropBorders: true, trimAds: false }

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

export const lookToWire = (l: ReaderLook): ReaderLookWire => ({
  tap_zones: l.tapZones, background: l.background ?? 'app', page_number: l.pageNumber, keep_awake: l.keepAwake,
  brightness: l.brightness, colour: l.colour, invert_taps: l.invertTaps, crop_borders: l.cropBorders, trim_ads: l.trimAds,
})

export const lookFromWire = (w: ReaderLookWire): ReaderLook => sanitizeLook({
  tapZones: w.tap_zones, background: w.background === 'app' ? null : w.background, pageNumber: w.page_number, keepAwake: w.keep_awake,
  brightness: w.brightness, colour: w.colour, invertTaps: w.invert_taps, cropBorders: w.crop_borders, trimAds: w.trim_ads,
})

// A signed-in account keeps its look on the server so it follows the person to another device; this browser's copy
// stays the fallback (sign-in off, the PC owner, a failed save), and the reader works without the server value.
export function useReaderLook(phone: boolean): { look: ReaderLook; setLook: (next: ReaderLook) => void } {
  const [raw, setRaw] = usePersistedState<unknown>('comic.look', null)
  const session = useSession()
  const account = menuUser(session)
  const saved = session.status === 'ready' ? session.me.preferences?.reader_look : undefined
  // The account's choice wins when it signs in, so a device that has not chosen yet adopts it.
  const savedKey = saved ? JSON.stringify(saved) : ''
  useEffect(() => {
    if (account && saved) setRaw(lookFromWire(saved))
    // An account with no copy yet takes this browser's look, so a choice made before signing in is not lost.
    else if (account && raw) void putPreferences({ reader_look: lookToWire(sanitizeLook(raw)) }).catch(() => {})
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [account?.id, savedKey])
  const look = sanitizeLook(raw)
  // Keep screen on applies on a phone only; the setting itself is not offered elsewhere.
  useKeepAwake(phone && look.keepAwake)
  // A slider fires many changes; only the last is sent, so an older value cannot arrive after a newer one.
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null)
  const pending = useRef<ReaderLook | null>(null)
  const flush = () => {
    if (timer.current) clearTimeout(timer.current)
    timer.current = null
    const next = pending.current
    pending.current = null
    if (next) void putPreferences({ reader_look: lookToWire(next) }).catch(() => {})
  }
  useEffect(() => flush, [])
  const setLook = (next: ReaderLook) => {
    setRaw(next)
    if (!account) return
    pending.current = next
    if (timer.current) clearTimeout(timer.current)
    timer.current = setTimeout(flush, 400)
  }
  return { look, setLook }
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
