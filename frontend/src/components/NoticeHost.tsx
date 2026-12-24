/** NoticeHost: the app shell's notices above every page, the most urgent in full and the rest behind "+2 more". */
import { useEffect, useId, useRef, useState } from 'react'

import { plural } from '../labels'
import { closeNext, foldNotices, orderNotices, type Notice, type NoticeId } from './noticeModel'
import { buttonClass } from './uiClasses'
import { useBackupNotice } from './useBackupNotice'
import { usePaidLimitNotice } from './usePaidLimitNotice'
import { useRemoteHealthNotice } from './useRemoteHealthNotice'
import { useSpendNotice } from './useSpendNotice'
import { WarnBar } from './WarnBar'

const DISMISS_LABEL: Partial<Record<NoticeId, string>> = {
  remote: 'Dismiss remote access notice',
  backup: 'Dismiss backup notice',
  spend: 'Dismiss spending notice',
}

export function NoticeHost({ page }: { page: string }) {
  const notices = [useRemoteHealthNotice(), usePaidLimitNotice(), useBackupNotice(), useSpendNotice()]
  const [expanded, setExpanded] = useState(false)
  const [seenPage, setSeenPage] = useState(page)
  if (seenPage !== page) {
    setSeenPage(page)
    setExpanded(false)
  }
  const [held, setHeld] = useState<NoticeId | null>(null)
  const ordered = orderNotices(notices, held)
  const folded = foldNotices(ordered)
  const shown = expanded ? ordered : folded
  const more = ordered.length - folded.length

  const root = useRef<HTMLElement>(null)
  const refocus = useRef<string | null>(null)
  const listId = useId()
  const closeId = (id: NoticeId) => `${listId}-close-${id}`
  const shownIds = shown.map((n) => n.id).join()
  useEffect(() => {
    if (refocus.current) document.getElementById(refocus.current)?.focus()
    refocus.current = null
    // React sends no blur for a focused control it removes, so the hold would outlast the focus.
    if (held !== null && !root.current?.contains(document.activeElement)) setHeld(null)
  }, [shownIds, held])
  const close = (n: Notice, at: number) => {
    const rest = ordered.filter((o) => o !== n)
    const next = closeNext(expanded ? rest : foldNotices(rest), at)
    refocus.current = next ? closeId(next.id) : 'main-content'
    n.onDismiss?.()
  }

  if (ordered.length === 0) return null
  return (
    <section
      ref={root}
      className="notice-host"
      aria-label="Notices"
      onFocus={() => setHeld(ordered[0].id)}
      onBlur={(e) => { if (!e.currentTarget.contains(e.relatedTarget)) setHeld(null) }}
    >
      <div id={listId} className="notice-list">
        {shown.map((n, at) => (
          <WarnBar
            key={n.id}
            tone={n.tone}
            role={n.role}
            testId={n.testId}
            action={n.action}
            onDismiss={n.onDismiss && (() => close(n, at))}
            dismissLabel={DISMISS_LABEL[n.id]}
            closeId={closeId(n.id)}
          >
            {n.text}
          </WarnBar>
        ))}
      </div>
      {more > 0 && (
        <button
          type="button"
          className={buttonClass('ghost', 'sm', 'notice-more')}
          aria-expanded={expanded}
          aria-controls={listId}
          aria-label={expanded ? 'Show fewer notices' : `Show ${plural(more, 'more notice')}`}
          onClick={() => setExpanded(!expanded)}
        >
          {expanded ? 'Show less' : `+${more} more`}
        </button>
      )}
    </section>
  )
}
