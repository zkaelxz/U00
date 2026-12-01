import { useCallback, useEffect, useState } from 'react'

import { addPhoneSite, listPhoneSites, removePhoneSite, type PhoneSiteRow } from '../../api/phoneSites'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { buttonClass } from '../../components/uiClasses'
import { ManageCard } from './ManageCard'

const LANGS: [string, string][] = [['en', 'English'], ['ko', 'Korean'], ['ja', 'Japanese'], ['zh', 'Chinese']]

/** The sites only a phone can open, saved once here so every phone lists them in Browse (PC only). */
export function PhoneSitesCard() {
  const [sites, setSites] = useState<PhoneSiteRow[] | null>(null)
  const [name, setName] = useState('')
  const [url, setUrl] = useState('')
  const [lang, setLang] = useState('en')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)

  const load = useCallback(() => { void listPhoneSites().then(setSites, setError) }, [])
  useEffect(load, [load])

  async function run(work: () => Promise<unknown>) {
    setBusy(true)
    setError(null)
    try {
      await work()
      load()
    } catch (e) {
      setError(e)
    } finally {
      setBusy(false)
    }
  }

  const valid = name.trim() !== '' && /^https?:\/\/[^\s/]+/i.test(url.trim())
  return (
    <ManageCard tab="network" card="phone-sites" title="Phone sites" summary={sites && sites.length ? String(sites.length) : 'none'}>
      <div data-testid="sources-phone-sites">
        <p className="muted">Sites that only a phone can open. Save one here and it shows in Browse on every phone. The PC never opens these addresses.</p>
        <ul className="sources-rows">
          {(sites ?? []).map((s) => (
            <li key={s.id}>
              <span>{s.name}</span> <span className="muted">{LANGS.find(([k]) => k === s.lang)?.[1] ?? s.lang}</span>
              <button type="button" className={buttonClass('secondary')} disabled={busy} aria-label={`Remove ${s.name}`} onClick={() => void run(() => removePhoneSite(s.id))}>Remove</button>
            </li>
          ))}
        </ul>
        <Field label="Name"><input value={name} maxLength={60} onChange={(e) => setName(e.target.value)} /></Field>
        <Field label="Address of its Popular or Latest list"><input type="url" spellCheck={false} autoComplete="off" value={url} onChange={(e) => setUrl(e.target.value)} /></Field>
        <Field label="Language">
          <select value={lang} onChange={(e) => setLang(e.target.value)}>
            {LANGS.map(([k, label]) => <option key={k} value={k}>{label}</option>)}
          </select>
        </Field>
        <div className="actions">
          <button
            type="button"
            className={buttonClass('secondary')}
            disabled={busy || !valid}
            onClick={() => void run(async () => { await addPhoneSite({ name: name.trim(), url: url.trim(), lang }); setName(''); setUrl(''); setLang('en') })}
          >
            Save site
          </button>
        </div>
        <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ pcOnly: true, serverText: true }} />
      </div>
    </ManageCard>
  )
}
