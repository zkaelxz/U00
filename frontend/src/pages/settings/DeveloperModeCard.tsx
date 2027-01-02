/*
 * Settings > Developer Mode: shows the developer pages and options.
 * PC only: from another device the settings route answers 403 and this card is not rendered.
 */
import { useEffect, useState } from 'react'

import { clearLiveKeep, getDeveloperModeSettings, getLiveKeepUsage, saveDeveloperModeSettings, type DeveloperModeSettings, type DeveloperModeSettingsPatch } from '../../api/developerMode'
import { getPcMode, loadPcMode } from '../../api/pcOnly'
import { buttonClass } from '../../components/uiClasses'
import { Card } from '../../components/Card'
import { Field } from '../../components/Field'
import { Toggle } from '../../components/Toggle'
import { isForbidden, pcOnlyErrorLine } from '../../components/errorMessages'
import { announceDeveloperMode } from '../../hooks/developerMode'

const TITLE = 'Developer Mode'
const DEVELOPER_MODE_HELP =
  'Shows the developer pages and options: Benchmark Lab, the Advanced transcription card and extra options in Timing, Transcribe, Jobs, Sources and Live. Extra timing numbers you saved apply only while it is on. Off by default.'
const KEEP_PAGES_HELP =
  'Keeps the original picture and what the reader found (before and after translation) for each Quick read page, the last 300 pages for 3 days, so a page that came out wrong can be reproduced exactly. Off by default; copies are only on this PC and are not part of any backup.'
const KEEP_LIVE_HELP =
  'Keeps each Live session you start on this PC as a text file: what was heard, the English, the times and the settings, for 7 days (40 sessions, 60 MB at most), so a caption that came out wrong can be found afterwards. Not the sound. Off by default; the files are only on this PC and are not part of any backup. Sessions started by other people are not kept.'

const megabytes = (bytes: number) => (bytes / 1e6).toFixed(1)

export function DeveloperModeCard() {
  // null: loading; 'hidden': another device.
  const [on, setOn] = useState<boolean | null | 'hidden'>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [settings, setSettings] = useState<DeveloperModeSettings | null>(null)
  const [kept, setKept] = useState<{ sessions: number; bytes: number } | null>(null)

  useEffect(() => {
    let live = true
    void loadPcMode().then(() => {
      if (!live) return
      if (getPcMode() === 'remote') return setOn('hidden')
      getDeveloperModeSettings().then(
        (s) => {
          if (!live) return
          setOn(s.developer_mode)
          setSettings(s)
          if (s.developer_mode) void getLiveKeepUsage().then((u) => live && setKept(u), () => undefined)
        },
        (e: unknown) => {
          if (!live) return
          if (isForbidden(e)) setOn('hidden')
          else setError(pcOnlyErrorLine(e))
        },
      )
    })
    return () => {
      live = false
    }
  }, [])

  if (on === 'hidden') return null

  const save = (patch: DeveloperModeSettingsPatch) => {
    setBusy(true)
    setError(null)
    saveDeveloperModeSettings(patch).then(
      (s) => {
        setOn(s.developer_mode)
        setSettings(s)
        setBusy(false)
        if (patch.developer_mode !== undefined) announceDeveloperMode(s.developer_mode)
      },
      (e: unknown) => {
        if (isForbidden(e)) setOn('hidden')
        else setError(pcOnlyErrorLine(e))
        setBusy(false)
      },
    )
  }

  const clearKept = () => {
    setBusy(true)
    setError(null)
    clearLiveKeep().then(
      () => {
        setKept({ sessions: 0, bytes: 0 })
        setBusy(false)
      },
      (e: unknown) => {
        setError(pcOnlyErrorLine(e))
        setBusy(false)
      },
    )
  }

  return (
    <Card title={TITLE} aria-label={TITLE} meta={typeof on === 'boolean' ? (on ? 'On' : 'Off') : undefined}>
      {on === null ? (
        !error && <p className="muted">Loading…</p>
      ) : (
        <div className="setting-list">
          <Field label="Developer Mode" help={DEVELOPER_MODE_HELP}>
            <Toggle checked={on} disabled={busy} onChange={(next) => save({ developer_mode: next })} />
          </Field>
          {on && settings && (
            <Field label="Keep Quick read pages for debugging" help={KEEP_PAGES_HELP}>
              <Toggle checked={settings.quick_read_keep_pages ?? false} disabled={busy} onChange={(next) => save({ quick_read_keep_pages: next })} />
            </Field>
          )}
          {on && settings && (
            <Field label="Keep Live captions for debugging" help={KEEP_LIVE_HELP}>
              <div>
              <Toggle checked={settings.live_keep_captions ?? false} disabled={busy} onChange={(next) => save({ live_keep_captions: next })} />
              {kept !== null && (
                <p className="muted">
                  {kept.sessions === 0 ? 'Nothing kept.' : `${kept.sessions} kept, ${megabytes(kept.bytes)} MB.`}{' '}
                  {kept.sessions > 0 && (
                    <button type="button" className={buttonClass('secondary', 'sm')} disabled={busy} onClick={clearKept}>
                      Delete kept Live captions
                    </button>
                  )}
                </p>
              )}
              </div>
            </Field>
          )}
        </div>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </Card>
  )
}
