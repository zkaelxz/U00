/** The series tracked on this phone, as rows of the Tracked series page, and what can be done to them. No rows outside the phone app. */
import { useEffect, useState } from 'react'

import { useAccountKnown } from '../../hooks/useSession'
import { canFetchList, fetchPhoneSeries } from '../../phoneList'
import { loadReads, readCount, unreadChapters } from '../../phoneReads'
import { syncPhone } from '../../phoneSync'
import { chapterCount, noteGone, noteSeen, untrack, usePhoneTracked, type TrackedPhoneSeries } from '../../phoneTracked'
import type { FollowItem } from '../following/followView'

export type PhoneRow = FollowItem & { key: string; series: TrackedPhoneSeries }

export function usePhoneRows() {
  const { tracked, change, reload } = usePhoneTracked()
  const [open, setOpen] = useState<{ series: TrackedPhoneSeries; resume: boolean } | null>(null)
  const [, redraw] = useState(0)
  const known = useAccountKnown()
  // Trades changes with the PC on opening the page and on coming back from a series; what the PC held fills in a fresh phone.
  useEffect(() => {
    if (!canFetchList() || open || !known) return
    let live = true
    void syncPhone().then((changed) => {
      if (live && changed) { reload(); redraw((n) => n + 1) }
    })
    return () => { live = false }
  }, [open, known, reload])
  // Chapter counts the phone found when it last looked, by series address; empty until "Check" runs.
  const [latest, setLatest] = useState<Record<string, number>>({})
  const [checking, setChecking] = useState(false)
  const reads = loadReads()
  const rows: PhoneRow[] = (canFetchList() ? tracked : []).map((series, order) => {
    const read = reads[series.url]
    return {
      key: series.url, title: series.title, series, order,
      unread: unreadChapters(read, latest[series.url] ?? series.known),
      started: series.lastRead !== '' || readCount(read) > 0,
      lastRead: read?.lastAt ?? 0,
    }
  })
  return {
    rows,
    open,
    checking,
    openSeries: (series: TrackedPhoneSeries, resume: boolean) => {
      const now = Date.now()
      change((l) => noteSeen(l, series.url, {}, now))
      setOpen({ series, resume })
    },
    closeSeries: () => { reload(); setOpen(null) },
    remove: (series: TrackedPhoneSeries) => { noteGone(series.url); change((l) => untrack(l, series.url)) },
    // One series at a time: each read opens the site in the hidden view.
    check: async () => {
      setChecking(true)
      try {
        for (const t of tracked) {
          const series = await fetchPhoneSeries(t.url)
          if (series.chapters.length > 0) setLatest((cur) => ({ ...cur, [t.url]: chapterCount(series) }))
        }
      } finally {
        setChecking(false)
      }
    },
  }
}
