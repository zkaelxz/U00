import { useCallback, useEffect, useRef, useState } from 'react'

import { listAdminUsers, listAudit } from '../../api/adminUsers'
import { ErrorBanner } from '../../components/ErrorBanner'
import { Section } from '../../components/Section'
import { buttonClass } from '../../components/uiClasses'
import { useSession } from '../../hooks/useSession'
import type { AdminUser, AuditEvent } from '../../types/adminUsers'
import {
  auditActionLabel, auditActor, auditTime, canViewUsers, userName,
} from './adminUsers'
import { useDetailsOpen } from './diagnosticsAdmin'

type Filter = { action: string; userId: number | null }

/**
 * "Activity log": sign-ins and admin actions, newest first, read-only. Shows
 * one page at a time; Older/Newer replace the rows so the list never grows
 * past a page. Hidden from anyone without admin.users.read.
 */
export function AuditLogSection() {
  const session = useSession()
  if (!canViewUsers(session)) return null
  return <AuditBody />
}

function AuditBody() {
  const [events, setEvents] = useState<AuditEvent[] | null>(null)
  const [next, setNext] = useState<number | null>(null)
  // before_id of every page opened so far (null = newest), so Newer needs no "newer" API.
  const [cursors, setCursors] = useState<(number | null)[]>([null])
  const [actions, setActions] = useState<string[]>([])
  const [users, setUsers] = useState<AdminUser[] | null>(null)
  const [filter, setFilter] = useState<Filter>({ action: '', userId: null })
  const [shown, setShown] = useState<Filter | null>(null)
  const [loadingMore, setLoadingMore] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const [openRef, open] = useDetailsOpen()
  // Only the newest request may fill the list (filters can change mid-load).
  const seq = useRef(0)
  const shownRef = useRef<Filter | null>(null)

  // The stack is committed only when its page arrives, so a failed request leaves Older/Newer matching what is shown.
  const load = useCallback((f: Filter, stack: (number | null)[]) => {
    const mine = ++seq.current
    listAudit({ before_id: stack[stack.length - 1], action: f.action || null, user_id: f.userId }).then((p) => {
      if (mine !== seq.current) return
      setLoadingMore(false)
      shownRef.current = f
      setShown(f)
      setCursors(stack)
      setEvents(p.events)
      setNext(p.next_before_id ?? null)
      setActions(p.actions)
      setError(null)
    }, (e: unknown) => {
      if (mine !== seq.current) return
      setLoadingMore(false)
      // Rows of the previous filter would be mislabelled and Older/Newer stuck disabled, so drop them.
      if (f !== shownRef.current) {
        shownRef.current = f
        setShown(f)
        setEvents(null)
      }
      setError(e)
    })
  }, [])

  useEffect(() => {
    if (!open) return
    load(filter, [null])
    listAdminUsers().then((r) => setUsers(r.users), () => undefined)
  }, [open, filter, load])

  // Rows on screen belong to an older filter until the new one answers; paging from them would mix the two.
  const busy = loadingMore || shown !== filter

  const older = () => {
    if (next == null) return
    setLoadingMore(true)
    load(filter, [...cursors, next])
  }

  const newer = () => {
    if (cursors.length < 2) return
    setLoadingMore(true)
    load(filter, cursors.slice(0, -1))
  }

  return (
    <Section title="Activity log" summary="Sign-ins and admin actions">
      <div ref={openRef} className="diag-stack" data-testid="audit-log">
        <ErrorBanner error={error} onDismiss={() => setError(null)} />
        <div className="actions audit-filters">
          <label>
            Action{' '}
            <select value={filter.action} onChange={(e) => setFilter((f) => ({ ...f, action: e.target.value }))}>
              <option value="">All actions</option>
              {actions.map((a) => <option key={a} value={a}>{auditActionLabel(a)}</option>)}
            </select>
          </label>
          <label>
            User{' '}
            <select value={filter.userId ?? ''}
              onChange={(e) => setFilter((f) => ({ ...f, userId: e.target.value ? Number(e.target.value) : null }))}>
              <option value="">Everyone</option>
              {(users ?? []).map((u) => <option key={u.id} value={u.id}>{userName(u)}</option>)}
            </select>
          </label>
        </div>
        {events === null ? (
          !error && <p className="muted">Loading…</p>
        ) : events.length === 0 ? (
          <p className="muted">Nothing recorded{shown?.action || shown?.userId != null ? ' for this filter' : ''}.</p>
        ) : (
          <div className="table-scroll">
            <table className="audit-table" aria-label="Activity log">
              <thead>
                <tr>
                  <th>When</th>
                  <th>Who</th>
                  <th>What</th>
                  <th>Detail</th>
                </tr>
              </thead>
              <tbody>
                {events.map((e) => (
                  <tr key={e.id}>
                    <td className="audit-when">{auditTime(e.ts)}</td>
                    <td>{auditActor(e.user_id ?? null, users)}</td>
                    <td className="audit-what" title={e.action}>{auditActionLabel(e.action)}</td>
                    <td className="audit-detail">{e.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {events && events.length > 0 && (next != null || cursors.length > 1) && (
          <div className="actions">
            <button type="button" className={buttonClass('ghost', 'sm')} disabled={busy || cursors.length < 2} aria-label="Newer events"
              aria-busy={busy || undefined} onClick={newer}>
              Newer
            </button>
            <button type="button" className={buttonClass('ghost', 'sm')} disabled={busy || next == null} aria-label="Older events"
              aria-busy={busy || undefined} onClick={older}>
              Older
            </button>
          </div>
        )}
      </div>
    </Section>
  )
}
