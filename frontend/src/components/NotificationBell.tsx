/*
 * The header bell: recent finished/failed jobs, runs waiting for the
 * person (with an Open link) and new-chapter
 * finds from GET /api/notifications (library.read, so household users away
 * from the PC see it too). The list lives in the server's memory and is
 * lost when the app restarts.
 *
 * Reads on mount, after every (re)connect of the push stream (GET
 * /api/events pushes the list when it changes) and when the window regains
 * focus; only while the stream is down does it poll, every POLL_MS while the
 * tab is visible. A failed read keeps the last list and is said only while
 * there is none yet (opening the panel then reads again); a
 * refusal (401/403) or a server without the route (404) hides the bell and
 * stops reading until the person signs in again. The unread count is the
 * items newer than a "last seen" mark in localStorage; opening the panel
 * marks them all seen (they stay marked "New" until it closes).
 *
 * Under them, the notices above the page that the person closed and that still
 * apply (NoticesProvider). They were seen, so they never count as unread.
 */
import { useCallback, useContext, useEffect, useId, useRef, useState } from 'react'

import { ApiError } from '../api/client'
import { describeError } from './errorMessages'
import { announceLiveStarted, describeFollowError, startFromFollow } from '../api/liveFollows'
import { listNotifications } from '../api/notifications'
import { retryInterruptedQueueItems } from '../api/queue'
import { plainJobText } from '../pages/diagnosticsFormat'
import { routeHref } from '../router'
import { useAction } from '../hooks/useAction'
import { useEventStream } from '../hooks/useEventStream'
import { usePopoverDismiss } from '../hooks/usePopoverDismiss'
import { useSignInCount } from '../hooks/useSession'
import type { NotificationItem, NotificationList } from '../types/notifications'
import { Badge } from './Badge'
import { ButtonLink } from './Button'
import { badgeText } from './jobsMenuState'
import { dismissedNotices } from './noticeModel'
import { NoticesContext } from './noticesContext'
import {
  KEPT_NOTE,
  POLL_MS,
  bellLabel,
  isUnread,
  isoTime,
  kindBadge,
  noRowsText,
  readSeen,
  seenAfter,
  shortAgo,
  startsAtText,
  retriedText,
  rowLink,
  unreadCount,
  writeSeen,
} from './notificationBellState'
import { capFirst } from '../labels'
import { iconProps } from './iconProps'
import './notificationBell.css'

const HIDE_ON = [401, 403, 404]
const PANEL_REM = 24 // .notify-panel width in notificationBell.css
const GUTTER = 16

// Room for the panel to the left of the bell's right edge? (null: unknown.)
function panelFitsLeftwards(el: HTMLElement | null): boolean | null {
  if (!el || typeof window === 'undefined') return null
  const rem = parseFloat(getComputedStyle(document.documentElement).fontSize) || 16
  const width = Math.min(PANEL_REM * rem, window.innerWidth - 2 * GUTTER)
  return el.getBoundingClientRect().right - width >= GUTTER
}

// A followed channel is live: start Live on it as a normal Live start (the
// server applies the same permissions and one-session limit), then show it.
function StartLiveAction({ followId }: { followId: number }) {
  const start = useAction(async () => {
    const r = await startFromFollow(followId)
    announceLiveStarted(r.session_id)
    window.location.hash = routeHref({ name: 'live' })
  })
  return (
    <div className="notify-action">
      <button type="button" className="btn btn-secondary btn-sm" disabled={start.busy}
        title={start.busy ? 'Starting…' : 'Start Live on this stream with the channel’s saved options.'}
        onClick={() => void start.run()}>
        {start.busy ? 'Starting…' : 'Start Live'}
      </button>
      {start.error !== null && <p className="error notify-text" role="alert">{describeFollowError(start.error)}</p>}
    </div>
  )
}

// After a restart: the interrupted queue items back to waiting, through the queue's own Retry (the
// server leaves an item that may use a paid engine unless this account may use one).
function RetryQueueAction() {
  const [note, setNote] = useState<string | null>(null)
  const retry = useAction(async () => {
    setNote(retriedText(await retryInterruptedQueueItems()))
  })
  let error: string | null = null
  if (retry.error !== null) {
    const { title, detail } = describeError(retry.error, { serverText: true })
    error = detail ? `${title} ${detail}` : title
  }
  return (
    <div className="notify-action">
      {note === null && (
        <button type="button" className="btn btn-secondary btn-sm" disabled={retry.busy}
          title="Put the queue items the restart stopped back in the queue and start it."
          onClick={() => void retry.run()}>
          {retry.busy ? 'Starting…' : 'Run them again'}
        </button>
      )}
      {note && <p className="notify-text" role="status">{note}</p>}
      {error && <p className="error notify-text" role="alert">{error}</p>}
    </div>
  )
}

// One entry of the panel. Its link is built here from the entry's typed target
// or job id: the server never sends a link.
export function NotificationRow({ item, isNew, onOpen }: { item: NotificationItem; isNew: boolean; onOpen?: () => void }) {
  const b = kindBadge(item.kind)
  const link = rowLink(item)
  return (
    <li className={isNew ? 'notify-item is-new' : 'notify-item'}>
      <div className="notify-item-meta">
        <Badge tone={b.tone}>{b.label}</Badge>
        <time dateTime={isoTime(item.at)}>{capFirst(shortAgo(item.at))}</time>
        {isNew && <span className="notify-new">New</span>}
      </div>
      <p className="notify-text">{plainJobText(item.text)}</p>
      {startsAtText(item.starts_at) && <p className="notify-text">{startsAtText(item.starts_at)}</p>}
      {item.action === 'start_live' && typeof item.follow_id === 'number' && <StartLiveAction followId={item.follow_id} />}
      {item.action === 'retry_queue' && <RetryQueueAction />}
      {link && (
        <div className="notify-action">
          <ButtonLink size="sm" href={link.href} title={link.title} onClick={onOpen}>
            {link.label}
          </ButtonLink>
        </div>
      )}
    </li>
  )
}

export function NotificationBell() {
  // null until a first list has arrived, by a read or a push.
  const [items, setItems] = useState<NotificationItem[] | null>(null)
  const [failed, setFailed] = useState(false)
  const [asks, setAsks] = useState(0)
  const [seen, setSeen] = useState(readSeen)
  const seenRef = useRef(seen)
  const signIns = useSignInCount()
  // The sign-in count a read was refused under; a new sign-in asks again.
  const [hiddenAt, setHiddenAt] = useState<number | null>(null)
  const hidden = hiddenAt === signIns
  const [open, setOpen] = useState(false)
  const openRef = useRef(false)
  // Opens leftwards from the bell unless that would run off the screen (the
  // header wraps the bell to the left edge on narrower desktops).
  const [alignStart, setAlignStart] = useState(false)
  // Items that were unread when the panel opened: shown as "New" until it closes.
  const [fresh, setFresh] = useState<Set<number>>(() => new Set())
  const wrap = useRef<HTMLDivElement>(null)
  const button = useRef<HTMLButtonElement>(null)
  const panelId = useId()
  const closed = dismissedNotices(useContext(NoticesContext))

  // Everything listed while the panel is open counts as seen (including
  // items a poll adds then); what was unread is kept in `fresh` as "New".
  const markSeen = useCallback((list: NotificationItem[]) => {
    const prev = seenRef.current
    const unread = list.filter((i) => isUnread(i, prev))
    if (unread.length === 0) return
    setFresh((cur) => new Set([...cur, ...unread.map((i) => i.id)]))
    const next = seenAfter(list, prev)
    seenRef.current = next
    writeSeen(next)
    setSeen(next)
  }, [])

  const setPanel = useCallback((next: boolean) => {
    openRef.current = next
    setOpen(next)
  }, [])

  const showList = useCallback(
    (list: NotificationItem[]) => {
      setItems(list)
      if (openRef.current) markSeen(list)
    },
    [markSeen],
  )

  // The same for the handlers: while it matches, no more reads or pushed lists.
  const hiddenRef = useRef<number | null>(null)
  const stream = useEventStream((type, data) => {
    if (type !== 'notifications' || hiddenRef.current === signIns) return
    const r = data as Partial<NotificationList> | null
    if (Array.isArray(r?.items)) showList(r.items)
  })
  const polling = stream.mode === 'poll'

  useEffect(() => {
    let live = true
    const load = () => {
      if (hiddenRef.current === signIns) return
      listNotifications().then(
        (r) => {
          if (!live) return
          showList(Array.isArray(r?.items) ? r.items : [])
        },
        (e: unknown) => {
          if (!live) return
          if (e instanceof ApiError && HIDE_ON.includes(e.status)) {
            hiddenRef.current = signIns
            setHiddenAt(signIns)
          } else setFailed(true)
        },
      )
    }
    load()
    const timer = polling
      ? window.setInterval(() => {
          if (document.visibilityState !== 'hidden') load()
        }, POLL_MS)
      : undefined
    const onFocus = () => {
      seenRef.current = readSeen() // another tab may have marked them seen
      setSeen(seenRef.current)
      load()
    }
    window.addEventListener('focus', onFocus)
    return () => {
      live = false
      window.clearInterval(timer)
      window.removeEventListener('focus', onFocus)
    }
  }, [showList, polling, stream.syncs, asks, signIns])

  // Close on a click elsewhere or Escape, like the account menu.
  const closePanel = useCallback(() => setPanel(false), [setPanel])
  usePopoverDismiss(open, wrap, button, closePanel)

  if (hidden) return null
  const count = unreadCount(items ?? [], seen)

  const toggle = () => {
    if (open) return setPanel(false)
    setFresh(new Set())
    setAlignStart(panelFitsLeftwards(button.current) === false)
    setPanel(true)
    if (items) markSeen(items)
    else if (failed) {
      setFailed(false)
      setAsks((n) => n + 1)
    }
  }

  return (
    <div className="notify-bell" ref={wrap}>
      <button
        ref={button}
        type="button"
        className="notify-bell-btn hb-box"
        aria-label={bellLabel(count)}
        title="Alerts"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={toggle}
      >
        {/* Alerts, not the Jobs list. Filled, so the base outline is switched off. */}
        <svg className="hb-icon" {...iconProps(18)} stroke="none">
          <path
            fill="currentColor"
            d="M12 22a2.5 2.5 0 0 0 2.45-2h-4.9A2.5 2.5 0 0 0 12 22zm7-6v-5a7 7 0 0 0-5.5-6.84V3.5a1.5 1.5 0 0 0-3 0v.66A7 7 0 0 0 5 11v5l-2 2v1h18v-1z"
          />
        </svg>
        {count > 0 && (
          <span className="notify-count" aria-hidden="true" data-testid="notify-count">
            <Badge tone="accent">{badgeText(count)}</Badge>
          </span>
        )}
      </button>
      {open && (
        <div className={alignStart ? 'notify-panel align-start' : 'notify-panel'} id={panelId} role="region" aria-labelledby={`${panelId}-title`}>
          <p className="notify-panel-title" id={`${panelId}-title`}>
            Recent alerts
          </p>
          {items === null || items.length === 0 ? (
            <p className="muted notify-empty">{noRowsText(items !== null, failed)}</p>
          ) : (
            <ul className="notify-list">
              {items.map((i) => (
                <NotificationRow key={i.id} item={i} isNew={fresh.has(i.id)} onOpen={closePanel} />
              ))}
            </ul>
          )}
          <p className="notify-note">{KEPT_NOTE}</p>
          <p className="notify-foot">
            <a href={routeHref({ name: 'jobs' })} onClick={closePanel}>Open Jobs</a>
          </p>
          {closed.length > 0 && (
            <>
              <p className="notify-panel-title" id={`${panelId}-closed`}>Dismissed notices</p>
              <ul className="notify-list" aria-labelledby={`${panelId}-closed`}>
                {closed.map((n) => (
                  <li key={n.id} className="notify-item">
                    <p className="notify-text">{n.text}</p>
                    {n.action && (
                      <div className="notify-action">
                        <ButtonLink size="sm" href={n.action.href} onClick={closePanel}>{n.action.label}</ButtonLink>
                      </div>
                    )}
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}
    </div>
  )
}
