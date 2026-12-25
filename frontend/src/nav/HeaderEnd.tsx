/** The header's right-hand controls: search, Jobs, the bell, the server-down badge, and the You menu (wide). */
import { useEffect, useRef, useState } from 'react'

import { type AuthUser } from '../api/auth'
import { api } from '../api/client'
import { listLive, livePillSession, ownLiveJobIds, ownRunningLive } from '../api/live'
import { announceLiveStarted } from '../api/liveFollows'
import { useJobs } from '../hooks/useJobs'
import { chipLabels } from '../pages/live/useRunningSessions'
import type { LiveSessionSummary } from '../types/live'
import { lockPcProfile, rememberProfilePicked } from '../api/pcProfile'
import { watchApiReachability, type ApiState } from '../apiReachability'
import { HelpTip } from '../components/HelpTip'
import { JobsMenu } from '../components/JobsMenu'
import { NotificationBell } from '../components/NotificationBell'
import { ThemeChoices } from '../components/ThemeMenu'
import { buttonClass } from '../components/uiClasses'
import { useDetailsMenu } from '../hooks/useDetailsMenu'
import { usePcProfile } from '../hooks/usePcProfile'
import { canSignOut, menuUser, signOut, type SessionState } from '../hooks/useSession'
import { canFetchList } from '../phoneList'
import { syncPhone } from '../phoneSync'
import { ReportProblemHost } from '../report/ReportProblem'
import { openReportDialog } from '../report/reportDialogStore'
import { routeHref, type Route } from '../router'
import { CommandPalette } from './CommandPalette'
import { openShortcutHelp } from './shortcutHelp'
import type { NavContext } from './navItems'
import { ViewModeSwitch } from './ViewModeSwitch'
import type { ViewMode } from './viewMode'
import { iconProps } from '../components/iconProps'

// Not a live region: it would be read out on every page. Before the first answer nothing shows, so a slow start
// never claims a state it hasn't checked.
function ApiDownBadge({ state }: { state: ApiState }) {
  if (state !== 'down') return null
  return (
    <span className="badge bad api-down" data-testid="api-status">
      Can't reach Baihe
      <HelpTip label="Can't reach Baihe" id="api-status-help">Check that Baihe Studio is still running on this PC.</HelpTip>
    </span>
  )
}

export function LivePillLink({ session }: { session: LiveSessionSummary }) {
  return (
    <a className="badge bad header-live" data-testid="header-live" href={routeHref({ name: 'live' })}
      title="Open your Live session" onClick={() => announceLiveStarted(session.session_id)}>
      <span className="header-live-dot" aria-hidden="true" />
      LIVE<span className="header-live-label">· {chipLabels([session])[0]}</span>
    </a>
  )
}

// A failed Live read is tried again after this long; otherwise the pill would stay hidden until another Live job starts or stops.
const PILL_RETRY_MS = 15_000

// The jobs list (pushed, already read for the Jobs button) says when a Live job of the viewer's runs; only then is the Live
// list read, because owned_by_me is true for every job of the PC owner and the list alone knows who started a session.
function LivePill() {
  const jobs = useJobs().jobs ?? []
  const candidates = ownLiveJobIds(jobs).join(' ')
  const [own, setOwn] = useState<LiveSessionSummary | null>(null)
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    if (!candidates) return
    let alive = true
    let timer: ReturnType<typeof setTimeout> | undefined
    listLive().then(
      (list) => { if (alive) setOwn(ownRunningLive(list)) },
      () => { if (alive) timer = setTimeout(() => setRetry((n) => n + 1), PILL_RETRY_MS) },
    )
    return () => {
      alive = false
      clearTimeout(timer)
    }
  }, [candidates, retry])
  const shown = livePillSession(jobs, own)
  return shown ? <LivePillLink session={shown} /> : null
}

// The display name wins over the email: an address's first letter is rarely the person's.
function accountInitial(user: AuthUser | null): string | null {
  const first = (user?.display_name || user?.email || '').trim().charAt(0)
  return /\p{L}|\p{N}/u.test(first) ? first.toLocaleUpperCase() : null
}

function Avatar({ user, dot }: { user: AuthUser | null; dot?: boolean }) {
  const initial = accountInitial(user)
  return (
    <span className="user-menu-avatar hb-icon" aria-hidden="true">
      {initial ?? (
        // Your own account, not People and access (two figures).
        <svg {...iconProps(18)}>
          <circle cx="12" cy="8" r="4" />
          <path d="M4 21c0-4 3.6-7 8-7s8 3 8 7" />
        </svg>
      )}
      {dot && <span className="you-menu-dot" data-testid="api-connected" />}
    </span>
  )
}

// With /me unavailable the user is unknown, but Sign out stays reachable.
const accountLabel = (user: AuthUser | null) => (user ? (user.email ?? user.display_name ?? 'Signed in') : 'Account')

// `compact` (the phone drawer) is one line: the name, without the email, and Sign out beside it.
function AccountRows({ user, compact = false }: { user: AuthUser | null; compact?: boolean }) {
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const label = accountLabel(user)

  async function onSignOut() {
    setBusy(true)
    setError(null)
    try {
      // The next person to sign in here clears this phone's lists, and only their owner's session can still send them.
      if (canFetchList()) await syncPhone()
      await signOut()
    } catch (e) {
      setError(e instanceof Error ? e.message : "Couldn't sign out. Please try again.")
      setBusy(false)
    }
  }

  const signOutButton = (
    <button type="button" onClick={onSignOut} disabled={busy}>
      {busy ? 'Signing out…' : 'Sign out'}
    </button>
  )
  return (
    <>
      {compact ? (
        <div className="nav-drawer-signed-in">
          <p className="user-menu-fullname" data-testid="user-name" title="Signed in as">
            {user ? user.display_name?.trim() || label : "Can't check who is signed in"}
          </p>
          {signOutButton}
        </div>
      ) : (
        <>
          {user ? (
            <>
              <p className="muted">Signed in as</p>
              {user.email && user.display_name?.trim() && <p className="user-menu-fullname" data-testid="user-name">{user.display_name.trim()}</p>}
              <p className="user-menu-email" data-testid="user-email">{label}</p>
            </>
          ) : (
            <p className="muted">Can't check who is signed in right now.</p>
          )}
          {signOutButton}
        </>
      )}
      {error && (
        <p className="error" role="alert">
          {error}
        </p>
      )}
    </>
  )
}

// Locks the PC window back to Guest and asks again, so a title stays hidden after the owner walks away.
function ProfileSwitch({ guest }: { guest: boolean }) {
  const switchProfile = async () => {
    try {
      await lockPcProfile()
    } catch {
      return
    }
    rememberProfilePicked(false)
    window.location.reload()
  }
  return (
    <button type="button" className={buttonClass()} data-testid="profile-switch" onClick={() => void switchProfile()}>
      {guest ? 'Guest · Switch profile' : 'Owner · Switch profile'}
    </button>
  )
}

// Rarely used controls share one menu so the row stays search, Jobs and the bell. The dot on the avatar says the server
// answered the last check; the "Can't reach Baihe" badge stays in the row, where it is seen.
function YouMenu({ session, apiUp, viewMode, onViewMode }: { session: SessionState; apiUp: boolean; viewMode: ViewMode; onViewMode: (m: ViewMode) => void }) {
  const ref = useDetailsMenu()
  const user = menuUser(session)
  const profile = usePcProfile()
  const name = user?.display_name ?? user?.email ?? null
  const summary = useRef<HTMLElement>(null)
  // A row that opens a dialog closes the menu first and leaves focus on its button, which the dialog returns to.
  const run = (open: () => void) => {
    if (ref.current) ref.current.open = false
    summary.current?.focus()
    open()
  }
  return (
    <details className="you-menu user-menu" ref={ref}>
      <summary ref={summary} className="hb-box" aria-label={name ? `You: ${name}` : 'You'} title={name ?? 'You'}>
        <span className="you-menu-word">You</span>
        <Avatar user={user} dot={apiUp} />
      </summary>
      <div className="user-menu-panel you-menu-panel">
        <ViewModeSwitch mode={viewMode} onChange={onViewMode} />
        <ThemeChoices />
        <a className={buttonClass('secondary', 'md', 'you-menu-row')} href={routeHref({ name: 'help' })} onClick={() => run(() => undefined)}>
          Help
        </a>
        <button type="button" className="you-menu-row" aria-haspopup="dialog" onClick={() => run(openShortcutHelp)}>
          Keyboard shortcuts
        </button>
        <button type="button" className="you-menu-row" aria-haspopup="dialog" onClick={() => run(openReportDialog)}>
          Report a problem
        </button>
        {profile.status?.pin_set && <ProfileSwitch guest={profile.status.guest} />}
        {canSignOut(session) && (
          <div className="you-menu-account">
            <AccountRows user={user} />
          </div>
        )}
      </div>
    </details>
  )
}

/** The phone's More menu rows for the PIN profile and the signed-in account; the wide header has them in the You menu. */
export function MoreAccount({ session }: { session: SessionState }) {
  const profile = usePcProfile()
  const user = menuUser(session)
  const pin = !!profile.status?.pin_set
  if (!pin && !canSignOut(session)) return null
  return (
    <div className="nav-drawer-account">
      {pin && <ProfileSwitch guest={profile.status!.guest} />}
      {canSignOut(session) && <AccountRows user={user} compact />}
    </div>
  )
}

export function HeaderEnd({ route, context, room, session, viewMode, onViewMode }: {
  route: Route
  context: NavContext
  /** A wide window or a pop-out: room for the You menu. */
  room: boolean
  session: SessionState
  viewMode: ViewMode
  onViewMode: (m: ViewMode) => void
}) {
  const [apiState, setApiState] = useState<ApiState>('unknown')
  useEffect(() => watchApiReachability(() => api.meta(), setApiState, window, document), [])
  return (
    <div className={room ? 'header-end has-room' : 'header-end'}>
      <LivePill />
      <CommandPalette route={route} context={context} />
      <ReportProblemHost />
      <JobsMenu />
      <NotificationBell />
      <ApiDownBadge state={apiState} />
      {room && <YouMenu session={session} apiUp={apiState === 'up'} viewMode={viewMode} onViewMode={onViewMode} />}
    </div>
  )
}
