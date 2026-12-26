/*
 * Remote-access health (GET /api/diagnostics/remote-health, admin.diagnostics).
 *
 * useRemoteHealthNotice: for the app shell, only on the main PC (usePcOnly()
 * 'local'; never on the household listener, which also refuses the route),
 * only while the last check says warn or critical. Dismissing moves it to the bell until
 * the state changes (remoteHealthModel.ts stateKey), not for good.
 * useRemoteHealth: the read behind it, shared with Diagnostics' RemoteHealthLine.
 *
 * Both read the saved result (the server checks on its own schedule) on mount
 * and every POLL_MS; a refusal (401/403) or a server without the route (404)
 * hides them and stops reading until the person signs in again. Other errors
 * keep the last result.
 */
import { useEffect, useState } from 'react'

import { ApiError } from '../api/client'
import { getRemoteHealth } from '../api/diagnostics'
import { usePcOnly } from '../hooks/usePcOnly'
import { useSignInCount } from '../hooks/useSession'
import { routeHref } from '../router'
import type { RemoteHealth } from '../types/diagnostics'
import { NOTICE_RANK, type Notice } from './noticeModel'
import { POLL_MS, bannerTitle, checkedLine, readDismissed, showBanner, stateKey, writeDismissed } from './remoteHealthModel'

const HIDE_ON = [401, 403, 404]

export function useRemoteHealth(enabled: boolean): RemoteHealth | null {
  const [health, setHealth] = useState<RemoteHealth | null>(null)
  const signIns = useSignInCount()
  const [stoppedAt, setStoppedAt] = useState<number | null>(null)
  const stopped = stoppedAt === signIns
  useEffect(() => {
    if (!enabled || stopped) return
    let live = true
    const load = () =>
      getRemoteHealth().then(
        (h) => {
          if (live) setHealth(h)
        },
        (e: unknown) => {
          if (live && e instanceof ApiError && HIDE_ON.includes(e.status)) {
            setHealth(null)
            setStoppedAt(signIns)
          }
        },
      )
    void load()
    const t = setInterval(() => void load(), POLL_MS)
    return () => {
      live = false
      clearInterval(t)
    }
  }, [enabled, stopped, signIns])
  return enabled && !stopped ? health : null
}

export function useRemoteHealthNotice(): Notice | null {
  const pc = usePcOnly()
  const health = useRemoteHealth(pc === 'local')
  const [dismissed, setDismissed] = useState(readDismissed)
  if (!health || !showBanner(health, null)) return null
  const critical = health.state === 'critical'
  return {
    id: 'remote',
    rank: critical ? NOTICE_RANK.remoteCritical : NOTICE_RANK.remoteWarn,
    tone: critical ? 'bad' : 'warn',
    role: critical ? 'alert' : 'status',
    testId: 'remote-health-banner',
    text: <><strong>{bannerTitle(health)}:</strong> {health.message} <span className="muted">{checkedLine(health)}</span></>,
    action: { href: routeHref({ name: 'diagnostics' }), label: 'Diagnostics' },
    dismissed: !showBanner(health, dismissed),
    onDismiss: () => {
      const key = stateKey(health)
      writeDismissed(key)
      setDismissed(key)
    },
  }
}
