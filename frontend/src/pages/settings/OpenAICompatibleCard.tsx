/*
 * Settings > OpenAI-compatible server: the address, key and model of one server with OpenAI's API,
 * hosted or on the home network. PC only. The address comes first because the key belongs to it (another
 * server's address removes the key) and the model list is read from it. Nothing is sent to the server
 * until List models or Test connection is pressed.
 */
import { useId, useState, type FormEvent, type ReactNode } from 'react'

import { listCompatibleModels, testEngine } from '../../api/engineRouting'
import { clearEndpointUrl, getSettings, setEndpointUrl, updatePreferences } from '../../api/settings'
import { Badge } from '../../components/Badge'
import { Card } from '../../components/Card'
import { ConfirmButton } from '../../components/ConfirmButton'
import { Field } from '../../components/Field'
import { buttonClass } from '../../components/uiClasses'
import { engineLabel } from '../../labels'
import type { CompatibleModelList } from '../../types/engineRouting'
import type { SettingsOverview } from '../../types/settings'
import { SettingsKeyForm } from '../SettingsKeyForm'
import {
  addressSavedNote, checkAddress, COMPATIBLE_ADDRESS, COMPATIBLE_ENGINE, compatibleError, compatibleServer, costNote,
  isUnencrypted, isUnlisted, modelListNote, serverSummary, type CompatibleServer,
} from './openaiCompatible'

const TITLE = 'OpenAI-compatible server'

type OnSettings = (s: SettingsOverview | ((cur: SettingsOverview) => SettingsOverview)) => void
type PartProps = { server: CompatibleServer; onSettings: OnSettings }

/** One call at a time, with its result or its error in words. */
function useCall() {
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const run = async (call: () => Promise<string | null>) => {
    setBusy(true)
    setNote(null)
    setError(null)
    try {
      setNote(await call())
    } catch (e) {
      setError(compatibleError(e))
    } finally {
      setBusy(false)
    }
  }
  return { busy, note, error, setError, setNote, run }
}

export function OpenAICompatibleCard({ settings, onSettings }: { settings: SettingsOverview; onSettings: OnSettings }) {
  const server = compatibleServer(settings)
  const [keySaves, setKeySaves] = useState(0)
  return (
    <Card title={TITLE} meta={serverSummary(server)} aria-label={TITLE}>
      <p className="settings-note">
        For any service or program with OpenAI's API, such as OpenRouter, LM Studio, vLLM or a llama.cpp server.
        Once it is set up, pick {engineLabel(COMPATIBLE_ENGINE)} wherever you choose an engine.
      </p>
      <ul className="status-list" aria-label={`${TITLE} setup`}>
        <AddressRow server={server} onSettings={onSettings} />
        {/* Another address is another server, so what was saved, listed or tested for the last one is dropped. */}
        {server.address && (
          <KeyRow key={`key ${server.address}`} server={server} onSettings={onSettings} onSaved={() => setKeySaves((n) => n + 1)} />
        )}
        {server.address && <ModelRow key={`model ${server.address}`} server={server} keySaves={keySaves} onSettings={onSettings} />}
      </ul>
      {server.address && <TestRow key={`${server.address} ${server.model} ${keySaves}`} server={server} onTested={() => onSettings((cur) => cur)} />}
    </Card>
  )
}

function Warning({ children }: { children: ReactNode }) {
  return <p className="settings-note"><span className="warn">{children}</span></p>
}

function AddressRow({ server, onSettings }: PartProps) {
  const [draft, setDraft] = useState(server.address ?? '')
  const call = useCall()
  const changed = draft.trim() !== (server.address ?? '')

  // Free or paid and the key both follow the address, so the whole overview is read again.
  const refresh = async () => {
    const next = await getSettings()
    onSettings(next)
    setDraft(compatibleServer(next).address ?? '')
  }
  const save = (e: FormEvent) => {
    e.preventDefault()
    const problem = checkAddress(draft)
    if (problem) return call.setError(problem)
    void call.run(async () => {
      const saved = await setEndpointUrl(COMPATIBLE_ADDRESS, draft.trim())
      await refresh()
      return addressSavedNote(saved.key_removed)
    })
  }
  const remove = () =>
    void call.run(async () => {
      const cleared = await clearEndpointUrl(COMPATIBLE_ADDRESS)
      await refresh()
      if (cleared.configured) return 'Removed from .env, but a system environment variable still sets it.'
      return cleared.key_removed ? 'Removed, with its key.' : 'Removed.'
    })

  return (
    <li>
      <div className="status-row">
        <span className="status-row-name">Server</span>
        {server.free === null
          ? <Badge tone="neutral">Not set</Badge>
          : <Badge tone={server.free ? 'ok' : 'neutral'}>{server.free ? 'Free' : 'Paid'}</Badge>}
      </div>
      <form className="status-form" onSubmit={save} noValidate>
        <Field
          label="Server address"
          error={call.error}
          help="The base address from the service's or program's own page. Most end in /v1. For a server on your home network, use its IP address, such as http://192.168.1.20:8000/v1: a name always counts as a paid service on the internet. Changing to another server removes the saved key."
        >
          <input
            type="url"
            inputMode="url"
            autoComplete="off"
            spellCheck={false}
            value={draft}
            maxLength={300}
            placeholder="http://localhost:1234/v1"
            disabled={call.busy}
            onChange={(e) => {
              setDraft(e.target.value)
              call.setError(null)
              call.setNote(null)
            }}
          />
        </Field>
        <div className="settings-actions">
          <button type="submit" className={buttonClass(server.address ? 'secondary' : 'primary')} disabled={call.busy || !changed || !draft.trim()}>
            {call.busy ? 'Saving…' : 'Save address'}
          </button>
          {(server.address || server.unusable) && (
            <ConfirmButton name="this server" label="Remove…" verb="remove" size="sm" disabled={call.busy} onConfirm={remove} />
          )}
          <span className="muted" role="status">{call.note}</span>
        </div>
      </form>
      {server.unusable && <Warning>The address set in .env can't be used. Save another one here.</Warning>}
      {server.free !== null && <p className="settings-note" data-testid="compatible-cost">{costNote(server.free)}</p>}
      {isUnencrypted(server) && (
        <Warning>This address starts with http://, so your text and key travel unencrypted. Use https:// if the server has it.</Warning>
      )}
    </li>
  )
}

function KeyRow({ server, onSettings, onSaved }: PartProps & { onSaved: () => void }) {
  const [open, setOpen] = useState(false)
  return (
    <li>
      <div className="status-row">
        <span className="status-row-name">API key <span className="muted">(only if the server asks for one)</span></span>
        <span data-testid="compatible-key"><Badge tone={server.hasKey ? 'ok' : 'neutral'}>{server.hasKey ? 'Set' : 'None'}</Badge></span>
        <button type="button" className={buttonClass(open ? 'ghost' : 'secondary', 'sm')} aria-expanded={open}
          aria-label={open ? 'Close the key form' : server.hasKey ? 'Replace the key' : 'Set a key'} onClick={() => setOpen(!open)}>
          {open ? 'Close' : server.hasKey ? 'Replace' : 'Set key'}
        </button>
      </div>
      {open && (
        <SettingsKeyForm engine={COMPATIBLE_ENGINE} label={TITLE} configured={server.hasKey}
          onResult={(r) => {
            onSettings((cur) => ({ ...cur, engine_keys: { ...cur.engine_keys, [r.engine]: r.configured } }))
            onSaved()
          }} />
      )}
    </li>
  )
}

function ModelRow({ server, keySaves, onSettings }: PartProps & { keySaves: number }) {
  const [draft, setDraft] = useState(server.model)
  const saving = useCall()

  const save = (name: string) =>
    void saving.run(async () => {
      const next = await updatePreferences({ openai_compatible_model: name })
      onSettings(next)
      setDraft(compatibleServer(next).model)
      return name ? 'Saved.' : 'Removed.'
    })

  return (
    <li>
      <div className="status-row">
        <span className="status-row-name">Model</span>
        <Badge tone={server.model ? 'ok' : 'neutral'}>{server.model ? 'Set' : 'Not set'}</Badge>
      </div>
      <form className="status-form" onSubmit={(e) => { e.preventDefault(); save(draft.trim()) }}>
        <Field label="Model name" error={saving.error} help="Exactly as the server names it. Every run on this engine uses this model.">
          <input type="text" autoComplete="off" autoCapitalize="none" spellCheck={false} value={draft} maxLength={100}
            placeholder="qwen/qwen3-8b" disabled={saving.busy}
            onChange={(e) => { setDraft(e.target.value); saving.setError(null); saving.setNote(null) }} />
        </Field>
        <div className="settings-actions">
          <button type="submit" className={buttonClass(server.model ? 'secondary' : 'primary')}
            disabled={saving.busy || draft.trim() === server.model}>Save model</button>
          <span className="muted" role="status">{saving.note}</span>
        </div>
      </form>
      {/* Another key may see other models, or be the one that is let in. */}
      <ModelList key={keySaves} model={server.model} disabled={saving.busy} onPick={save} />
    </li>
  )
}

function ModelList({ model, disabled, onPick }: { model: string; disabled: boolean; onPick: (name: string) => void }) {
  const [list, setList] = useState<CompatibleModelList | null>(null)
  const call = useCall()
  const noteId = useId()
  const load = () =>
    void call.run(async () => {
      const found = await listCompatibleModels()
      setList({ ...found, models: [...found.models].sort((a, b) => a.localeCompare(b)) })
      return modelListNote(found)
    })

  return (
    <div className="status-form">
      <div className="settings-actions">
        <button type="button" className={buttonClass('secondary')} disabled={call.busy} onClick={load}>
          {call.busy ? 'Asking the server…' : 'List models'}
        </button>
        <span className="muted" id={noteId} role="status">{call.note}</span>
      </div>
      {call.error && <p className="error" role="alert">{call.error}</p>}
      {list && list.models.length > 0 && (
        <Field label="Models on this server">
          <select value={list.models.includes(model) ? model : ''} disabled={disabled} aria-describedby={noteId}
            onChange={(e) => e.target.value && onPick(e.target.value)}>
            <option value="">Pick a model…</option>
            {list.models.map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </Field>
      )}
      {isUnlisted(list, model) && (
        <Warning>“{model}” isn't in the server's list. Pick one from the list, or check the name.</Warning>
      )}
    </div>
  )
}

function TestRow({ server, onTested }: { server: CompatibleServer; onTested: () => void }) {
  const call = useCall()
  const test = () =>
    void call.run(async () => {
      const { last_test: result } = await testEngine(COMPATIBLE_ENGINE)
      onTested()
      if (result?.ok) return 'Connected: the model answered.'
      call.setError(result?.error || "The server didn't answer the test.")
      return null
    })
  return (
    <div className="status-form">
      <div className="settings-actions">
        <button type="button" className={buttonClass(server.model ? 'primary' : 'secondary')} disabled={call.busy || !server.model}
          aria-busy={call.busy || undefined} onClick={test}>
          {call.busy ? 'Testing…' : 'Test connection'}
        </button>
        <span className="muted" role="status">
          {call.busy ? 'The first answer can take a few minutes while a server loads its model.'
            : call.note ?? (server.model ? 'Sends one short request.' : 'Choose a model first.')}
        </span>
      </div>
      {call.error && <p className="error" role="alert">{call.error}</p>}
    </div>
  )
}
