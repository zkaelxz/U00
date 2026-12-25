import { describe, expect, it } from 'vitest'

import { closeNext, dismissedNotices, foldNotices, NOTICE_RANK, orderNotices, type Notice, type NoticeId } from './noticeModel'

type Kind = keyof typeof NOTICE_RANK

const KINDS: Record<Kind, Pick<Notice, 'id' | 'tone'>> = {
  remoteCritical: { id: 'remote', tone: 'bad' },
  paidLimit: { id: 'paidLimit', tone: 'warn' },
  backupProblem: { id: 'backup', tone: 'warn' },
  spendReached: { id: 'spend', tone: 'bad' },
  remoteWarn: { id: 'remote', tone: 'warn' },
  backupSameDrive: { id: 'backup', tone: 'warn' },
  spendNear: { id: 'spend', tone: 'warn' },
}

const notice = (kind: Kind): Notice => ({
  ...KINDS[kind], rank: NOTICE_RANK[kind], role: 'status', text: kind, testId: kind,
  // Only the paid-limit notice can't be closed.
  ...(kind === 'paidLimit' ? {} : { onDismiss: () => undefined }),
})
const texts = (list: readonly Notice[]) => list.map((n) => n.text)
const order = (kinds: Kind[], held: NoticeId | null = null) => orderNotices(kinds.map(notice), held)

describe('orderNotices', () => {
  it('puts the most urgent first, whatever order they were found in', () => {
    expect(texts(order(['spendNear', 'backupSameDrive', 'remoteWarn', 'spendReached', 'backupProblem', 'paidLimit', 'remoteCritical']))).toEqual([
      'remoteCritical', 'paidLimit', 'backupProblem', 'spendReached', 'remoteWarn', 'backupSameDrive', 'spendNear',
    ])
  })

  it('leaves out what has nothing to say', () => {
    expect(orderNotices([null, null, null])).toEqual([])
    expect(texts(orderNotices([null, notice('spendNear'), null]))).toEqual(['spendNear'])
  })

  it('keeps the top notice in place while the focus is inside, and re-sorts once it leaves', () => {
    const found: Kind[] = ['backupSameDrive', 'spendNear', 'remoteCritical']
    expect(texts(order(found, 'backup'))).toEqual(['backupSameDrive', 'remoteCritical', 'spendNear'])
    expect(texts(order(found))).toEqual(['remoteCritical', 'backupSameDrive', 'spendNear'])
  })

  it('falls back to urgency when the held notice has gone', () => {
    expect(texts(order(['spendNear', 'remoteWarn'], 'backup'))).toEqual(['remoteWarn', 'spendNear'])
  })
})

describe('a notice the person closed', () => {
  it('leaves the page and is listed for the bell, most urgent first', () => {
    const closed = (kind: Kind): Notice => ({ ...notice(kind), dismissed: true })
    const found = [closed('spendNear'), notice('remoteWarn'), null, closed('backupProblem')]
    expect(texts(orderNotices(found, 'backup'))).toEqual(['remoteWarn'])
    expect(texts(dismissedNotices(found))).toEqual(['backupProblem', 'spendNear'])
    expect(dismissedNotices([null, notice('spendNear')])).toEqual([])
  })
})

describe('foldNotices', () => {
  it('shows the first and every other red one; the rest are the "+N more"', () => {
    const all = order(['remoteCritical', 'backupProblem', 'spendReached'])
    expect(texts(foldNotices(all))).toEqual(['remoteCritical', 'spendReached'])
    const calm = order(['remoteWarn', 'backupSameDrive', 'spendNear'])
    expect(texts(foldNotices(calm))).toEqual(['remoteWarn'])
  })

  it('hides nothing with one notice, or when all but the first are red', () => {
    for (const kinds of [['remoteWarn'], ['backupProblem', 'spendReached']] as Kind[][]) {
      expect(foldNotices(order(kinds))).toHaveLength(kinds.length)
    }
  })

  it('still shows a red notice that arrives while another is held on top', () => {
    expect(texts(foldNotices(order(['backupSameDrive', 'spendNear', 'remoteCritical'], 'backup')))).toEqual(['backupSameDrive', 'remoteCritical'])
  })
})

describe('closeNext', () => {
  const shown = order(['remoteCritical', 'paidLimit', 'backupProblem'])

  it('is the notice that took the closed one’s place, or the next that can be closed', () => {
    expect(closeNext(shown, 0)?.text).toBe('remoteCritical')
    expect(closeNext(shown, 1)?.text).toBe('backupProblem')
  })

  it('is nothing after the last', () => {
    expect(closeNext(shown, 3)).toBeUndefined()
    expect(closeNext(order(['paidLimit']), 0)).toBeUndefined()
  })
})
