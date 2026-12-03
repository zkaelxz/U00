import { useCallback, useId, useState } from 'react'

import { setAdultEnabled, setSourceEnabled, setSourcePace, setWatermarkAuto } from '../../api/sources'
import { Badge } from '../../components/Badge'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Toggle } from '../../components/Toggle'
import { buttonClass } from '../../components/uiClasses'
import type { ExtensionSite, SourceHealth, SourcePace, SourcesSettings, SourceSummary } from '../../types/sources'
import { ManageCard } from './ManageCard'
import { PaceSelect } from './PaceSelect'
import { SiteLink } from './SiteLink'
import { SourceDetail } from './SourceDetail'
import { FAST_NOTE, healthText, healthTone, sortSourcesByKindAndLanguage } from './sourcesFormat'
import { settingsSummary } from './sourcesSettings'

type Props = {
  phone: boolean
  sources: SourceSummary[]
  settings: SourcesSettings | null
  onSource: (s: SourceSummary) => void
  onHealth: (name: string, h: SourceHealth) => void
}

const WATERMARK_HELP =
  "Erases the site's repeating stamp from saved comic pages, only when the same stamp is found on many pages of a chapter. Japanese chapters are never changed.";
const ADULT_HELP =
  'Sends this site\'s own "I\'m an adult" switch with its requests. Off by default; this site only.'

export function SiteState({ light, extensionOnly }: { light: string; extensionOnly?: boolean }) {
  // Old request failures are not news for a site the person reads through the extension.
  if (extensionOnly) return <Badge tone="info">Extension only</Badge>
  return <Badge tone={healthTone(light)}>{healthText(light)}</Badge>
}

/** A site's on/off switch; on a phone card it also gets a visible "On" label. */
function OnToggle({ s, labelled, onChange }: { s: SourceSummary; labelled: boolean; onChange: (on: boolean) => void }) {
  const id = useId()
  const toggle = <Toggle id={id} checked={s.enabled} aria-label={`On: ${s.display_name}`} onChange={onChange} />
  if (!labelled) return toggle
  return (
    <span className="source-on">
      {toggle}
      <label htmlFor={id}>On</label>
    </span>
  )
}

/** The sites: name, state, On switch, Rules and Details. Everything else about a site is behind Details. */
export function SitesTab({ phone, sources, settings, onSource, onHealth }: Props) {
  const [error, setError] = useState<unknown>(null)
  const [open, setOpen] = useState<string | null>(null)

  async function toggle(s: SourceSummary, key: 'enabled' | 'adult_enabled' | 'watermark_auto', value: boolean) {
    setError(null)
    onSource({ ...s, [key]: value }) // optimistic
    try {
      const call = { enabled: setSourceEnabled, adult_enabled: setAdultEnabled, watermark_auto: setWatermarkAuto }[key]
      onSource(await call(s.name, value))
    } catch (e) {
      onSource(s) // roll back
      setError(e)
    }
  }

  async function changePace(s: SourceSummary, pace: SourcePace) {
    setError(null)
    onSource({ ...s, pace }) // optimistic
    try {
      onSource(await setSourcePace(s.name, pace))
    } catch (e) {
      onSource(s) // roll back
      setError(e)
    }
  }

  const signinChanged = useCallback(
    (name: string, has: boolean) => {
      const s = sources.find((x) => x.name === name)
      if (s && s.has_saved_signin !== has) onSource({ ...s, has_saved_signin: has })
    },
    [sources, onSource],
  )
  const extensionChanged = useCallback(
    (name: string, on: boolean) => {
      const s = sources.find((x) => x.name === name)
      if (s && !!s.extension_only !== on) onSource({ ...s, extension_only: on })
    },
    [sources, onSource],
  )

  const detailsButton = (s: SourceSummary) => (
    <button
      type="button"
      className={buttonClass('secondary', 'sm')}
      aria-expanded={open === s.name}
      aria-label={`Details: ${s.display_name}`}
      onClick={() => setOpen(open === s.name ? null : s.name)}
    >
      Details
    </button>
  )
  const nameCell = (s: SourceSummary) => (
    <>
      <strong>{s.display_name}</strong>
      <SiteLink s={s} />
      {s.auth_supported && s.has_saved_signin && <small className="muted source-signed-in"> Signed in</small>}
    </>
  )
  // Sites with no reader: shown with what is known about them, but never searched, counted or switched here.
  const extensionRows = settings?.extension_sites ?? []
  const extensionStatus = (x: ExtensionSite) => [x.extension_only ? 'Extension only' : '', x.screenshot_only ? 'Screenshot only' : ''].filter(Boolean).join(' · ') || 'No reader here'
  const detail = (s: SourceSummary) => (
    <div className="source-detail-wrap">
      {phone && <PaceSelect s={s} onChange={(p) => changePace(s, p)} />}
      {s.supports_adult_toggle && (
        <div className="toggle-list source-adult">
          <Field label="Adult works" help={ADULT_HELP}>
            <Toggle checked={s.adult_enabled} onChange={(on) => toggle(s, 'adult_enabled', on)} />
          </Field>
        </div>
      )}
      <div className="toggle-list source-watermark">
        <Field label="Remove site watermark" help={WATERMARK_HELP}>
          <Toggle checked={s.watermark_auto} onChange={(on) => toggle(s, 'watermark_auto', on)} />
        </Field>
      </div>
      <SourceDetail name={s.name} onHealth={onHealth} onSignin={signinChanged} onExtensionOnly={extensionChanged} />
    </div>
  )

  return (
    <ManageCard tab="sites" card="sites" title="All sites" count={sources.length} summary={settingsSummary(settings, sources)}>
      <p className="muted" data-testid="fast-note">{FAST_NOTE}</p>
      <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ pcOnly: true, serverText: true }} />
      <ul className="source-cards source-grid">
        {sortSourcesByKindAndLanguage(sources).map((s) => (
          <li key={s.name} className={open === s.name ? 'source-open' : undefined}>
            <div className="source-card-line">
              <span>{nameCell(s)}</span>
              <SiteState light={s.health} extensionOnly={s.extension_only} />
            </div>
            <div className="source-card-line source-card-controls">
              <OnToggle s={s} labelled={phone} onChange={(on) => toggle(s, 'enabled', on)} />
              {!phone && <PaceSelect s={s} onChange={(p) => changePace(s, p)} />}
              {detailsButton(s)}
            </div>
            {open === s.name && detail(s)}
          </li>
        ))}
      </ul>
      {extensionRows.length > 0 && (
        <ul className="source-cards source-grid source-ext" aria-label="Not searched or counted here">
          {extensionRows.map((x) => (
            <li key={`ext-${x.host}`} data-testid="extension-site-row">
              <div className="source-card-line">
                <span><strong>{x.name}</strong> <small className="muted">{x.host}</small></span>
                <span className="muted">{extensionStatus(x)}</span>
              </div>
            </li>
          ))}
        </ul>
      )}
    </ManageCard>
  )
}
