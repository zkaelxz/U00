/* noticeModel: which of the app shell's notices show, and in what order. */
import type { ReactNode } from 'react'

export type NoticeId = 'remote' | 'paidLimit' | 'backup' | 'spend'

// Most urgent first: the lowest rank is the one shown in full.
export const NOTICE_RANK = {
  remoteCritical: 1,
  paidLimit: 2,
  backupProblem: 3,
  spendReached: 4,
  remoteWarn: 5,
  backupSameDrive: 6,
  spendNear: 7,
} as const

export interface Notice {
  id: NoticeId
  rank: number
  tone: 'warn' | 'bad'
  role: 'status' | 'alert'
  text: ReactNode
  action?: ReactNode
  onDismiss?: () => void
  testId: string
}

/** Most urgent first. `held` is the notice on top when the focus came in: it stays there, so a new one never moves the controls being used. */
export function orderNotices(notices: readonly (Notice | null)[], held: NoticeId | null = null): Notice[] {
  const byRank = notices.filter((n) => n !== null).sort((a, b) => a.rank - b.rank)
  const top = byRank.find((n) => n.id === held)
  return top ? [top, ...byRank.filter((n) => n !== top)] : byRank
}

/** What shows until "+2 more" is pressed: the first notice, and every other red one. */
export function foldNotices(ordered: readonly Notice[]): Notice[] {
  return ordered.filter((n, i) => i === 0 || n.tone === 'bad')
}

/** After the notice at `closedAt` is gone, the one whose close button takes the focus; undefined when none is left below it. */
export function closeNext(shown: readonly Notice[], closedAt: number): Notice | undefined {
  return shown.slice(closedAt).find((n) => n.onDismiss)
}
