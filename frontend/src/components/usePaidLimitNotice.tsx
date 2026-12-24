/*
 * usePaidLimitNotice: for the app shell, for a member whose own monthly limit for paid engines is used up
 * (/api/auth/me paid_limit_reached). The paid engines then vanish from the pickers, so this says why.
 */
import { useSession } from '../hooks/useSession'
import { NOTICE_RANK, type Notice } from './noticeModel'

const PAID_LIMIT_TEXT =
  "You've reached your monthly spending limit, so AI runs are paused for you until next month or until the " +
  'person who runs Baihe on the PC raises your limit.'

export function usePaidLimitNotice(): Notice | null {
  const s = useSession()
  if (s.status !== 'ready' || !s.me.paid_limit_reached) return null
  return { id: 'paidLimit', rank: NOTICE_RANK.paidLimit, tone: 'warn', role: 'status', testId: 'paid-limit-banner', text: PAID_LIMIT_TEXT }
}
