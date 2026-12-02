import { useCallback, useEffect, useState } from 'react'

import { addPhoneSite, exportPhoneSetup, importPhoneSetup, listPhoneSites, removePhoneSite, type PhoneSetupFile, type PhoneSetupResult, type PhoneSiteRow } from '../../api/phoneSites'
import { downloadText } from '../../components/downloadBlob'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { buttonClass } from '../../components/uiClasses'
import { ManageCard } from './ManageCard'

const LANGS: [string, string][] = [['en', 'English'], ['ko', 'Korean'], ['ja', 'Japanese'], ['zh', 'Chinese']]

/** The sites only a phone can open, saved once here so every phone lists them in Browse (PC only). */
export function PhoneSitesCard() {
  const [sites, setSites] = useState<PhoneSiteRow[] | null>(null)
  const [name, setName] = useState('')
  const [popular, setPopular] = useState('')
  const [latest, setLatest] = useState('')
  const [replace, setReplace] = useState(false)
  const [imported, setImported] = useState<PhoneSetupResult | null>(null)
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

  const isAddress = (v: string) => /^https?:\/\/[^\s/]+/i.test(v.trim())
  const valid = name.trim() !== '' && (popular.trim() !== '' || latest.trim() !== '') && (popular.trim() === '' || isAddress(popular)) && (latest.trim() === '' || isAddress(latest))

  async function importFile(file: File) {
    setImported(null)
    let parsed: PhoneSetupFile
    try {
      parsed = JSON.parse(await file.text()) as PhoneSetupFile
    } catch {
      setError(new Error('That file is not a Baihe setup file.'))
      return
    }
    await run(async () => { setImported(await importPhoneSetup(parsed, replace)) })
  }
  return (
    <ManageCard tab="network" card="phone-sites" title="Phone sites" summary={sites && sites.length ? String(sites.length) : 'none'}>
      <div data-testid="sources-phone-sites">
        <p className="muted">Sites that only a phone can open. Save one here and it shows in Browse on every phone. The PC never opens these addresses.</p>
        <ul className="sources-rows">
          {(sites ?? []).map((s) => (
            <li key={s.id}>
              <span>{s.name}</span> <span className="muted">{LANGS.find(([k]) => k === s.lang)?.[1] ?? s.lang} · {[s.popular_url && 'Popular', s.latest_url && 'Latest'].filter(Boolean).join(' + ')}</span>
              <button type="button" className={buttonClass('secondary')} disabled={busy} aria-label={`Remove ${s.name}`} onClick={() => void run(() => removePhoneSite(s.id))}>Remove</button>
            </li>
          ))}
        </ul>
        <Field label="Name"><input value={name} maxLength={60} onChange={(e) => setName(e.target.value)} /></Field>
        <Field label="Address of its Popular list"><input type="url" spellCheck={false} autoComplete="off" value={popular} onChange={(e) => setPopular(e.target.value)} /></Field>
        <Field label="Address of its Latest list"><input type="url" spellCheck={false} autoComplete="off" value={latest} onChange={(e) => setLatest(e.target.value)} /></Field>
        <p className="muted">Fill in one or both. Browse on a phone shows a Popular and a Latest tab for the lists you give.</p>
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
            onClick={() => void run(async () => { await addPhoneSite({ name: name.trim(), popular_url: popular.trim(), latest_url: latest.trim(), lang }); setName(''); setPopular(''); setLatest(''); setLang('en') })}
          >
            Save site
          </button>
        </div>
        <h3 className="subhead">Save or load your setup</h3>
        <p className="muted">One file holds these phone sites and the sites allowed from away, so a new install needs one import instead of typing each one. The file stays on your PC; it lists your own addresses, so keep it private.</p>
        <label className="check"><input type="checkbox" checked={replace} onChange={(e) => setReplace(e.target.checked)} /> Replace what is saved (otherwise the file is added to it)</label>
        <div className="actions">
          <button type="button" className={buttonClass('secondary')} disabled={busy} onClick={() => void run(async () => {
            downloadText(JSON.stringify(await exportPhoneSetup(), null, 2), 'baihe-phone-setup.json', 'application/json')
          })}>Export setup</button>
          <label className={buttonClass('secondary')}>
            Import setup…
            <input type="file" accept="application/json,.json" hidden disabled={busy} onChange={(e) => { const f = e.target.files?.[0]; e.target.value = ''; if (f) void importFile(f) }} />
          </label>
        </div>
        {imported && <p role="status" data-testid="phone-setup-result">Added {imported.sites_added} phone site{imported.sites_added === 1 ? '' : 's'} (skipped {imported.sites_skipped} already saved) and {imported.hosts_added} allowed site{imported.hosts_added === 1 ? '' : 's'}.</p>}
        <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ pcOnly: true, serverText: true }} />
      </div>
    </ManageCard>
  )
}
