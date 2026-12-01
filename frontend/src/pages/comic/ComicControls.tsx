/*
 * Comic viewer controls: the "Aa" view settings (a popover on desktop, a
 * bottom Sheet on phones, like the Reader's) and the pager with its page
 * scrubber. Right-to-left paging mirrors the pager so "forward" is on the left.
 */
import { useEffect, useState, type FormEvent, type ReactNode } from 'react'

import { Sheet } from '../../components/Sheet'

import { Field } from '../../components/Field'
import { AaControl } from '../../components/AaControl'
import { Toggle } from '../../components/Toggle'
import { SCROLL_SPEEDS, type ScrollSpeed } from './useAutoScroll'
import { BACKGROUND_OPTIONS, COLOUR_OPTIONS, MIN_BRIGHTNESS, TAP_ZONE_OPTIONS, type PageColour, type ReaderBackground, type ReaderLook, type TapZones } from './readerLook'
import { LOW_DATA_OPTIONS, type LowDataMode } from './lowData'
import { clampPage, FIT_OPTIONS, MODE_OPTIONS, SPREAD_OPTIONS, type ComicFit, type ComicMode, type ComicPrefs, type SpreadMode } from './comicLogic'

type PrefsProps = {
  prefs: ComicPrefs
  onChange: (next: ComicPrefs) => void
  canTypeset: boolean
  // Phone: Typeset and Text live here too (desktop has them in the bar).
  phone: boolean
  // Vertical view only: the page scrolls by itself. Left out where a reader has no auto-scroll.
  autoScroll?: { speed: ScrollSpeed; onChange: (speed: ScrollSpeed) => void }
  // Per-device low-data choice (absent where the page doesn't offer it).
  lowData?: LowDataMode
  onLowData?: (m: LowDataMode) => void
  // Panel by panel (left out where a reader has no panel data).
  panels?: { on: boolean; onChange: (on: boolean) => void }
  // This device's touch and page-colour choices (left out where a reader keeps none).
  look?: ReaderLook
  onLook?: (next: ReaderLook) => void
  // Ad-strip trimming is offered for Japanese titles only.
  japanese?: boolean
}

function ViewForm({ prefs, onChange, canTypeset, phone, autoScroll, lowData, onLowData, panels, look, onLook, japanese }: PrefsProps) {
  const set = <K extends keyof ComicPrefs>(k: K, v: ComicPrefs[K]) => onChange({ ...prefs, [k]: v })
  const mode = (
    <Field label="Reading mode" help="Vertical scroll stacks the pages. One page at a time turns pages with taps, arrows or the pager.">
      <select
        value={prefs.mode}
        onChange={(e) => {
          const m = e.target.value as ComicMode
          onChange({ ...prefs, mode: m, fit: m === 'paged' ? 'height' : 'width' })
        }}
      >
        {MODE_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
    </Field>
  )
  const fit = (
    <Field label="Fit">
      <select value={prefs.fit} onChange={(e) => set('fit', e.target.value as ComicFit)}>
        {FIT_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
    </Field>
  )
  const scroll = prefs.mode === 'vertical' && autoScroll && (
    <Field label="Auto-scroll" help="The page scrolls down by itself. Touching or scrolling the page stops it.">
      <select value={autoScroll.speed} onChange={(e) => autoScroll.onChange(e.target.value as ScrollSpeed)}>
        {SCROLL_SPEEDS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
    </Field>
  )
  const spread = prefs.mode === 'paged' && (
    <Field label="Double page" help="Show two pages side by side. A page that is already wide, or a tall strip, is shown alone.">
      <select value={prefs.spread} onChange={(e) => set('spread', e.target.value as SpreadMode)}>
        {SPREAD_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
    </Field>
  )
  const low = lowData && onLowData && (
    <Field label="Low data" help="Smaller, more compressed pages. Auto uses them on mobile data or when your browser's data saver is on. Applies to this device only.">
      <select value={lowData} onChange={(e) => onLowData(e.target.value as LowDataMode)}>
        {LOW_DATA_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
    </Field>
  )
  const taps = look && onLook && (
    <>
      <Field label="Tap zones" help="Where a tap turns the page. The middle of the page still shows or hides the bars with Thirds. Applies to this device only.">
        <select value={look.tapZones} onChange={(e) => onLook({ ...look, tapZones: e.target.value as TapZones })}>
          {TAP_ZONE_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </Field>
      <Field label="Invert taps" help="Swaps the left and right tap zones, for a hand that reaches the other side. Applies to this device only.">
        <input type="checkbox" checked={look.invertTaps} onChange={(e) => onLook({ ...look, invertTaps: e.target.checked })} />
      </Field>
    </>
  )
  const filters = look && onLook && (
    <>
      <Field label="Brightness" help="Dims the pages, not the bars, for reading in the dark. Applies to this device only.">
        <input type="range" min={MIN_BRIGHTNESS} max={100} step={5} value={look.brightness} onChange={(e) => onLook({ ...look, brightness: Number(e.target.value) })} />
      </Field>
      <Field label="Colour filter" help="Shows the pages in grayscale or with inverted colours. Applies to this device only.">
        <select value={look.colour} onChange={(e) => onLook({ ...look, colour: e.target.value as PageColour })}>
          {COLOUR_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </Field>
    </>
  )
  const background = look && onLook && (
    <Field label="Background" help="The colour behind the pages. Follow theme keeps the app's own colours. Applies to this device only.">
      <select value={look.background ?? 'theme'} onChange={(e) => onLook({ ...look, background: e.target.value === 'theme' ? null : (e.target.value as ReaderBackground) })}>
        <option value="theme">Follow theme</option>
        {BACKGROUND_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
    </Field>
  )
  const pageNumber = look && onLook && (
    <Field label="Show page number" help="The small page count that appears when the page changes.">
      <input type="checkbox" checked={look.pageNumber} onChange={(e) => onLook({ ...look, pageNumber: e.target.checked })} />
    </Field>
  )
  const crop = look && onLook && (
    <Field label="Crop borders" help="Trims the blank margin around each page so the art fills the screen. Pages without a flat border stay whole. Applies to this device only.">
      <input type="checkbox" checked={look.cropBorders} onChange={(e) => onLook({ ...look, cropBorders: e.target.checked })} />
    </Field>
  )
  const ads = look && onLook && japanese && (
    <Field label="Trim ad strips" help="Trims a strip along the top, bottom or sides where the same marks repeat on several pages of a chapter, such as an ad or publisher header, and a wide title strip along an edge of a page. A page where text reaches the strip stays whole. Applies to this device only.">
      <input type="checkbox" checked={look.trimAds} onChange={(e) => onLook({ ...look, trimAds: e.target.checked })} />
    </Field>
  )
  const awake = look && onLook && phone && (
    <Field label="Keep screen on" help="Stops the screen turning off while you read, where the browser allows it.">
      <input type="checkbox" checked={look.keepAwake} onChange={(e) => onLook({ ...look, keepAwake: e.target.checked })} />
    </Field>
  )
  const panelBy = prefs.mode === 'paged' && panels && (
    <Field
      label="Panel by panel"
      help={
        panels.on && prefs.spread === 'double'
          ? 'Double page is set to always two pages, so pages show whole in pairs. Set it to Automatic to read panel by panel.'
          : 'Each tap zooms to the next panel, then turns the page. One page shows at a time; a page without clear panel borders shows whole.'
      }
    >
      <Toggle checked={panels.on} onChange={panels.onChange} />
    </Field>
  )
  const coverAlone = prefs.mode === 'paged' && prefs.spread !== 'single' && (
    <Field label="First page alone" help="Show the first page by itself, like a book cover, so the pairs after it line up.">
      <input type="checkbox" checked={prefs.coverAlone} onChange={(e) => set('coverAlone', e.target.checked)} />
    </Field>
  )
  const rtl = prefs.mode === 'paged' && (
    <Field label="Right to left" help="For manga: the left side of the page and the left arrow go forward.">
      <input type="checkbox" checked={prefs.rtl} onChange={(e) => set('rtl', e.target.checked)} />
    </Field>
  )
  const typeset = phone && (
    <Field label="Typeset pages" help={canTypeset ? 'Show the typeset (translated) image where a page has one.' : 'No page has been typeset yet.'}>
      <input type="checkbox" checked={prefs.typeset && canTypeset} disabled={!canTypeset} onChange={(e) => set('typeset', e.target.checked)} />
    </Field>
  )
  const boxes = phone && (
    <Field label="Text boxes" help="Number the text boxes on each page. Tap Text at the bottom to read the lines.">
      <input type="checkbox" checked={prefs.text} onChange={(e) => set('text', e.target.checked)} />
    </Field>
  )
  if (phone) {
    // Grouped like the reader mock; the Mode and Filters buttons jump to a group by its id.
    return (
      <div className="reader-prefs-form reader-prefs-grouped">
        <section id="reader-sec-reading" aria-label="Reading">
          <h3>Reading</h3>
          {mode}{fit}{scroll}{spread}{panelBy}{coverAlone}{rtl}{low}
        </section>
        <section id="reader-sec-touch" aria-label="Touch">
          <h3>Touch</h3>
          {taps}
        </section>
        <section id="reader-sec-look" aria-label="Look">
          <h3>Look</h3>
          {background}{pageNumber}{awake}{crop}{ads}
        </section>
        <section id="reader-sec-filters" aria-label="Filters">
          <h3>Filters</h3>
          {filters}
        </section>
        <section id="reader-sec-text" aria-label="Translated text">
          <h3>Translated text</h3>
          {typeset}{boxes}
        </section>
      </div>
    )
  }
  return (
    <div className="reader-prefs-form">
      {mode}{fit}{scroll}{spread}{low}{taps}{filters}{background}
      <div className="toggle-list">
        {pageNumber}{crop}{ads}{awake}{panelBy}{coverAlone}{rtl}{typeset}{boxes}
      </div>
    </div>
  )
}

/** The phone reader's settings sheet, opened by the Mode, Filters and Settings buttons; `section` scrolls to a group. */
export function ComicPhoneSettings({ open, onClose, section, children, ...props }: PrefsProps & { open: boolean; onClose: () => void; section: string | null; children?: ReactNode }) {
  useEffect(() => {
    if (!open) return
    const el = section ? document.getElementById(`reader-sec-${section}`) : null
    el?.scrollIntoView({ block: 'start' })
  }, [open, section])
  return (
    <Sheet open={open} title="Reader settings" className="sheet-reader" onClose={onClose}>
      <p className="muted reader-sheet-note">Saved for this title</p>
      <ViewForm {...props} />
      {children}
    </Sheet>
  )
}

export function ComicViewControl({ children, ...props }: PrefsProps & { children?: ReactNode }) {
  return (
    <AaControl label="View settings" phone={props.phone} sheetExtra={children}>
      <ViewForm {...props} />
    </AaControl>
  )
}

export function ComicPager({ page, count, rtl, onGo, onStep, compact = false, loading = false, label }: {
  page: number
  // Previous/next turn this (a whole spread) instead of moving to the neighbouring page number.
  onStep?: (dir: 1 | -1) => void
  // Replaces "Page n of N" (a spread shows both numbers).
  label?: string
  count: number
  // Pages not loaded yet: a disabled pager that takes the loaded pager's space.
  loading?: boolean
  // Mirror the pager (forward on the left), for right-to-left paging.
  rtl: boolean
  onGo: (n: number) => void
  // Phone bottom bar: no text label (the top bar shows n / N).
  compact?: boolean
}) {
  const prev = (
    <button key="prev" type="button" aria-label="Previous page" disabled={loading || page <= 1} onClick={() => (onStep ? onStep(-1) : onGo(page - 1))}>
      {rtl ? '›' : '‹'}
    </button>
  )
  const next = (
    <button key="next" type="button" aria-label="Next page" disabled={loading || page >= count} onClick={() => (onStep ? onStep(1) : onGo(page + 1))}>
      {rtl ? '‹' : '›'}
    </button>
  )
  return (
    <nav className="comic-pager" aria-label="Pages">
      {rtl ? next : prev}
      <input
        className="comic-scrubber"
        type="range"
        min={1}
        max={Math.max(1, count)}
        step={1}
        value={page}
        dir={rtl ? 'rtl' : 'ltr'}
        aria-label="Page"
        aria-valuetext={`Page ${page} of ${count}`}
        disabled={loading || count <= 1}
        onChange={(e) => onGo(Number(e.target.value))}
      />
      {rtl ? prev : next}
      {!compact && (
        <span className="comic-page-label" data-testid="comic-page-label" aria-live="polite">
          {loading ? 'Page - of -' : (label ?? `Page ${page} of ${count}`)}
        </span>
      )}
    </nav>
  )
}

export function ComicGoTo({ count, onGo }: { count: number; onGo: (n: number) => void }) {
  const [value, setValue] = useState('')
  const submit = (e: FormEvent) => {
    e.preventDefault()
    const n = Number(value)
    if (Number.isFinite(n) && n >= 1) onGo(clampPage(n, count))
    setValue('')
  }
  return (
    <form className="reader-goto" onSubmit={submit}>
      <Field label="Go to page">
        <input
          type="number"
          min={1}
          max={count}
          inputMode="numeric"
          enterKeyHint="go"
          autoComplete="off"
          placeholder="Page"
          value={value}
          onChange={(e) => setValue(e.target.value)}
        />
      </Field>
      <button type="submit" disabled={!value}>Go</button>
    </form>
  )
}
