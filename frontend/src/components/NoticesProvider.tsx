/** NoticesProvider: runs the reads behind the app shell's notices for NoticeHost and the bell. */
import type { ReactNode } from 'react'

import { NoticesContext } from './noticesContext'
import { useBackupNotice } from './useBackupNotice'
import { usePaidLimitNotice } from './usePaidLimitNotice'
import { useRemoteHealthNotice } from './useRemoteHealthNotice'
import { useSpendNotice } from './useSpendNotice'

export function NoticesProvider({ children }: { children: ReactNode }) {
  const notices = [useRemoteHealthNotice(), usePaidLimitNotice(), useBackupNotice(), useSpendNotice()]
  return <NoticesContext.Provider value={notices}>{children}</NoticesContext.Provider>
}
