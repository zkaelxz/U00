/*
 * People and access > Set up remote access: the steps of docs/household-access.md in
 * order, each with what the app can see about it. Read-only and PC only; the API
 * answers states and fixed sentences, never the public name, the Google id or secret.
 * Steps the PC can't see (the router) say so instead of guessing. The sign-in inputs sit
 * inside the step that needs them and save on their own.
 */
import { useEffect, useState, type ReactNode } from 'react'

import { getRemoteSetup, saveRemoteSignIn } from '../../api/diagnostics'
import { Badge } from '../../components/Badge'
import { ErrorBanner } from '../../components/ErrorBanner'
import { ConfirmButton } from '../../components/ConfirmButton'
import { Field } from '../../components/Field'
import { Section } from '../../components/Section'
import { buttonClass } from '../../components/uiClasses'
import type { PcMode } from '../../hooks/usePcOnly'
import type { RemoteSetup } from '../../types/diagnostics'
import { ApiError } from '../../api/client'
import { describeError, keyWritesRefused } from '../../components/errorMessages'
import { redirectAddress, setupSummary, signInProblem, stepBadge } from './remoteSetupModel'

export function RemoteSetupSection({ pc }: { pc: PcMode }) {
  if (pc === 'remote') return null
  return <RemoteSetupBody />
}

function RemoteSetupBody() {
  const [setup, setSetup] = useState<RemoteSetup | null>(null)
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState(false)

  // The first load starts with the page, so it sets no state before the answer arrives.
  useEffect(() => {
    let live = true
    getRemoteSetup().then(
      (r) => live && setSetup(r),
      (e: unknown) => live && setError(e),
    )
    return () => {
      live = false
    }
  }, [])

  const reload = () => {
    setBusy(true)
    getRemoteSetup().then(
      (r) => {
        setSetup(r)
        setBusy(false)
      },
      (e: unknown) => {
        setError(e)
        setBusy(false)
      },
    )
  }

  const [draft, setDraft] = useState({ name: '', id: '', secret: '' })
  const [saving, setSaving] = useState(false)
  const [formError, setFormError] = useState<string | null>(null)
  const redirect = redirectAddress(draft.name)

  const save = (part: 'name' | 'google') => {
    setSaving(true)
    setFormError(null)
    const body = part === 'name'
      ? { ...(draft.name.trim() && { public_url: draft.name.trim() }) }
      : {
        ...(draft.id.trim() && { google_client_id: draft.id.trim() }),
        ...(draft.secret.trim() && { google_client_secret: draft.secret.trim() }),
      }
    // The request already holds the values; drop them now.
    setDraft(part === 'name' ? { ...draft, name: '' } : { ...draft, id: '', secret: '' })
    saveRemoteSignIn(body).then(
      (r) => {
        setSetup(r)
        setSaving(false)
      },
      (e: unknown) => {
        // A 422 text is fixed and never echoes a value; a 403 on the PC means key writes are off.
        setFormError(e instanceof ApiError && e.status === 403 ? keyWritesRefused() : e instanceof ApiError && e.status === 422 ? e.message : `Could not save. ${describeError(e).title}`)
        setSaving(false)
      },
    )
  }

  const nameProblem = draft.name.trim() && !redirect ? signInProblem({ ...draft, id: '', secret: '' }) : null
  const googleProblem = signInProblem({ ...draft, name: '' })
  const fields: Record<string, ReactNode> = setup ? {
    name: (
      <div className="status-form" data-testid="remote-sign-in-form">
        <Field label={setup.fields.public_url ? 'Public name (saved; type to replace)' : 'Public name'} error={nameProblem}>
          <input type="text" autoComplete="off" spellCheck={false} placeholder="baihe.your-domain" value={draft.name} disabled={saving} onChange={(e) => setDraft({ ...draft, name: e.target.value })} />
        </Field>
        {redirect && (
          <p className="muted" data-testid="remote-redirect">
            Give Google this redirect address: <code>{redirect}</code>
          </p>
        )}
        <div className="settings-actions">
          <ConfirmButton label="Save…" ariaLabel="Save public name" verb="save" tone="primary" name="public name"
            busy={saving} disabled={!draft.name.trim() || !!nameProblem} onConfirm={() => save('name')} />
        </div>
      </div>
    ),
    google: (
      <div className="status-form">
        <Field label={setup.fields.google_client_id ? 'Google client id (saved; type to replace)' : 'Google client id'} error={null}>
          <input type="text" autoComplete="off" spellCheck={false} value={draft.id} disabled={saving} onChange={(e) => setDraft({ ...draft, id: e.target.value })} />
        </Field>
        <Field label={setup.fields.google_client_secret ? 'Google client secret (saved; type to replace)' : 'Google client secret'} error={formError ?? googleProblem}>
          <input type="password" autoComplete="new-password" spellCheck={false} value={draft.secret} disabled={saving} onChange={(e) => setDraft({ ...draft, secret: e.target.value })} />
        </Field>
        <p className="muted">Saved in this PC&apos;s .env and write-only: Baihe never shows them back.</p>
        <div className="settings-actions">
          <ConfirmButton label="Save…" ariaLabel="Save Google sign-in" verb="save" tone="primary" name="Google sign-in"
            busy={saving} disabled={(!draft.id.trim() && !draft.secret.trim()) || !!googleProblem} onConfirm={() => save('google')} />
        </div>
      </div>
    ),
  } : {}

  return (
    <Section title="Set up remote access" summary={setup ? setupSummary(setup) : undefined}
      headAction={setup ? (
        <button type="button" className={buttonClass('secondary', 'sm')} aria-label="Check again" title={busy ? 'Checking…' : 'Check again'}
          aria-busy={busy} disabled={busy} onClick={reload}>
          <svg viewBox="0 0 24 24" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
            <path d="M20 12a8 8 0 1 1-2.3-5.7M20 4v5h-5" />
          </svg>
        </button>
      ) : undefined}>
      <ErrorBanner error={error} onDismiss={() => setError(null)} describe={{ pcOnly: true }} />
      {!setup ? (
        !error && <p className="muted">Loading…</p>
      ) : (
        <>
          <StepList setup={setup} fields={fields} />
          {setup.restart_needed && (
            <p role="status" data-testid="remote-restart-needed">
              Saved, but Baihe has not loaded it yet. Restart Baihe (on a service install, Start menu &gt; Baihe
              Studio service) and the steps above will update.
            </p>
          )}
        </>
      )}
    </Section>
  )
}

/** Done steps are one line; the next step and any problem show their sentence; "Yours to check" opens on click. */
export function StepList({ setup, fields = {} }: { setup: RemoteSetup; fields?: Record<string, ReactNode> }) {
  const allDone = setup.steps.length > 0 && setup.steps.every((s) => s.state === 'done')
  const rows = (
    <ol className="diag-rows diag-stack" data-testid="remote-setup-steps">
      {setup.steps.map((s) => {
        const badge = stepBadge(s)
        const head = (
          <>
            <strong>{s.title}</strong> <Badge tone={badge.tone}>{badge.label}</Badge>
            {s.id === setup.next && <Badge tone="neutral">Next</Badge>}
          </>
        )
        return (
          <li key={s.id} data-testid={`remote-setup-${s.id}`}>
            {fields[s.id] ? (
              // The step's own inputs live inside it; a finished step folds them away behind its heading.
              <details open={s.state !== 'done' && s.state !== 'manual'}>
                <summary>{head}</summary>
                {s.state !== 'done' && <p className="muted">{s.message}</p>}
                {fields[s.id]}
              </details>
            ) : s.state === 'done' ? (
              head
            ) : s.state === 'manual' && s.id !== setup.next ? (
              <details>
                <summary>{head}</summary>
                <span className="muted">{s.message}</span>
              </details>
            ) : (
              <>
                {head}
                <br />
                <span className="muted">{s.message}</span>
              </>
            )}
          </li>
        )
      })}
    </ol>
  )
  // A step that later turns into a problem is no longer "all done", so the list opens by itself then.
  if (!allDone) return rows
  return (
    <details data-testid="remote-setup-all-done">
      <summary>
        {setup.steps.length} of {setup.steps.length} done
      </summary>
      {rows}
    </details>
  )
}
