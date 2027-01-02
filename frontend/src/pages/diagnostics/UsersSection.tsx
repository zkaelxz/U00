import { useCallback, useEffect, useId, useRef, useState } from 'react'

import {
  addAdminUser, deleteAdminUser, listAdminUsers, revokeUserAdmin, revokeUserSessions, setUserActive, setUserDisplayName, setUserJobLimit, setUserPaidLimit, setUserPermission,
} from '../../api/adminUsers'
import { removeUserOllamaKey } from '../../api/memberKey'
import { Badge } from '../../components/Badge'
import { useRemoteHealth } from '../../components/useRemoteHealthNotice'
import { ConfirmButton } from '../../components/ConfirmButton'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Field } from '../../components/Field'
import { Section } from '../../components/Section'
import { Toggle } from '../../components/Toggle'
import { WarnBar } from '../../components/WarnBar'
import type { PcMode } from '../../hooks/usePcOnly'
import { useSession } from '../../hooks/useSession'
import { routeHref, useRoute } from '../../router'
import type { AdminUser } from '../../types/adminUsers'
import {
  ADD_PRESETS, addPersonLabel, addPersonRequest, type AddPreset,
  canChangeUsers, canViewUsers, CHANGES_AT_PC, FIND_PEOPLE_AT, MAX_DISPLAY_NAME_CHARS, MAX_EMAIL_CHARS, matchesPerson, paidSpendText, personStatus,
  revokeAdminBlock, jobsTodayText, lastSeenText, rowBlocks, showDeleteUser, showRevokeAdmin, showSignInOffNotice, rightAbout, rightName, showRights,
} from './adminUsers'
import { MemberDevices } from './MemberDevices'
import { PersonFields } from './PeopleFields'
import { RightsGrid } from './RightsGrid'
import { useDetailsOpen } from './diagnosticsAdmin'
import { buttonClass } from '../../components/uiClasses'

type Action = 'active' | 'revoke' | 'admin' | 'ollama-key' | 'delete'
type Busy = { id: number; what: Action } | null

/**
 * "People": the household's accounts, one quiet row each that opens on click. An admin can deactivate or
 * activate one, end its sessions, remove the Ollama key they saved (never see it), delete a deactivated member
 * account, or (on the PC only; not shown elsewhere) remove an admin's rights, each after a confirm step.
 * The name and limit fields save themselves (PeopleFields), and a member's rights are switches in one grid
 * below the list (RightsGrid). Admin accounts hold every right and can only be changed on the PC (off
 * elsewhere, with the reason). "Add person" is shown on the main PC only, where the server allows it. Loaded
 * when its pane shows; hidden from anyone without admin.users.read, and read-only without admin.users.
 */
export function UsersSection({ pc, onCount }: { pc: PcMode; onCount?: (n: number) => void }) {
  const session = useSession()
  if (!canViewUsers(session)) return null
  const signInOff = session.status === 'ready' && !session.me.auth_enabled
  return <UsersBody signInOff={signInOff} pc={pc} canChange={canChangeUsers(session)} onCount={onCount} />
}

function UsersBody({ signInOff, pc, canChange, onCount }: { signInOff: boolean; pc: PcMode; canChange: boolean; onCount?: (n: number) => void }) {
  // Only asked where it can matter: the PC window with sign-in off.
  const remote = useRemoteHealth(pc === 'local' && signInOff)
  const [users, setUsers] = useState<AdminUser[] | null>(null)
  const [rights, setRights] = useState<string[]>([])
  const [error, setError] = useState<unknown>(null)
  const [busy, setBusy] = useState<Busy>(null)
  const [pendingRight, setPendingRight] = useState<string | null>(null)
  const [note, setNote] = useState('')
  const [adding, setAdding] = useState(false)
  const [added, setAdded] = useState<AdminUser | null>(null)
  const [find, setFind] = useState('')
  const [openRef, open] = useDetailsOpen()
  const route = useRoute()
  const wantedUser = route.name === 'admin' ? route.user : undefined

  // Leaves the error alone: the reload after a refused action must not hide why.
  const load = useCallback(() => {
    listAdminUsers().then((r) => {
      setUsers(r.users)
      setRights(r.member_permissions ?? [])
      onCount?.(r.users.length)
    }, setError)
  }, [onCount])

  useEffect(() => {
    if (open) load()
  }, [open, load])

  // The server's answer is the person as saved, so the row shows it at once; the reload then refreshes the rest.
  const confirmed = (r: AdminUser) => setUsers((us) => us && us.map((x) => (x.id === r.id ? { ...x, ...r } : x)))

  const run = async (user: AdminUser, what: Action) => {
    setBusy({ id: user.id, what })
    setNote('')
    setError(null)
    try {
      if (what === 'delete') {
        await deleteAdminUser(user.id)
        setNote(`${user.email} was deleted. They can be added again as a new person.`)
      } else if (what === 'ollama-key') {
        await removeUserOllamaKey(user.id)
        setNote(`${user.email}: removed their Ollama key.`)
      } else if (what === 'admin') {
        const r = await revokeUserAdmin(user.id)
        setNote(`${r.email} is no longer an admin and was signed out.`)
      } else if (what === 'revoke') {
        const r = await revokeUserSessions(user.id)
        setNote(`${user.email}: ended ${r.revoked} ${r.revoked === 1 ? 'session' : 'sessions'}.`)
      } else {
        const r = await setUserActive(user.id, !user.is_active)
        setNote(`${r.email} is ${r.is_active ? 'active again' : 'deactivated and signed out'}.`)
      }
    } catch (e) {
      setError(e)
    } finally {
      setBusy(null)
      load()
    }
  }

  const setRight = async (user: AdminUser, permission: string, granted: boolean) => {
    setPendingRight(`${user.id}:${permission}`)
    setNote('')
    setError(null)
    try {
      const r = await setUserPermission(user.id, permission, granted)
      confirmed(r)
      setNote(`${r.email}: ${rightName(permission)} ${granted ? 'given' : 'taken away'}.`)
    } catch (e) {
      setError(e)
    } finally {
      setPendingRight(null)
      load()
    }
  }

  // The field shows the result itself, so these only refresh the list on success and pass a refusal back.
  const saveWith = (call: () => Promise<AdminUser>) => call().then((r) => {
    confirmed(r)
    load()
  })

  const members = users?.filter(showRights) ?? []
  const shown = users?.filter((u) => matchesPerson(u, find)) ?? []
  return (
    <Section title="People" count={users?.length}>
      <div ref={openRef} className="diag-stack" data-testid="admin-users">
        <ErrorBanner error={error} onDismiss={() => setError(null)} />
        {showSignInOffNotice(signInOff, remote?.state ?? null) && (
          <WarnBar>
            Sign-in is off, so these accounts are only used once it is turned on.{' '}
            {pc === 'local' && <a href={routeHref({ name: 'admin', card: 'remote' })}>Set up remote access</a>}
          </WarnBar>
        )}
        {!canChange && <WarnBar>{CHANGES_AT_PC}</WarnBar>}
        {users !== null && (users.length >= FIND_PEOPLE_AT || (canChange && pc === 'local')) && (
          <div className="admin-people-bar">
            {users.length >= FIND_PEOPLE_AT && (
              <input type="search" className="admin-people-find" aria-label="Find a person" placeholder="Find a person"
                value={find} onChange={(e) => setFind(e.target.value)} />
            )}
            {canChange && pc === 'local' && (
              <button type="button" className={buttonClass('secondary', 'sm')} aria-expanded={adding}
                onClick={() => {
                  setAdded(null)
                  setAdding((a) => !a)
                }}>+ Add person</button>
            )}
          </div>
        )}
        {adding && canChange && pc === 'local' && users !== null && (
          <AddPersonForm busy={busy !== null} onAdded={(u) => {
            setError(null)
            setAdding(false)
            setNote('')
            setAdded(u)
            load()
          }} />
        )}
        {added && !adding && <AddedCard user={added} onDone={() => setAdded(null)} />}
        {users === null ? (
          !error && <p className="muted">Loading…</p>
        ) : users.length === 0 ? (
          <p className="muted">No one added yet. Use Add person to add someone by their Google email; then they can sign in with that Google account.</p>
        ) : shown.length === 0 ? (
          <p className="muted">No one matches “{find.trim()}”.</p>
        ) : (
          <ul className="admin-people" aria-label="People">
            {shown.map((u) => (
              <PersonRow key={u.id} user={u} users={users} pc={pc} busy={busy} canChange={canChange} arrive={u.id === wantedUser}
                onRun={(what) => void run(u, what)}
                onName={(name) => saveWith(() => setUserDisplayName(u.id, name))}
                onPaidLimit={(usd) => saveWith(() => setUserPaidLimit(u.id, usd))}
                onJobLimit={(jobs) => saveWith(() => setUserJobLimit(u.id, jobs))} />
            ))}
          </ul>
        )}
        <span className="muted" aria-live="polite">{note}</span>
        <RightsGrid members={members.filter((u) => matchesPerson(u, find))} rights={rights} canChange={canChange}
          pending={pendingRight ?? (busy ? 'row' : null)} onRight={(u, p, on) => void setRight(u, p, on)} />
      </div>
    </Section>
  )
}

function PersonRow({ user: u, users, pc, busy, canChange, arrive, onRun, onName, onPaidLimit, onJobLimit }: {
  user: AdminUser
  // A link named this person (Settings > Costs' Change on their limit): open the row and bring it into view.
  arrive: boolean
  users: AdminUser[]
  pc: PcMode
  busy: Busy
  canChange: boolean
  onRun: (what: Action) => void
  onName: (name: string) => Promise<unknown>
  onPaidLimit: (usd: number | null) => Promise<unknown>
  onJobLimit: (jobs: number | null) => Promise<unknown>
}) {
  // Fixed at first render: the clock is impure, and "seen 5 minutes ago" needs no live tick.
  const [now] = useState(() => Date.now())
  const { deactivate: offBlock, revoke: sessBlock, activate: onBlock, key: keyBlock } = rowBlocks(u, users, pc)
  const demote = canChange && showRevokeAdmin(u, pc)
  const adminBlock = demote ? revokeAdminBlock(u, users) : null
  const mine = busy?.id === u.id
  const why = canChange
    ? [...new Set([offBlock, sessBlock, onBlock, u.has_own_ollama_key ? keyBlock : null, adminBlock].filter(Boolean))].join(' ')
    : ''
  const whyId = `admin-user-why-${u.id}`
  const quiet = buttonClass('ghost', 'sm')
  const rowRef = useRef<HTMLDetailsElement>(null)
  useEffect(() => {
    const row = rowRef.current
    if (!arrive || !row) return
    row.open = true
    // After the page's own scroll to the People card, which runs on the next frame.
    const frame = requestAnimationFrame(() => {
      row.scrollIntoView({ block: 'start' })
      row.querySelector<HTMLElement>('summary')?.focus({ preventScroll: true })
    })
    return () => cancelAnimationFrame(frame)
  }, [arrive])
  return (
    <li>
      <details ref={rowRef} className="admin-person">
        <summary className="admin-person-row">
          <span className="admin-person-who">
            <strong>{u.display_name || u.email}</strong>
            {u.display_name && <span className="muted"> · {u.email}</span>}
            {u.is_admin && <> <Badge tone="info">Admin</Badge></>}
            {!u.is_active && <> <Badge tone="warn">Deactivated</Badge></>}
            {u.is_self && <> <Badge>You</Badge></>}
          </span>
          <span className="muted admin-person-status">{personStatus(u)}</span>
        </summary>
        <div className="admin-person-body">
          <div className="muted">
            {[lastSeenText(u, now), u.has_google_binding ? 'Google account linked' : 'Has not signed in yet', u.has_own_ollama_key ? 'Own Ollama key saved' : null]
              .filter(Boolean).join(' · ')}
          </div>
          <div className="muted">{paidSpendText(u)}</div>
          {showRights(u) && <div className="muted">{jobsTodayText(u)}</div>}
          {why && <div className="muted" id={whyId}>{why}</div>}
          {canChange && <PersonFields user={u} limits={showRights(u)} onName={onName} onPaidLimit={onPaidLimit} onJobLimit={onJobLimit} />}
          {canChange && <div className="actions">
            <ConfirmButton name={u.email} label="Sign out everywhere…" verb="sign out" tone="primary" firstClass={quiet}
              busy={mine && busy?.what === 'revoke'} disabled={busy !== null || !!sessBlock}
              describedBy={sessBlock ? whyId : undefined} onConfirm={() => onRun('revoke')} />
            {u.is_active ? (
              <ConfirmButton name={u.email} label="Deactivate…" verb="deactivate" firstClass={`${quiet} admin-danger-link`}
                busy={mine && busy?.what === 'active'} disabled={busy !== null || !!offBlock}
                describedBy={offBlock ? whyId : undefined} onConfirm={() => onRun('active')} />
            ) : (
              <ConfirmButton name={u.email} label="Activate…" verb="activate" tone="primary" firstClass={quiet}
                busy={mine && busy?.what === 'active'} disabled={busy !== null || !!onBlock}
                describedBy={onBlock ? whyId : undefined} onConfirm={() => onRun('active')} />
            )}
            {u.has_own_ollama_key && (
              <ConfirmButton name={u.email} label="Remove Ollama key…" verb="remove the Ollama key of" firstClass={quiet}
                busy={mine && busy?.what === 'ollama-key'} disabled={busy !== null || !!keyBlock}
                describedBy={keyBlock ? whyId : undefined} onConfirm={() => onRun('ollama-key')} />
            )}
            {showDeleteUser(u) && (
              <ConfirmButton name={u.email} label="Delete…" verb="delete" firstClass={`${quiet} admin-danger-link`}
                busy={mine && busy?.what === 'delete'} disabled={busy !== null}
                onConfirm={() => onRun('delete')} />
            )}
            {demote && (
              <ConfirmButton name={u.email} label="Remove admin…" verb="remove admin rights from" firstClass={`${quiet} admin-danger-link`}
                busy={mine && busy?.what === 'admin'} disabled={busy !== null || !!adminBlock}
                describedBy={adminBlock ? whyId : undefined} onConfirm={() => onRun('admin')} />
            )}
          </div>}
          {canChange && u.active_sessions > 0 && <MemberDevices userId={u.id} email={u.email} block={sessBlock} />}
        </div>
      </details>
    </li>
  )
}

/** Adds a person as a household member or a member with paid engines up to their own limit;
 * `python -m api add-user` from the page. Never an admin: that stays `python -m api grant-admin`. */
function AddPersonForm({ busy, onAdded }: { busy: boolean; onAdded: (user: AdminUser) => void }) {
  const [email, setEmail] = useState('')
  const [name, setName] = useState('')
  const [preset, setPreset] = useState<AddPreset>('member')
  const [paidLimit, setPaidLimit] = useState('')
  const [extension, setExtension] = useState(false)
  const [adding, setAdding] = useState(false)
  const [touched, setTouched] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const presetLabel = useId()
  const request = addPersonRequest({ email, name, preset, paidLimit, extension })
  const problem = 'problem' in request ? request.problem : null
  const submit = async () => {
    setTouched(true)
    if (!('value' in request) || adding) return
    setAdding(true)
    setError(null)
    try {
      onAdded(await addAdminUser(request.value))
    } catch (e) {
      setError(e)
    } finally {
      setAdding(false)
    }
  }
  const label = addPersonLabel(name)
  const blocked = busy || adding || !email.trim()
  return (
    <form className="admin-add-user" aria-label="Add a person" onSubmit={(e) => {
      e.preventDefault()
      if (email.trim()) void submit()
    }}>
      <h3 className="subhead">Add a person</h3>
      <ErrorBanner error={error} onDismiss={() => setError(null)} />
      <Field label="Name">
        <input type="text" autoComplete="off" maxLength={MAX_DISPLAY_NAME_CHARS}
          value={name} disabled={adding} onChange={(e) => setName(e.target.value)} />
      </Field>
      <Field label="Google email">
        <input type="email" required autoComplete="off" spellCheck={false} maxLength={MAX_EMAIL_CHARS}
          value={email} disabled={adding} onChange={(e) => setEmail(e.target.value)} />
      </Field>
      <div className="field-item">
        <div className="field-label-row"><span id={presetLabel}>What can they do?</span></div>
        <div className="field-control">
          <div className="segmented" role="radiogroup" aria-labelledby={presetLabel}>
            {ADD_PRESETS.map((p) => (
              <label key={p.value}>
                <input type="radio" name={`${presetLabel}-preset`} value={p.value} checked={preset === p.value}
                  disabled={adding} onChange={() => setPreset(p.value)} />
                <span>{p.label}</span>
              </label>
            ))}
          </div>
        </div>
      </div>
      <dl className="admin-add-presets">
        {ADD_PRESETS.map((p) => (
          <div key={p.value}>
            <dt>{p.label}</dt>
            <dd>
              {p.about}
              {p.value === 'paid' && preset === 'paid' && (
                <Field label="Paid limit a month (USD)" help="Paid engines stop for them once this month's spending reaches it. You can change it on their row later."
                  error={touched ? problem : null}>
                  <input type="text" inputMode="decimal" autoComplete="off" placeholder="5"
                    value={paidLimit} disabled={adding} onChange={(e) => setPaidLimit(e.target.value)} />
                </Field>
              )}
            </dd>
          </div>
        ))}
      </dl>
      <Field label="Also allow the browser extension and Baihe Grab" help={rightAbout('extension.send') ?? undefined}>
        <Toggle checked={extension} disabled={adding} onChange={setExtension} />
      </Field>
      <div className="actions">
        <button type="submit" className={buttonClass('primary')} disabled={blocked}>
          {adding ? 'Adding…' : label}
        </button>
      </div>
    </form>
  )
}

/** After Add: how the new person gets in, and the Google test-user reminder. */
function AddedCard({ user, onDone }: { user: AdminUser; onDone: () => void }) {
  const who = user.display_name || user.email
  return (
    <div className="diag-stack admin-added" role="group" aria-label={`${who} was added`} data-testid="admin-added">
      <p>
        <strong>{`${who} can sign in now.`}</strong>{' '}
        <span className="muted">{`${user.email} was added. Their first Google sign-in links the account.`}</span>
      </p>
      <ol className="admin-added-steps">
        <li>Send them your Baihe web address.</li>
        <li>{`They sign in with Google as ${user.email}.`}</li>
      </ol>
      {/* Without it the person's first sign-in fails before it reaches Baihe. */}
      <p className="muted">
        While your Google app is in testing, also add the same email to its test users (Google Cloud Console, OAuth
        consent screen), or Google refuses the sign-in before it reaches Baihe.
      </p>
      <div className="actions">
        <button type="button" className={buttonClass('ghost')} onClick={onDone}>Done</button>
      </div>
    </div>
  )
}
