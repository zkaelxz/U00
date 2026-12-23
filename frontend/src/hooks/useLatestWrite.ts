/*
 * A server-held object the person edits field by field. An edit shows at once
 * and writes go out one at a time. What is shown is always the server's last
 * copy with the unanswered edits on top, so a refused write drops only its own
 * edit and never undoes a later one.
 */
import { useState } from 'react'

import { latestOnly } from './latestOnly'

export function createLatestWrite<T extends object>(onChange: (value: T) => void) {
  let server: T | null = null
  const pending: { patch: Partial<T> }[] = []
  let tail: Promise<unknown> = Promise.resolve()
  const reads = latestOnly()
  const show = () => {
    if (server) onChange(Object.assign({}, server, ...pending.map((p) => p.patch)))
  }
  return {
    /** Resolves with what was read, but shows it only if no newer read or write has answered since it began. */
    async read(get: () => Promise<T>): Promise<T> {
      const isLatest = reads.start()
      const got = await get()
      if (isLatest()) {
        server = got
        show()
      }
      return got
    },
    /** `patch` is what to show meanwhile; `send` must answer with the server's whole new copy. */
    write(patch: Partial<T>, send: () => Promise<T>): Promise<T> {
      const mine = { patch }
      pending.push(mine)
      show()
      const sent = tail
        .then(send)
        .then((got) => {
          reads.start()
          server = got
          return got
        })
        .finally(() => {
          pending.splice(pending.indexOf(mine), 1)
          show()
        })
      tail = sent.catch(() => undefined)
      return sent
    },
  }
}

export function useLatestWrite<T extends object>() {
  const [value, setValue] = useState<T | null>(null)
  const [store] = useState(() => createLatestWrite<T>(setValue))
  return [value, store] as const
}
