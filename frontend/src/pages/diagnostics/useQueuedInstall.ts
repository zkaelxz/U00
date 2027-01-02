// The queued install's status for Packages: read on mount, re-read while an install is queued or running.
import { useCallback, useEffect, useState } from 'react'

import { getPendingInstall } from '../../api/pendingInstall'
import { useInterval } from '../../hooks/useInterval'
import type { PendingInstallStatus } from '../../types/pendingInstall'
import { pendingKeys } from './installPlan'

const QUEUE_POLL_MS = 5000

export function useQueuedInstall(local: boolean, onQueuedChange: (count: number) => void, onEmptied: () => void) {
  const [status, setStatus] = useState<PendingInstallStatus | null>(null)
  // A failed cancel or dismiss leaves the banner (and the install) in place, so say so.
  const [error, setError] = useState<unknown>(null)
  const load = useCallback(() => {
    getPendingInstall().then((s) => {
      setStatus(s)
      setError(null)
    }, setError)
  }, [])
  useEffect(() => {
    if (local) load()
  }, [local, load])
  const count = pendingKeys(status).size
  useEffect(() => onQueuedChange(count), [count, onQueuedChange])
  // A queue or an install ends without this page doing anything (the automatic restart, another tab), so keep
  // asking until it does; a failed ask while Baihe is down is left for the next one.
  const ongoing = !!status && (status.applying || status.packages.length > 0)
  useInterval(() => {
    getPendingInstall().then((s) => {
      setStatus(s)
      setError(null)
    }, () => undefined)
  }, local && ongoing ? QUEUE_POLL_MS : null)
  useEffect(() => {
    if (count === 0) onEmptied()
  }, [count, onEmptied])
  return { status, error, setError, load, queued: pendingKeys(status), count }
}
