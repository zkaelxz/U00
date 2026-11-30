/*
 * The Reader's "Aa" panel: theme, font, text size, spacing, width (desktop
 * only), lines per page and spoiler-free. A popover under the Aa button on
 * desktop, a bottom Sheet on phones (where it also holds "Go to" and the
 * reading metrics, passed in as children).
 */
import type { ReactNode } from 'react'

import { Field } from '../../components/Field'
import { Toggle } from '../../components/Toggle'
import { AaControl } from '../../components/AaControl'
import {
  CHAPTER_SIZE,
  FONT_OPTIONS,
  FONT_SIZE,
  SHOW_OPTIONS,
  SPACING_OPTIONS,
  THEME_OPTIONS,
  WIDTH_OPTIONS,
  roundChapterSize,
  type ReaderFont,
  type ReaderPrefs,
  type ReaderShow,
  type ReaderTheme,
} from './readerPrefsStore'

/** Both / English / Original as one segmented control, for the reading bar. */
export function ShowSegment({ value, onChange }: { value: ReaderShow; onChange: (v: ReaderShow) => void }) {
  return (
    <fieldset className="segmented reader-show">
      <legend className="visually-hidden">Show</legend>
      {SHOW_OPTIONS.map(([v, text]) => (
        <label key={v}>
          <input type="radio" name="reader-show" value={v} checked={value === v} onChange={() => onChange(v)} />
          <span>{text}</span>
        </label>
      ))}
    </fieldset>
  )
}

type Props = {
  prefs: ReaderPrefs
  onChange: (next: ReaderPrefs) => void
  phone: boolean
  children?: ReactNode
}

/** `showChoice` adds Both / English / Original where the reading bar has no segment (a phone's sheet, Settings). */
export function PrefsForm({ prefs, onChange, phone, showChoice = phone }: Omit<Props, 'children'> & { showChoice?: boolean }) {
  const set = <K extends keyof ReaderPrefs>(k: K, v: ReaderPrefs[K]) => onChange({ ...prefs, [k]: v })
  const size = (n: number) => set('fontSize', Math.min(FONT_SIZE.max, Math.max(FONT_SIZE.min, n)))
  return (
    <div className="reader-prefs-form">
      <Field label="Theme">
        <select value={prefs.theme} onChange={(e) => set('theme', e.target.value as ReaderTheme)}>
          {THEME_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </Field>
      <Field label="Font">
        <select value={prefs.font} onChange={(e) => set('font', e.target.value as ReaderFont)}>
          {FONT_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </Field>
      <div className="reader-size-row">
        <Field label="Text size" unit="px">
          <input
            type="number"
            min={FONT_SIZE.min}
            max={FONT_SIZE.max}
            defaultValue={prefs.fontSize}
            key={prefs.fontSize}
            onBlur={(e) => {
              const n = Math.round(Number(e.target.value))
              if (Number.isFinite(n) && n !== prefs.fontSize) size(n)
              else e.target.value = String(prefs.fontSize)
            }}
            onKeyDown={(e) => {
              if (e.key === 'Enter') e.currentTarget.blur()
            }}
          />
        </Field>
        <button type="button" aria-label="Smaller text" onClick={() => size(prefs.fontSize - 1)} disabled={prefs.fontSize <= FONT_SIZE.min}>
          −
        </button>
        <button type="button" aria-label="Larger text" onClick={() => size(prefs.fontSize + 1)} disabled={prefs.fontSize >= FONT_SIZE.max}>
          +
        </button>
      </div>
      <Field label="Spacing">
        <select value={prefs.lineHeight} onChange={(e) => set('lineHeight', Number(e.target.value))}>
          {SPACING_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
        </select>
      </Field>
      {!phone && (
        <Field label="Width" help="How wide the text column gets on a large screen.">
          <select value={prefs.maxWidth} onChange={(e) => set('maxWidth', Number(e.target.value))}>
            {WIDTH_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </Field>
      )}
      <Field label="Lines per page" help="10 to 200, in steps of 10. Changing it keeps your place.">
        <input
          type="number"
          min={CHAPTER_SIZE.min}
          max={CHAPTER_SIZE.max}
          step={CHAPTER_SIZE.step}
          defaultValue={prefs.chapterSize}
          key={prefs.chapterSize}
          onBlur={(e) => {
            const n = roundChapterSize(Number(e.target.value))
            if (n !== prefs.chapterSize) set('chapterSize', n)
            else e.target.value = String(n)
          }}
          onKeyDown={(e) => {
            if (e.key === 'Enter') e.currentTarget.blur()
          }}
        />
      </Field>
      <div className="toggle-list">
        <Field label="Pronunciation above words" help="Shows how each word is read above it: pinyin, kana or romanization. Words stay clickable with it off.">
          <Toggle checked={prefs.readings} onChange={(on) => set('readings', on)} />
        </Field>
        <Field
          label="Spoiler-free"
          help="Who is, Explain, relationships and the wiki use lines up to this page. Q&A uses the whole title."
        >
          <Toggle checked={prefs.spoilerFree} onChange={(on) => set('spoilerFree', on)} />
        </Field>
      </div>
      {/* After the switches so the rest of the sheet keeps its place; a PC has the segment in the reading bar. */}
      {showChoice && (
        <Field label="Show" help="Both shows the original beside the English; English or Original shows one side alone.">
          <select value={prefs.show} onChange={(e) => set('show', e.target.value as ReaderShow)}>
            {SHOW_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </Field>
      )}
    </div>
  )
}

export function ReaderPrefsControl({ prefs, onChange, phone, children }: Props) {
  return (
    <AaControl label="Reading settings" phone={phone} sheetExtra={children} closeOnWindowBlur>
      <PrefsForm prefs={prefs} onChange={onChange} phone={phone} />
    </AaControl>
  )
}
