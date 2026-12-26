/** Quick read runs still working on the PC, for the header Jobs button; a refusal or a missing route leaves it empty. */
import { useCallback, useEffect, useState } from 'react'

import { listQuickReads, type QuickReadRun } from '../api/jobs'
import { hasStatus } from '../api/client'
import { useInterval } from './useInterval'
import { useSignInCount } from './useSession'

const POLL_MS = 8000

export function useQuickReadRuns() {
  const [runs, setRuns] = useState<QuickReadRun[]>([])
  const signIns = useSignInCount()
  const [hiddenAt, setHiddenAt] = useState<number | null>(null)
  const hidden = hiddenAt === signIns
  const reload = useCallback(async () => {
    try {
      setRuns((await listQuickReads()).items)
    } catch (e) {
      // Keeps the last list on a passing error; a refusal hides the section until the person signs in again.
      if (hasStatus(e, 401, 403, 404)) setHiddenAt(signIns)
    }
  }, [signIns])
  useEffect(() => {
    const first = window.setTimeout(() => void reload(), 0)
    return () => window.clearTimeout(first)
  }, [reload])
  useInterval(() => void reload(), hidden ? null : POLL_MS, { pauseWhenHidden: true })
  return { runs: hidden ? [] : runs, reload }
}
