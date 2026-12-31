/*
 * useBackupNotice: for the app shell, on the main PC only (usePcOnly 'local'; the backup routes are PC only),
 * while the last automatic backup failed, none has succeeded for a long while, or the copies share the
 * library's drive (GET /api/backups/settings `problem`). Dismissing moves it to the bell for this page load only, so a lasting problem
 * comes back after a reload; the one-time same-drive note is dismissed on the server, for good.
 * A refusal or a server without the route stops the reads until the person signs in again.
 */
import { useEffect, useState } from 'react'

import { ApiError } from '../api/client'
import { dismissSameDriveNote, getBackupSettings } from '../api/backups'
import { usePcOnly } from '../hooks/usePcOnly'
import { isMember, useSession, useSignInCount } from '../hooks/useSession'
import { routeHref } from '../router'
import { BACKUP_PROBLEM_TEXT } from '../pages/backupsFormat'
import type { AutoBackupSettings } from '../types/backups'
import { backupBannerWanted } from './backupBannerGate'
import { NOTICE_RANK, type Notice } from './noticeModel'

const POLL_MS = 10 * 60_000
const HIDE_ON = [401, 403, 404]

export function useBackupNotice(): Notice | null {
  const pc = usePcOnly()
  const wanted = backupBannerWanted(pc, isMember(useSession()))
  const signIns = useSignInCount()
  const [problem, setProblem] = useState<AutoBackupSettings['problem']>(null)
  const [dismissed, setDismissed] = useState<AutoBackupSettings['problem']>(null)
  useEffect(() => {
    if (!wanted) return
    let live = true
    let timer: ReturnType<typeof setInterval> | undefined
    const load = () =>
      getBackupSettings().then(
        (s) => {
          if (live) setProblem(s.problem ?? null)
        },
        (e: unknown) => {
          if (e instanceof ApiError && HIDE_ON.includes(e.status)) {
            if (live) setProblem(null)
            if (timer) clearInterval(timer)
          }
        },
      )
    void load()
    timer = setInterval(() => void load(), POLL_MS)
    return () => {
      live = false
      if (timer) clearInterval(timer)
    }
  }, [wanted, signIns])
  if (!wanted || !problem) return null
  return {
    id: 'backup',
    rank: problem === 'same_drive' ? NOTICE_RANK.backupSameDrive : NOTICE_RANK.backupProblem,
    tone: 'warn',
    role: 'status',
    testId: 'backup-health-banner',
    text: BACKUP_PROBLEM_TEXT[problem],
    action: { href: routeHref({ name: 'library-tools', tab: 'backup' }), label: 'Backups' },
    dismissed: problem === dismissed,
    onDismiss: () => {
      setDismissed(problem)
      if (problem === 'same_drive') void dismissSameDriveNote().catch(() => undefined)
    },
  }
}
