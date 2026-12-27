/*
 * useSpendNotice: for the app shell, for whoever may read the admin settings, once the month's estimated paid-API
 * spend (the figure the monthly cap counts) reaches 80% of the spending warning amount (Settings) and again at it. Members never see it:
 * GET /api/settings answers them 403, which stops the reads until the next sign-in. A failed read drops the last figure so a stale warning never lingers. Dismissing moves that level to the bell for this page load only.
 */
import { useEffect, useState } from 'react'

import { ApiError } from '../api/client'
import { getSettings } from '../api/settings'
import { canReadSettings, useSession, useSignInCount } from '../hooks/useSession'
import { routeHref } from '../router'
import { NOTICE_RANK, type Notice } from './noticeModel'
import { spendBannerText, spendLevel, type SpendLevel } from './spendBannerLevel'

const POLL_MS = 10 * 60_000
const HIDE_ON = [401, 403, 404]

export function useSpendNotice(): Notice | null {
  const wanted = canReadSettings(useSession())
  const signIns = useSignInCount()
  const [spend, setSpend] = useState<{ used: number; cap: number } | null>(null)
  const [dismissed, setDismissed] = useState<SpendLevel | null>(null)
  useEffect(() => {
    if (!wanted) return
    let live = true
    let timer: ReturnType<typeof setInterval> | undefined
    const load = () =>
      getSettings().then(
        (s) => {
          if (live) setSpend({ used: s.month_spend_counted_usd, cap: s.preferences.spend_warning_usd })
        },
        (e: unknown) => {
          if (live) setSpend(null)
          if (e instanceof ApiError && HIDE_ON.includes(e.status) && timer) clearInterval(timer)
        },
      )
    void load()
    timer = setInterval(() => void load(), POLL_MS)
    return () => {
      live = false
      if (timer) clearInterval(timer)
    }
  }, [wanted, signIns])
  const level = wanted && spend ? spendLevel(spend.used, spend.cap) : null
  if (!spend || !level) return null
  return {
    id: 'spend',
    rank: level === 'reached' ? NOTICE_RANK.spendReached : NOTICE_RANK.spendNear,
    tone: level === 'reached' ? 'bad' : 'warn',
    role: 'status',
    testId: 'admin-spend-banner',
    text: spendBannerText(level, spend.used, spend.cap),
    action: { href: routeHref({ name: 'settings' }), label: 'Settings' },
    dismissed: level === dismissed,
    onDismiss: () => setDismissed(level),
  }
}
