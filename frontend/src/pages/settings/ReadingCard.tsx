/*
 * Settings > Reading: the novel reader's choices, the comic reader's per-device choices and the library update settings, reachable
 * without opening a book. They are the same stored settings the readers use, so a change here shows in the reader and the other way round.
 */
import { useState } from 'react'

import { Card } from '../../components/Card'
import { Field } from '../../components/Field'
import { browserStorage, usePersistedState } from '../../hooks/usePersistedState'
import { TYPE_READING_OPTIONS, typeReadingKey, type TypeReading } from '../comic/comicLogic'
import { LOW_DATA_OPTIONS, useLowData, type LowDataMode } from '../comic/lowData'
import { BACKGROUND_OPTIONS, TAP_ZONE_OPTIONS, useReaderLook, type ReaderBackground, type TapZones } from '../comic/readerLook'
import { PrefsForm } from '../reader/ReaderPrefs'
import { loadPrefs, savePrefs, type ReaderPrefs } from '../reader/readerPrefsStore'
import { AutoImportLine } from '../sources/AutoImportLine'
import { routeHref } from '../../router'

const COMIC_TYPES: [string, string][] = [['manhua', 'Manhua (Chinese)'], ['manhwa', 'Manhwa (Korean)'], ['manga', 'Manga (Japanese)']]

function TypeReadingRow({ type, label }: { type: string; label: string }) {
  const [value, setValue] = usePersistedState<TypeReading>(typeReadingKey(type), 'auto')
  return (
    <Field label={`${label} opens as`} help="Used for a title of this type until you change its reading mode in the reader. Built-in is the usual choice: manga as pages right to left, the others as a long strip.">
      <select value={value} onChange={(e) => setValue(e.target.value as TypeReading)}>
        {TYPE_READING_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
      </select>
    </Field>
  )
}

export function ReadingCard() {
  const [prefs, setPrefsState] = useState<ReaderPrefs>(() => loadPrefs(browserStorage()))
  const setPrefs = (next: ReaderPrefs) => {
    setPrefsState(next)
    savePrefs(browserStorage(), next)
  }
  const { look, setLook } = useReaderLook(false)
  const lowData = useLowData()
  return (
    <Card title="Reading" meta="This browser only" aria-label="Reading">
      <h3 className="source-subhead">Novels</h3>
      <div className="setting-list setting-list-flat">
        <PrefsForm prefs={prefs} onChange={setPrefs} phone={false} showChoice />
      </div>
      <h3 className="source-subhead">Comics</h3>
      <div className="setting-list">
        {COMIC_TYPES.map(([type, label]) => <TypeReadingRow key={type} type={type} label={label} />)}
        <Field label="Tap zones" help="Where a tap turns the page. Applies to the comic reader on this device.">
          <select value={look.tapZones} onChange={(e) => setLook({ ...look, tapZones: e.target.value as TapZones })}>
            {TAP_ZONE_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </Field>
        <Field label="Background" help="The colour behind the pages. Follow theme keeps the app's own colours.">
          <select value={look.background ?? 'theme'} onChange={(e) => setLook({ ...look, background: e.target.value === 'theme' ? null : (e.target.value as ReaderBackground) })}>
            <option value="theme">Follow theme</option>
            {BACKGROUND_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </Field>
        <Field label="Show page number" help="The small page count that appears when the page changes.">
          <input type="checkbox" checked={look.pageNumber} onChange={(e) => setLook({ ...look, pageNumber: e.target.checked })} />
        </Field>
        <Field label="Keep screen on" help="On a phone, stops the screen turning off while you read, where the browser allows it.">
          <input type="checkbox" checked={look.keepAwake} onChange={(e) => setLook({ ...look, keepAwake: e.target.checked })} />
        </Field>
        <Field label="Low data" help="Smaller, more compressed pages. Auto uses them on mobile data or when your browser's data saver is on.">
          <select value={lowData.mode} onChange={(e) => lowData.setMode(e.target.value as LowDataMode)}>
            {LOW_DATA_OPTIONS.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
          </select>
        </Field>
      </div>
      <p className="muted">Reading mode, fit, double page and the other per-series choices are in each comic's View settings.</p>
      <h3 className="source-subhead">Library updates</h3>
      <AutoImportLine />
      <p className="muted">
        <a href={routeHref({ name: 'sources-manage' })}>Sites: turn sites on or off, pace, sign-in</a>
        {' · '}
        <a href={routeHref({ name: 'library-tools', tab: 'storage' })}>Save folder and saved manga</a>
      </p>
    </Card>
  )
}
